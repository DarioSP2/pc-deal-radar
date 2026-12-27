from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from radar.collectors.email_hub import fetch_email_hub
from radar.collectors.hwupgrade import fetch_hwupgrade_sources
from radar.collectors.rss_forum import fetch_rss_sources
from radar.collectors.telegram_channel import fetch_telegram_channels
from radar.dashboard import export_dashboard_json
from radar.models import EvaluatedDeal, RawListing, SourceHealth
from radar.scoring import evaluate_listing
from radar.telegram_bot import process_incoming_commands, send_new_deal_alerts

ROOT_DIR = Path(__file__).resolve().parent.parent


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


def _prune_old_deals(deals_by_id: dict[str, EvaluatedDeal], max_age_days: int = 21) -> list[EvaluatedDeal]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    kept: list[EvaluatedDeal] = []
    for deal in deals_by_id.values():
        if deal.is_manual:
            kept.append(deal)
            continue
        try:
            ts = datetime.fromisoformat(deal.first_seen_at.replace("Z", "+00:00"))
            if ts >= cutoff:
                kept.append(deal)
        except Exception:
            kept.append(deal)
    return kept


def run_radar(
    dry_run: bool = False,
    no_telegram: bool = False,
    no_email: bool = False,
    no_network: bool = False,
) -> dict[str, Any]:
    load_dotenv_if_present(ROOT_DIR / ".env")

    rules = _read_json(ROOT_DIR / "config" / "rules.json", {})
    sources_cfg = _read_json(ROOT_DIR / "config" / "sources.json", {})
    manual_leads: list[dict[str, Any]] = _read_json(ROOT_DIR / "data" / "manual_leads.json", [])
    state: dict[str, Any] = _read_json(
        ROOT_DIR / "data" / "state.json",
        {"seen_ids": {}, "notified_ids": [], "telegram_offset": 0, "last_run_utc": None, "deals": [], "source_health": []},
    )

    seen_ids: dict[str, str] = state.get("seen_ids", {})
    existing_deals: dict[str, EvaluatedDeal] = {
        d["id"]: _deal_from_dict(d) for d in state.get("deals", []) if isinstance(d, dict) and d.get("id")
    }

    # 1. Processa eventuali comandi inviati dall'utente al Bot Telegram (/add, /note, /archive, /status)
    if not no_telegram and not no_network:
        manual_leads, cmd_count = process_incoming_commands(
            state=state,
            manual_leads=manual_leads,
            rules=rules,
            active_deals=list(existing_deals.values()),
            dry_run=dry_run,
        )
        if cmd_count:
            print(f"[Telegram] Processati {cmd_count} comandi in ingresso.")

    # 2. Raccogli gli annunci da tutte le sorgenti configurate
    raw_listings: list[RawListing] = []
    health_reports: list[SourceHealth] = []

    if not no_network:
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
    matched_by_source: dict[str, int] = {}
    new_matches = 0

    for item in raw_listings:
        seen_ids.setdefault(item.id, now_iso)
        if item.id in deleted_ids:
            continue
        evaluated = evaluate_listing(item, rules)
        if evaluated is None:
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
                    evaluated.status = prev.status
                evaluated.notes = prev.notes
        else:
            new_matches += 1
        existing_deals[item.id] = evaluated

    # Rimuove eventuali annunci eliminati (manuali o automatici) e applica archiviati
    manual_ids = {m["id"] for m in manual_leads}
    for did in list(existing_deals.keys()):
        if did in deleted_ids or (existing_deals[did].is_manual and did not in manual_ids):
            del existing_deals[did]
        elif did in archived_ids:
            existing_deals[did].verdict = "ARCHIVED"
            existing_deals[did].status = "archiviato"

    for h in health_reports:
        if h.source_id == "email_hub":
            h.matched = sum(v for k, v in matched_by_source.items() if k.startswith("email_"))
        else:
            h.matched = matched_by_source.get(h.source_id, 0)

    final_deals = _prune_old_deals(existing_deals, max_age_days=21)

    # 5. Invia alert push su Telegram per nuovi annunci validi
    sent_alerts = 0
    if not no_telegram and not no_network:
        sent_alerts = send_new_deal_alerts(final_deals, state, rules, dry_run=dry_run)

    # 6. Esporta docs/data/deals.json per la Dashboard Web mobile-first
    dashboard_payload = export_dashboard_json(
        deals=final_deals,
        health=health_reports,
        rules=rules,
        output_path=ROOT_DIR / "docs" / "data" / "deals.json",
    )

    # 7. Salva stato e piste manuali aggiornate
    if not dry_run:
        # Limita seen_ids agli ultimi 4000 per mantenere state.json snello
        if len(seen_ids) > 4000:
            items_sorted = sorted(seen_ids.items(), key=lambda kv: kv[1])[-4000:]
            seen_ids = dict(items_sorted)
        state["seen_ids"] = seen_ids
        state["last_run_utc"] = now_iso
        state["deals"] = [d.to_dict() for d in final_deals]
        state["source_health"] = [h.to_dict() for h in health_reports]
        _write_json(ROOT_DIR / "data" / "state.json", state)
        _write_json(ROOT_DIR / "data" / "manual_leads.json", manual_leads)

    print(
        f"[PC Deal Radar] Completato | Sorgenti: {len(health_reports)} | "
        f"Annunci letti: {len(raw_listings)} | Nuovi match: {new_matches} | "
        f"Attivi in dashboard: {dashboard_payload['meta']['counts']['active_total']} | "
        f"Alert Telegram inviati: {sent_alerts}"
    )
    for h in health_reports:
        print(f"  - [{h.status.upper():7}] {h.name}: {h.message} (match={h.matched})")
    return dashboard_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="PC Deal Radar — Monitor 5070 Ti / 4080 Super / AM5")
    parser.add_argument("--dry-run", action="store_true", help="Non modifica state.json e non invia Telegram")
    parser.add_argument("--no-telegram", action="store_true", help="Salta l'integrazione Telegram")
    parser.add_argument("--no-email", action="store_true", help="Salta l'Hub Email IMAP")
    parser.add_argument("--no-network", action="store_true", help="Modalità offline (solo piste manuali)")
    args = parser.parse_args()
    run_radar(
        dry_run=args.dry_run,
        no_telegram=args.no_telegram,
        no_email=args.no_email,
        no_network=args.no_network,
    )


if __name__ == "__main__":
    main()
