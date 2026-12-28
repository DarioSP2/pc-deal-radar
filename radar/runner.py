from __future__ import annotations

import argparse
import copy
import json
import os
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from radar.collectors.email_hub import fetch_email_hub
from radar.collectors.hwupgrade import fetch_hwupgrade_sources
from radar.collectors.rss_forum import fetch_rss_sources
from radar.collectors.telegram_channel import fetch_telegram_channels
from radar.dashboard import build_dashboard_payload, export_dashboard_json
from radar.models import EvaluatedDeal, RawListing, SourceHealth
from radar.scoring import canonicalize_url, evaluate_listing, extract_price, make_stable_id
from radar.telegram_bot import parse_manual_entry_from_text, process_incoming_commands, send_new_deal_alerts

ROOT_DIR = Path(__file__).resolve().parent.parent
HEARTBEAT_HOURS = 2


def load_dotenv_if_present(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _deal_from_dict(d: dict[str, Any]) -> EvaluatedDeal:
    return EvaluatedDeal(
        id=d["id"],
        title=d["title"],
        url=d["url"],
        source=d["source"],
        source_id=d["source_id"],
        category=d["category"],
        verdict=d["verdict"],
        score=int(d.get("score", 0)),
        price=d.get("price"),
        effective_price=d.get("effective_price"),
        discount_pct=d.get("discount_pct"),
        location=d.get("location", ""),
        is_local=bool(d.get("is_local", False)),
        gpu=d.get("gpu", ""),
        cpu=d.get("cpu", ""),
        ram=d.get("ram", ""),
        storage=d.get("storage", ""),
        psu=d.get("psu", ""),
        reasons=list(d.get("reasons", [])),
        warnings=list(d.get("warnings", [])),
        target_price_hint=d.get("target_price_hint", ""),
        published_at=d.get("published_at", ""),
        first_seen_at=d.get("first_seen_at", ""),
        is_manual=bool(d.get("is_manual", False)),
        status=d.get("status", "nuovo"),
        notes=d.get("notes", ""),
    )


FLASH_AMAZON_SOURCES = {"tg_justtrackit", "email_keepa"}
FLASH_AMAZON_TTL_HOURS = 24
PEPPER_EU_SOURCES = {"mydealz_gpu", "mydealz_ram", "mydealz_ssd", "mydealz_pc", "dealabs_gpu", "dealabs_pc"}
PEPPER_EU_TTL_HOURS = 72


def _parse_any_timestamp(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _prune_old_deals(deals_by_id: dict[str, EvaluatedDeal], max_age_days: int = 21) -> list[EvaluatedDeal]:
    now = datetime.now(timezone.utc)
    cutoff_default = now - timedelta(days=max_age_days)
    cutoff_flash = now - timedelta(hours=FLASH_AMAZON_TTL_HOURS)
    cutoff_pepper = now - timedelta(hours=PEPPER_EU_TTL_HOURS)
    kept: list[EvaluatedDeal] = []
    for deal in deals_by_id.values():
        if deal.is_manual:
            kept.append(deal)
            continue
        if deal.source_id in FLASH_AMAZON_SOURCES:
            # Drop Amazon lampo (@JustTrackIt / Keepa): usa la data di pubblicazione e scade in 24h
            ts = _parse_any_timestamp(deal.published_at) or _parse_any_timestamp(deal.first_seen_at)
            if ts is None or ts >= cutoff_flash:
                kept.append(deal)
            continue
        if deal.source_id in PEPPER_EU_SOURCES:
            ts = _parse_any_timestamp(deal.published_at) or _parse_any_timestamp(deal.first_seen_at)
            if ts is None or ts >= cutoff_pepper:
                kept.append(deal)
            continue
        ts = _parse_any_timestamp(deal.first_seen_at)
        if ts is None or ts >= cutoff_default:
            kept.append(deal)
    return kept


CORE_HEALTH_SOURCES = {"email_hub", "tg_justtrackit"}
RE_SUBITO_AD_ID = re.compile(r"subito\.it/.+?(\d{6,})\.htm", re.IGNORECASE)
RE_FB_AD_ID = re.compile(r"facebook\.com/marketplace/item/(\d+)", re.IGNORECASE)
RE_EBAY_AD_ID = re.compile(r"ebay\.[a-z.]+/itm/(\d+)", re.IGNORECASE)


def _extract_platform_item_key(url: str) -> tuple[str, str] | None:
    c = canonicalize_url(url)
    if m := RE_FB_AD_ID.search(c):
        return ("fb", m.group(1))
    if m := RE_SUBITO_AD_ID.search(c):
        return ("subito", m.group(1))
    if m := RE_EBAY_AD_ID.search(c):
        return ("ebay", m.group(1))
    return None


def _normalize_city(location: str) -> str:
    """Estrae la citta principale in minuscolo (es. 'Bologna (BO)' -> 'bologna')."""
    base = location.split("(")[0].strip().lower()
    base = base.replace("area ", "").split("/")[0].strip()
    return base


def deduplicate_deals(deals: list[EvaluatedDeal]) -> list[EvaluatedDeal]:
    """Collassa duplicati cross-link (shortlink @JustTrackIt, URL FB canonici, o stesso PC città+GPU+CPU+prezzo ±50 €)."""
    ordered = sorted(
        deals,
        key=lambda d: (0 if d.is_manual else 1, -d.score, d.first_seen_at or ""),
    )
    seen_fb_urls: set[str] = set()
    seen_sigs: set[str] = set()
    kept_pcs: list[EvaluatedDeal] = []
    result: list[EvaluatedDeal] = []

    for d in ordered:
        if d.verdict == "ARCHIVED":
            result.append(d)
            continue
        c_url = canonicalize_url(d.url)
        if "/marketplace/item/" in c_url:
            if c_url in seen_fb_urls:
                continue
            seen_fb_urls.add(c_url)

        if not d.is_manual:
            sig = f"{d.source_id}|{d.title[:55].lower()}|{round(d.price or 0)}"
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)

        # Deduplicazione cross-source per PC completi: stessa citta + stessa GPU + prezzo ±50 €,
        # MAI collassando due PC con CPU diverse o due item ID diversi sulla stessa piattaforma!
        if d.category in ("pc_5080", "pc_5070ti", "pc_4080super") and d.price is not None:
            city = _normalize_city(d.location)
            d_key = _extract_platform_item_key(c_url)
            duplicate_of: EvaluatedDeal | None = None
            if city and city not in ("italia", "ue", "italia / ue"):
                for prev in kept_pcs:
                    if not (
                        prev.gpu == d.gpu
                        and _normalize_city(prev.location) == city
                        and prev.price is not None
                        and abs(prev.price - d.price) <= 50
                    ):
                        continue
                    if prev.cpu and d.cpu and prev.cpu.lower() != d.cpu.lower():
                        continue
                    p_key = _extract_platform_item_key(prev.url)
                    if p_key and d_key and p_key[0] == d_key[0] and p_key[1] != d_key[1]:
                        continue
                    duplicate_of = prev
                    break
            if duplicate_of is not None:
                # Se il duplicato ha un URL piu specifico (es. /marketplace/item/...) lo trasferiamo sulla card principale
                if duplicate_of.url.rstrip("/").endswith("facebook.com/marketplace") and "/marketplace/item/" in c_url:
                    duplicate_of.url = c_url
                continue
            kept_pcs.append(d)

        result.append(d)
    return result


def _semantic_snapshot(state: dict[str, Any], deals_payload: dict[str, Any]) -> dict[str, Any]:
    """Estrae solo lo stato sostanziale (esclusi timestamp volatili e flapping di sorgenti secondarie come RSS forum)."""
    deals_clean = [
        {k: v for k, v in d.items() if k not in ("first_seen_at", "published_at")}
        for d in deals_payload.get("deals", [])
    ]
    health_clean = [
        {"id": h.get("source_id"), "status": h.get("status"), "matched": h.get("matched")}
        for h in deals_payload.get("source_health", [])
        if h.get("source_id") in CORE_HEALTH_SOURCES or int(h.get("matched") or 0) > 0
    ]
    return {
        "telegram_offset": state.get("telegram_offset", 0),
        "notified_ids": state.get("notified_ids", []),
        "notified_prices": state.get("notified_prices", {}),
        "notified_verdicts": state.get("notified_verdicts", {}),
        "deleted_ids": state.get("deleted_ids", []),
        "archived_ids": state.get("archived_ids", []),
        "deal_notes": state.get("deal_notes", {}),
        "deal_statuses": state.get("deal_statuses", {}),
        "deals": deals_clean,
        "health": health_clean,
    }


def _heartbeat_due(last_run_utc: str | None) -> bool:
    if not last_run_utc:
        return True
    try:
        prev = datetime.fromisoformat(last_run_utc.replace("Z", "+00:00"))
        return datetime.now(timezone.utc) - prev >= timedelta(hours=HEARTBEAT_HOURS)
    except Exception:
        return True


def _build_lead_from_payload(payload_text: str, note_text: str = "", status_value: str = "") -> dict[str, Any] | None:
    raw = (payload_text or "").strip()
    if not raw:
        return None
    clean_status = (status_value or "").strip().lower()
    if clean_status not in ("", "nuovo", "contattato", "trattativa", "archiviato"):
        clean_status = ""
    clean_note = (note_text or "").strip()[:1200]

    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except Exception:
            obj = None
        if isinstance(obj, dict) and obj.get("title"):
            url = canonicalize_url(str(obj.get("url") or "https://www.facebook.com/marketplace/"))
            title = str(obj["title"]).strip()[:180]
            price_val = obj.get("price")
            if isinstance(price_val, str):
                price_val = extract_price(price_val)
            elif price_val is not None:
                price_val = round(float(price_val), 2)
            loc = str(obj.get("location") or "").strip()
            st = clean_status or str(obj.get("status") or "nuovo").strip().lower()
            if st not in ("nuovo", "contattato", "trattativa", "archiviato"):
                st = "nuovo"
            notes = clean_note or str(obj.get("notes") or obj.get("note") or "").strip()[:1200]
            raw_body = str(obj.get("raw_text") or f"{title}\n{loc} {price_val or ''} €\n{notes}").strip()[:2500]
            src = str(obj.get("source") or "").strip()
            if not src:
                low_u = url.lower()
                if "subito.it" in low_u:
                    src = "Subito.it (via Remote AI)"
                elif "facebook.com" in low_u:
                    src = "Facebook Marketplace (via Remote AI)"
                elif "ebay." in low_u:
                    src = "eBay (via Remote AI)"
                else:
                    src = "Manuale (via Remote AI)"
            now_iso = datetime.now(timezone.utc).isoformat()
            lid = str(obj.get("id") or "").strip() or make_stable_id(
                "manual", url if url != "https://www.facebook.com/marketplace/" else f"{title}:{price_val}:{now_iso[:10]}"
            )
            return {
                "id": lid,
                "title": title,
                "source": src,
                "url": url,
                "price": price_val,
                "location": loc,
                "status": st,
                "notes": notes,
                "raw_text": raw_body,
                "added_at": now_iso,
            }

    lead = parse_manual_entry_from_text(raw)
    if clean_note:
        lead["notes"] = clean_note
    if clean_status:
        lead["status"] = clean_status
    if not lead.get("location"):
        m_loc = re.match(r"^PC\s+([^—–\-]{2,35}?)\s*[—–\-]", lead["title"])
        if m_loc:
            lead["location"] = m_loc.group(1).strip()
    return lead


def apply_dashboard_action(
    action: str,
    raw_deal_ids: str,
    state: dict[str, Any],
    manual_leads: list[dict[str, Any]],
    existing_deals: dict[str, EvaluatedDeal],
    note_text: str = "",
    status_value: str = "",
    payload_text: str = "",
) -> tuple[int, bool]:
    """Applica add/delete/archive/unarchive/note dalla dashboard web o da Antigravity Remote.

    Restituisce (numero_modifiche, needs_full_scan).
    """
    act = (action or "").strip().lower()
    if act == "batch":
        try:
            ops = json.loads(payload_text or "[]")
        except Exception:
            return 0, False
        if not isinstance(ops, list):
            return 0, False
        total_changed = 0
        any_full_scan = False
        for op in ops[:30]:
            if not isinstance(op, dict):
                continue
            sub_act = str(op.get("action") or "").strip().lower()
            if sub_act == "batch":
                continue
            sub_payload = op.get("payload", "")
            if isinstance(sub_payload, dict):
                sub_payload = json.dumps(sub_payload, ensure_ascii=False)
            c, scan = apply_dashboard_action(
                sub_act,
                str(op.get("deal_id") or ""),
                state,
                manual_leads,
                existing_deals,
                note_text=str(op.get("note") or ""),
                status_value=str(op.get("status") or ""),
                payload_text=str(sub_payload or ""),
            )
            total_changed += c
            any_full_scan = any_full_scan or scan
        return total_changed, any_full_scan

    if act not in ("add", "delete", "archive", "unarchive", "note"):
        return 0, False

    deleted_list: list[str] = list(state.get("deleted_ids", []))
    archived_list: list[str] = list(state.get("archived_ids", []))
    deal_notes: dict[str, str] = state.setdefault("deal_notes", {})
    deal_statuses: dict[str, str] = state.setdefault("deal_statuses", {})
    changed = 0
    needs_full_scan = False

    if act == "add":
        lead = _build_lead_from_payload(payload_text, note_text=note_text, status_value=status_value)
        if not lead:
            return 0, False
        lid = lead["id"]
        if lid in deleted_list:
            deleted_list.remove(lid)
        if lead.get("status") != "archiviato" and lid in archived_list:
            archived_list.remove(lid)
        c_url = canonicalize_url(lead.get("url", ""))
        updated_existing = False
        for i, prev in enumerate(manual_leads):
            prev_url = canonicalize_url(prev.get("url", ""))
            same_url = c_url != "https://www.facebook.com/marketplace/" and prev_url == c_url
            if prev.get("id") == lid or same_url:
                lead["id"] = prev["id"]
                manual_leads[i] = lead
                updated_existing = True
                break
        if not updated_existing:
            manual_leads.append(lead)
        state["deleted_ids"] = list(dict.fromkeys(deleted_list))[-1000:]
        state["archived_ids"] = list(dict.fromkeys(archived_list))[-1000:]
        return 1, False

    ids = [x.strip() for x in (raw_deal_ids or "").split(",") if x.strip()][:50]
    if not ids:
        return 0, False
    manual_by_id = {m.get("id"): m for m in manual_leads if isinstance(m, dict) and m.get("id")}

    if act == "note":
        clean_note = (note_text or "").strip()[:1200]
        clean_status = (status_value or "").strip().lower()
        if clean_status not in ("", "nuovo", "contattato", "trattativa", "archiviato"):
            clean_status = ""
        for did in ids:
            if did in manual_by_id:
                manual_by_id[did]["notes"] = clean_note
                if clean_status:
                    manual_by_id[did]["status"] = clean_status
                changed += 1
            else:
                deal_notes[did] = clean_note
                if clean_status:
                    deal_statuses[did] = clean_status
                if did in existing_deals:
                    existing_deals[did].notes = clean_note
                    if clean_status:
                        existing_deals[did].status = clean_status
                if clean_status == "archiviato" and did not in archived_list:
                    archived_list.append(did)
                    if did in existing_deals:
                        existing_deals[did].verdict = "ARCHIVED"
                elif clean_status in ("nuovo", "contattato", "trattativa") and did in archived_list:
                    archived_list.remove(did)
                    needs_full_scan = True
                changed += 1

    elif act == "delete":
        del_set = set(ids)
        for did in ids:
            if did not in deleted_list:
                deleted_list.append(did)
                changed += 1
            if did in archived_list:
                archived_list.remove(did)
            if did in existing_deals:
                del existing_deals[did]
                changed += 1
        before_len = len(manual_leads)
        manual_leads[:] = [m for m in manual_leads if m.get("id") not in del_set]
        if len(manual_leads) != before_len:
            changed += before_len - len(manual_leads)

    elif act == "archive":
        for did in ids:
            if did in manual_by_id:
                if manual_by_id[did].get("status") != "archiviato":
                    manual_by_id[did]["status"] = "archiviato"
                    changed += 1
            else:
                if did not in archived_list:
                    archived_list.append(did)
                    changed += 1
                if did in existing_deals:
                    existing_deals[did].verdict = "ARCHIVED"
                    existing_deals[did].status = "archiviato"
                    changed += 1

    elif act == "unarchive":
        for did in ids:
            if did in manual_by_id:
                if manual_by_id[did].get("status") == "archiviato":
                    manual_by_id[did]["status"] = "nuovo"
                    changed += 1
            if did in archived_list:
                archived_list.remove(did)
                changed += 1
            if did not in manual_by_id:
                # Per ripristinare score/verdetto originali di un annuncio automatico serve rivalutarlo
                needs_full_scan = True

    state["deleted_ids"] = list(dict.fromkeys(deleted_list))[-1000:]
    state["archived_ids"] = list(dict.fromkeys(archived_list))[-1000:]
    return changed, needs_full_scan


def run_radar(
    dry_run: bool = False,
    no_telegram: bool = False,
    no_email: bool = False,
    no_network: bool = False,
    force_write: bool = False,
) -> dict[str, Any]:
    load_dotenv_if_present(ROOT_DIR / ".env")

    rules = _read_json(ROOT_DIR / "config" / "rules.json", {})
    sources_cfg = _read_json(ROOT_DIR / "config" / "sources.json", {})
    manual_leads: list[dict[str, Any]] = _read_json(ROOT_DIR / "data" / "manual_leads.json", [])
    state: dict[str, Any] = _read_json(
        ROOT_DIR / "data" / "state.json",
        {"seen_ids": {}, "notified_ids": [], "telegram_offset": 0, "last_run_utc": None, "deals": [], "source_health": []},
    )
    prev_dashboard = _read_json(ROOT_DIR / "docs" / "data" / "deals.json", {})
    prev_semantic = _semantic_snapshot(copy.deepcopy(state), prev_dashboard)
    prev_manual_snapshot = json.dumps(manual_leads, sort_keys=True, ensure_ascii=False)

    seen_ids: dict[str, str] = state.get("seen_ids", {})
    existing_deals: dict[str, EvaluatedDeal] = {
        d["id"]: _deal_from_dict(d) for d in state.get("deals", []) if isinstance(d, dict) and d.get("id")
    }

    # 0. Gestisci eventuale azione diretta dalla dashboard web o da Antigravity Remote (add/delete/archive/unarchive/note)
    dash_action = (os.environ.get("RADAR_ACTION") or "").strip().lower()
    dash_deal_ids = (os.environ.get("RADAR_DEAL_ID") or "").strip()
    dash_note = os.environ.get("RADAR_NOTE") or ""
    dash_status = os.environ.get("RADAR_STATUS") or ""
    dash_payload = os.environ.get("RADAR_PAYLOAD") or ""
    fast_sync_only = False
    if (dash_action in ("delete", "archive", "unarchive", "note") and dash_deal_ids) or (
        dash_action in ("add", "batch") and dash_payload
    ):
        changed_cnt, needs_full_scan = apply_dashboard_action(
            dash_action,
            dash_deal_ids,
            state,
            manual_leads,
            existing_deals,
            note_text=dash_note,
            status_value=dash_status,
            payload_text=dash_payload,
        )
        print(f"[Dashboard Sync] Azione={dash_action} | ID={dash_deal_ids or 'add'} | modifiche={changed_cnt}")
        if changed_cnt > 0:
            force_write = True
        if not needs_full_scan:
            fast_sync_only = True

    # 1. Processa eventuali comandi Telegram (/add, /note, /archive, /del, /status)
    if not fast_sync_only and not no_telegram and not no_network:
        manual_leads, cmd_count = process_incoming_commands(
            state=state,
            manual_leads=manual_leads,
            rules=rules,
            active_deals=list(existing_deals.values()),
            dry_run=dry_run,
        )
        if cmd_count:
            print(f"[Telegram] Processati {cmd_count} comandi in ingresso.")

    # 2. Raccogli gli annunci da tutte le sorgenti configurate (saltato in fast_sync_only per risposta in ~4s)
    raw_listings: list[RawListing] = []
    health_reports: list[SourceHealth] = []

    if fast_sync_only:
        health_reports = [
            SourceHealth(**h)
            for h in state.get("source_health", [])
            if isinstance(h, dict) and h.get("source_id")
        ]
    elif not no_network:
        rss_items, rss_health = fetch_rss_sources(sources_cfg)
        raw_listings.extend(rss_items)
        health_reports.extend(rss_health)

        hwu_items, hwu_health = fetch_hwupgrade_sources(sources_cfg, seen_ids)
        raw_listings.extend(hwu_items)
        health_reports.extend(hwu_health)

        tgch_items, tgch_health = fetch_telegram_channels(sources_cfg)
        raw_listings.extend(tgch_items)
        health_reports.extend(tgch_health)

        if not no_email:
            email_items, email_health = fetch_email_hub(sources_cfg)
            raw_listings.extend(email_items)
            health_reports.append(email_health)
        else:
            health_reports.append(
                SourceHealth("email_hub", "Hub Email IMAP", "skipped", message="Saltato (--no-email)")
            )

    # 3. Aggiungi le piste manuali (sempre rivalutate con le regole aggiornate)
    for lead in manual_leads:
        raw_listings.append(
            RawListing(
                id=lead["id"],
                title=lead["title"],
                url=lead.get("url", "https://www.facebook.com/marketplace/"),
                source=lead.get("source", "Manuale"),
                source_id="manual",
                body=lead.get("raw_text", ""),
                published_at=lead.get("added_at", ""),
                price_hint=lead.get("price"),
                location_hint=lead.get("location", ""),
                is_manual=True,
                manual_status=lead.get("status", "nuovo"),
                manual_notes=lead.get("notes", ""),
            )
        )

    # 4. Valuta tutti gli annunci col motore di scoring rigido
    now_iso = datetime.now(timezone.utc).isoformat()
    deleted_ids = set(state.get("deleted_ids", []))
    archived_ids = set(state.get("archived_ids", []))
    deal_notes: dict[str, str] = state.get("deal_notes", {})
    deal_statuses: dict[str, str] = state.get("deal_statuses", {})
    matched_by_source: dict[str, int] = {}
    new_matches = 0

    for item in raw_listings:
        seen_ids.setdefault(item.id, now_iso)
        if item.id in deleted_ids:
            continue
        evaluated = evaluate_listing(item, rules)
        if evaluated is None:
            # Rimuove subito eventuali deal "zombie" precedentemente salvati se ora vengono esclusi da rules.json o venduti
            if not item.is_manual and item.id in existing_deals:
                del existing_deals[item.id]
            continue

        if item.id in archived_ids:
            evaluated.verdict = "ARCHIVED"
            evaluated.status = "archiviato"

        matched_by_source[item.source_id] = matched_by_source.get(item.source_id, 0) + 1
        if item.id in existing_deals:
            prev = existing_deals[item.id]
            evaluated.first_seen_at = prev.first_seen_at or now_iso
            if not evaluated.is_manual:
                if item.id not in archived_ids:
                    evaluated.status = deal_statuses.get(item.id, prev.status)
                evaluated.notes = deal_notes.get(item.id, prev.notes)
        else:
            if not evaluated.is_manual:
                if item.id in deal_notes:
                    evaluated.notes = deal_notes[item.id]
                if item.id in deal_statuses and item.id not in archived_ids:
                    evaluated.status = deal_statuses[item.id]
            new_matches += 1
        existing_deals[item.id] = evaluated

    # Rimuove annunci eliminati, manuali cancellati o di sorgenti disabilitate
    disabled_source_ids = {
        s["id"]
        for key in ("rss_sources", "hwupgrade_sources", "telegram_channels")
        for s in sources_cfg.get(key, [])
        if not s.get("enabled", True)
    }
    manual_ids = {m["id"] for m in manual_leads}
    for did in list(existing_deals.keys()):
        d = existing_deals[did]
        low_url = (d.url or "").lower()
        is_service_junk = (
            any(
                h in low_url
                for h in (
                    "deletetracking",
                    "keepa.com/user/",
                    "keepa.com/manage",
                    "keepa.com/channels",
                    "token=",
                    "assistenza.subito.it",
                    "/hc/it/articles/",
                )
            )
            or low_url.rstrip("/") == "https://keepa.com"
            or (
                d.source_id == "email_subito"
                and d.verdict == "CHECK_NO_PRICE"
                and (
                    ("per te" in (d.title or "").lower() and "annunc" in (d.title or "").lower())
                    or (d.title or "").strip().lower() in ("vai all'annuncio", "scopri di più", "scopri di piu")
                )
            )
            or (
                d.category == "ssd_2tb_pcie4"
                and not d.is_manual
                and (
                    (
                        bool(re.search(r"\b(?:1\s*(?:tb|to)|512\s*(?:gb|go)|500\s*(?:gb|go)|256\s*(?:gb|go))\b", d.title or "", re.IGNORECASE))
                        or d.source_id == "email_ebay"
                    )
                    and not bool(re.search(r"\b(?:2\s*(?:tb|to)|4\s*(?:tb|to))\b", d.title or "", re.IGNORECASE))
                )
            )
        )
        if (
            did in deleted_ids
            or is_service_junk
            or (d.is_manual and did not in manual_ids)
            or (not d.is_manual and d.source_id in disabled_source_ids)
        ):
            del existing_deals[did]
        elif did in archived_ids:
            d.verdict = "ARCHIVED"
            d.status = "archiviato"
        elif not d.is_manual:
            if did in deal_notes:
                d.notes = deal_notes[did]
            if did in deal_statuses:
                d.status = deal_statuses[did]

    if not fast_sync_only:
        for h in health_reports:
            if h.source_id == "email_hub":
                h.matched = sum(v for k, v in matched_by_source.items() if k.startswith("email_"))
            else:
                h.matched = matched_by_source.get(h.source_id, 0)

    final_deals = deduplicate_deals(_prune_old_deals(existing_deals, max_age_days=21))

    # 5. Invia alert push su Telegram per nuovi annunci validi o ribassi >= 5%
    sent_alerts = 0
    if not fast_sync_only and not no_telegram and not no_network:
        sent_alerts = send_new_deal_alerts(final_deals, state, rules, dry_run=dry_run)

    # 6. Prepara snapshot dashboard e verifica se c'e una variazione sostanziale (evita churn di commit/Pages!)
    dashboard_payload = build_dashboard_payload(final_deals, health_reports, rules, generated_at_utc=now_iso)
    new_semantic = _semantic_snapshot(state, dashboard_payload)
    new_manual_snapshot = json.dumps(manual_leads, sort_keys=True, ensure_ascii=False)
    has_meaningful_change = (
        force_write
        or new_semantic != prev_semantic
        or new_manual_snapshot != prev_manual_snapshot
        or sent_alerts > 0
        or _heartbeat_due(state.get("last_run_utc"))
    )

    if not dry_run and has_meaningful_change:
        export_dashboard_json(
            deals=final_deals,
            health=health_reports,
            rules=rules,
            output_path=ROOT_DIR / "docs" / "data" / "deals.json",
        )
        if len(seen_ids) > 4000:
            items_sorted = sorted(seen_ids.items(), key=lambda kv: kv[1])[-4000:]
            seen_ids = dict(items_sorted)
        state["seen_ids"] = seen_ids
        state["last_run_utc"] = now_iso
        state["deals"] = [d.to_dict() for d in final_deals]
        state["source_health"] = [h.to_dict() for h in health_reports]
        _write_json(ROOT_DIR / "data" / "state.json", state)
        _write_json(ROOT_DIR / "data" / "manual_leads.json", manual_leads)

    write_note = "SALVATO" if (not dry_run and has_meaningful_change) else "INVARIATO (commit risparmiato)"
    print(
        f"[PC Deal Radar] Completato ({write_note}) | Sorgenti: {len(health_reports)} | "
        f"Annunci letti: {len(raw_listings)} | Nuovi match: {new_matches} | "
        f"Attivi in dashboard: {dashboard_payload['meta']['counts']['active_total']} | "
        f"Alert Telegram inviati: {sent_alerts}"
    )
    for h in health_reports:
        print(f"  - [{h.status.upper():7}] {h.name}: {h.message} (match={h.matched})")
    return dashboard_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="PC Deal Radar — Monitor 5080 / 5070 Ti / 4080 Super / AM5")
    parser.add_argument("--dry-run", action="store_true", help="Non modifica state.json e non invia Telegram")
    parser.add_argument("--no-telegram", action="store_true", help="Salta l'integrazione Telegram")
    parser.add_argument("--no-email", action="store_true", help="Salta l'Hub Email IMAP")
    parser.add_argument("--no-network", action="store_true", help="Modalità offline (solo piste manuali)")
    parser.add_argument("--force-write", action="store_true", help="Forza la scrittura di state.json e deals.json")
    args = parser.parse_args()
    run_radar(
        dry_run=args.dry_run,
        no_telegram=args.no_telegram,
        no_email=args.no_email,
        no_network=args.no_network,
        force_write=args.force_write,
    )


if __name__ == "__main__":
    main()
