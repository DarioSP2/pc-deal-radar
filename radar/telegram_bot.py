from __future__ import annotations

import html
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from typing import Any

from radar.models import EvaluatedDeal, RawListing
from radar.scoring import canonicalize_url, evaluate_listing, extract_price, make_stable_id

RE_URL = re.compile(r"https?://[^\s<>\"'\)\]]+")

VERDICT_BADGES: dict[str, str] = {
    "HOT_5080": "🦄 UNICORNO RTX 5080",
    "HOT_5070TI": "🔥 PRIORITÀ 5070 Ti",
    "WATCH_5070TI": "👀 5070 Ti DA TRATTARE",
    "AFFARONE_4080S": "💎 4080 SUPER AFFARONE",
    "HOT_HYBRID": "🧩 IBRIDO AM5",
    "SUSPECT_SCAM": "⚠️ SOSPETTO TRUFFA / ESCA",
    "CHECK_NO_PRICE": "🔎 SENZA PREZZO (VERIFICA)",
}

VERDICT_RANK: dict[str, int] = {
    "HOT_5080": 5,
    "HOT_5070TI": 4,
    "AFFARONE_4080S": 3,
    "WATCH_5070TI": 2,
    "HOT_HYBRID": 2,
    "CHECK_NO_PRICE": 1,
    "SUSPECT_SCAM": 0,
}


def _tg_request(token: str, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_message(token: str, chat_id: str, text: str, disable_preview: bool = True) -> bool:
    try:
        res = _tg_request(
            token,
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text[:4000],
                "parse_mode": "HTML",
                "disable_web_page_preview": disable_preview,
            },
        )
        return bool(res.get("ok"))
    except Exception as exc:
        print(f"[Telegram] Errore invio messaggio: {exc}")
        return False


def format_deal_message(deal: EvaluatedDeal, dashboard_url: str = "", price_drop_from: float | None = None) -> str:
    badge = VERDICT_BADGES.get(deal.verdict, deal.verdict)
    price_str = f"{deal.price:,.0f} €".replace(",", ".") if deal.price is not None else "Prezzo N/D"
    loc_flag = "📍 " if deal.is_local else "🌍 "
    specs = [s for s in (deal.gpu, deal.cpu, deal.ram, deal.storage, deal.psu) if s and s != "—"]

    header = f"<b>{html.escape(badge)}</b>  |  Score <b>{deal.score}/100</b>"
    if price_drop_from is not None and deal.price is not None:
        old_s = f"{price_drop_from:,.0f} €".replace(",", ".")
        header = f"📉 <b>RIBASSO DA {html.escape(old_s)}!</b>\n" + header

    lines = [
        header,
        f"💰 <b>{html.escape(price_str)}</b>  —  {loc_flag}{html.escape(deal.location)}",
        f"📌 {html.escape(deal.title)}",
        f"🔎 Fonte: <i>{html.escape(deal.source)}</i>  (<code>{html.escape(deal.id)}</code>)",
    ]
    if specs:
        lines.append(f"⚙️ <code>{html.escape(' · '.join(specs))}</code>")
    if deal.target_price_hint:
        lines.append(f"🎯 {html.escape(deal.target_price_hint)}")
    for w in deal.warnings[:2]:
        lines.append(f"⚠️ {html.escape(w)}")

    link_line = f'👉 <a href="{html.escape(deal.url)}">Apri annuncio</a>'
    if dashboard_url:
        link_line += f'  |  <a href="{html.escape(dashboard_url)}">Dashboard</a>'
    lines.append(link_line)
    return "\n".join(lines)


def split_pasted_entries(raw_text: str) -> list[str]:
    """Splitta un riepilogo multi-annuncio (es. copia-incolla da Meta Muse) SOLO se ci sono >= 2 URL distinti.
    Evita di spezzare i pallini componenti (• CPU, • GPU, • RAM) di un singolo PC incollato da Subito/FB!"""
    cleaned = raw_text.strip()
    if not cleaned:
        return []

    unique_urls = {canonicalize_url(u) for u in RE_URL.findall(cleaned)}
    if len(unique_urls) < 2:
        return [cleaned]

    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    bullet_lines = [ln for ln in lines if re.match(r"^(?:[-•*]|\d+[\.\)])\s+", ln)]
    url_lines = [ln for ln in lines if RE_URL.search(ln)]

    if len(bullet_lines) >= 2:
        blocks: list[str] = []
        current: list[str] = []
        for ln in lines:
            if re.match(r"^(?:[-•*]|\d+[\.\)])\s+", ln) and current:
                blocks.append("\n".join(current))
                current = [re.sub(r"^(?:[-•*]|\d+[\.\)])\s+", "", ln)]
            else:
                current.append(re.sub(r"^(?:[-•*]|\d+[\.\)])\s+", "", ln))
        if current:
            blocks.append("\n".join(current))
        return blocks

    if len(url_lines) >= 2:
        return url_lines

    return [cleaned]


def parse_manual_entry_from_text(entry_text: str) -> dict[str, Any]:
    urls = [canonicalize_url(u) for u in RE_URL.findall(entry_text)]
    url = urls[0] if urls else "https://www.facebook.com/marketplace/"
    text_no_url = RE_URL.sub("", entry_text).strip()
    first_line = text_no_url.splitlines()[0].strip() if text_no_url else "Annuncio manuale"
    title = first_line[:160]
    price = extract_price(entry_text)

    source = "Telegram / Manuale"
    low_url = url.lower()
    if "facebook.com" in low_url or "fb.com" in low_url:
        source = "Facebook Marketplace (via Bot/Muse)"
    elif "wallapop.com" in low_url:
        source = "Wallapop (via Bot)"
    elif "subito.it" in low_url:
        source = "Subito.it (via Bot)"
    elif "ebay." in low_url:
        source = "eBay (via Bot)"

    now_iso = datetime.now(timezone.utc).isoformat()
    lead_id = make_stable_id("manual", url if urls else f"{title}:{price}:{now_iso[:10]}")
    return {
        "id": lead_id,
        "title": title,
        "source": source,
        "url": url,
        "price": price,
        "location": "",
        "status": "nuovo",
        "notes": "Aggiunto da Telegram",
        "raw_text": entry_text[:2500],
        "added_at": now_iso,
    }


def process_incoming_commands(
    state: dict[str, Any],
    manual_leads: list[dict[str, Any]],
    rules: dict[str, Any],
    active_deals: list[EvaluatedDeal],
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Legge i messaggi inviati dall'utente al proprio bot via getUpdates (zero server 24/7)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    allowed_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    dashboard_url = os.environ.get("DASHBOARD_URL", "").strip()
    if not token or not allowed_chat:
        return manual_leads, 0

    offset = int(state.get("telegram_offset", 0))
    try:
        res = _tg_request(token, "getUpdates", {"offset": offset, "timeout": 1, "limit": 100})
    except Exception as exc:
        print(f"[Telegram] Errore getUpdates: {exc}")
        return manual_leads, 0

    if not res.get("ok"):
        return manual_leads, 0

    updates = res.get("result", [])
    processed = 0
    max_update_id = offset - 1
    deal_notes: dict[str, str] = state.setdefault("deal_notes", {})
    deal_statuses: dict[str, str] = state.setdefault("deal_statuses", {})

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid > max_update_id:
            max_update_id = uid

        msg = upd.get("message") or upd.get("edited_message")
        if not msg:
            continue
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if chat_id != allowed_chat:
            continue

        text = (msg.get("text") or msg.get("caption") or "").strip()
        if not text:
            continue
        processed += 1

        low = text.lower()
        if low.startswith("/help") or low.startswith("/start"):
            reply = (
                "<b>PC Deal Radar — Comandi rapidi</b>\n"
                "• Incolla un annuncio FB/Wallapop (o riepilogo <b>Meta Muse</b>) oppure <code>/add testo + link</code>\n"
                "• <code>/status</code> — riepilogo piste e ultimi alert\n"
                "• <code>/note &lt;id o parola&gt; &lt;nota&gt;</code> — aggiorna note/stato su qualsiasi annuncio\n"
                "• <code>/archive &lt;id o parola&gt;</code> — archivia (usa <code>/archive!</code> per archivio multiplo &gt;2)\n"
                "• <code>/del &lt;id o parola&gt;</code> — elimina permanentemente (usa <code>/del!</code> per &gt;2 match)\n"
            )
            if not dry_run:
                send_message(token, allowed_chat, reply)

        elif low.startswith("/status"):
            top = sorted(
                [d for d in active_deals if d.verdict != "ARCHIVED"],
                key=lambda x: (-x.score, x.price or 99999),
            )[:6]
            lines = [f"📊 <b>PC Deal Radar — Stato</b> ({len(top)} top su {len(active_deals)} voci)"]
            for d in top:
                p = f"{d.price:,.0f} €".replace(",", ".") if d.price else "N/D"
                lines.append(
                    f"• [{d.score}] <b>{p}</b> — {html.escape(d.title[:58])} (<code>{html.escape(d.id)}</code>)"
                )
            if dashboard_url:
                lines.append(f'\n🌐 <a href="{html.escape(dashboard_url)}">Apri Dashboard Mobile</a>')
            if not dry_run:
                send_message(token, allowed_chat, "\n".join(lines))

        elif low.startswith("/archive ") or low.startswith("/archive! "):
            force_bulk = low.startswith("/archive! ")
            needle = text.split(" ", 1)[1].strip().lower()
            matched_leads = [
                lead
                for lead in manual_leads
                if needle and needle in f"{lead.get('id', '')} {lead.get('title', '')} {lead.get('location', '')}".lower()
                and lead.get("status") != "archiviato"
            ]
            matched_auto = [
                deal
                for deal in active_deals
                if not deal.is_manual
                and deal.verdict != "ARCHIVED"
                and needle
                and needle in f"{deal.id} {deal.title} {deal.location} {deal.source}".lower()
            ]
            total_hits = len(matched_leads) + len(matched_auto)
            if total_hits > 2 and not force_bulk:
                preview = [f"• <code>{html.escape(x['id'])}</code> — {html.escape(x['title'][:50])}" for x in matched_leads] + [
                    f"• <code>{html.escape(d.id)}</code> — {html.escape(d.title[:50])}" for d in matched_auto
                ]
                msg_out = (
                    f"⚠️ <code>{html.escape(needle)}</code> corrisponde a <b>{total_hits} annunci</b>. "
                    f"Specifica l'ID oppure usa <code>/archive! {html.escape(needle)}</code>:\n" + "\n".join(preview[:8])
                )
            elif total_hits == 0:
                msg_out = f"Nessun annuncio trovato per <code>{html.escape(needle)}</code>."
            else:
                archived_ids = set(state.get("archived_ids", []))
                changed = []
                for lead in matched_leads:
                    lead["status"] = "archiviato"
                    changed.append(lead["title"][:60])
                for deal in matched_auto:
                    archived_ids.add(deal.id)
                    changed.append(deal.title[:60])
                if not dry_run:
                    state["archived_ids"] = list(dict.fromkeys(list(state.get("archived_ids", [])) + list(archived_ids)))[-1000:]
                msg_out = "🗄️ Archiviati:\n" + "\n".join(f"• {html.escape(c)}" for c in changed)
            if not dry_run:
                send_message(token, allowed_chat, msg_out)

        elif low.startswith("/del ") or low.startswith("/delete ") or low.startswith("/del! "):
            force_bulk = low.startswith("/del! ")
            needle = text.split(" ", 1)[1].strip().lower()
            matched_leads = [
                lead
                for lead in manual_leads
                if needle and needle in f"{lead.get('id', '')} {lead.get('title', '')} {lead.get('location', '')}".lower()
            ]
            matched_auto = [
                deal
                for deal in active_deals
                if not deal.is_manual
                and needle
                and needle in f"{deal.id} {deal.title} {deal.location} {deal.source}".lower()
            ]
            total_hits = len(matched_leads) + len(matched_auto)
            if total_hits > 2 and not force_bulk:
                preview = [f"• <code>{html.escape(x['id'])}</code> — {html.escape(x['title'][:50])}" for x in matched_leads] + [
                    f"• <code>{html.escape(d.id)}</code> — {html.escape(d.title[:50])}" for d in matched_auto
                ]
                msg_out = (
                    f"⚠️ Protezione anti-errore: <code>{html.escape(needle)}</code> corrisponde a <b>{total_hits} annunci</b>. "
                    f"Usa l'ID esatto oppure <code>/del! {html.escape(needle)}</code>:\n" + "\n".join(preview[:8])
                )
            elif total_hits == 0:
                msg_out = f"Nessun annuncio trovato per <code>{html.escape(needle)}</code>."
            else:
                deleted_list = list(state.get("deleted_ids", []))
                removed = []
                del_lead_ids = {l["id"] for l in matched_leads}
                for l in matched_leads:
                    removed.append(l["title"][:60])
                    deleted_list.append(l["id"])
                manual_leads[:] = [l for l in manual_leads if l["id"] not in del_lead_ids]
                for d in matched_auto:
                    removed.append(d.title[:60])
                    deleted_list.append(d.id)
                if not dry_run:
                    state["deleted_ids"] = list(dict.fromkeys(deleted_list))[-1000:]
                msg_out = "🗑️ Eliminati permanentemente:\n" + "\n".join(f"• {html.escape(r)}" for r in removed)
            if not dry_run:
                send_message(token, allowed_chat, msg_out)

        elif low.startswith("/note "):
            parts = text[6:].strip().split(" ", 1)
            if len(parts) == 2:
                needle, note_text = parts[0].lower(), parts[1].strip()
                updated = []
                new_status = ""
                for st in ("trattativa", "contattato", "archiviato", "nuovo"):
                    if note_text.lower().startswith(st):
                        new_status = st
                        break
                for lead in manual_leads:
                    hay = f"{lead.get('id', '')} {lead.get('title', '')} {lead.get('location', '')}".lower()
                    if needle in hay:
                        if new_status:
                            lead["status"] = new_status
                        lead["notes"] = note_text
                        updated.append(lead["title"][:60])
                for deal in active_deals:
                    if deal.is_manual:
                        continue
                    hay = f"{deal.id} {deal.title} {deal.location} {deal.source}".lower()
                    if needle in hay:
                        deal_notes[deal.id] = note_text
                        if new_status:
                            deal_statuses[deal.id] = new_status
                        updated.append(deal.title[:60])
                msg_out = (
                    "📝 Aggiornati:\n" + "\n".join(f"• {html.escape(u)}" for u in updated)
                    if updated
                    else f"Nessun annuncio trovato per <code>{html.escape(needle)}</code>."
                )
            else:
                msg_out = "Usa: <code>/note crevalcore contattato — attesa foto fattura</code>"
            if not dry_run:
                send_message(token, allowed_chat, msg_out)

        elif low.startswith("/add") or any(k in low for k in ("http", "5080", "5070", "4080", "7800x3d", "9800x3d", "€")):
            payload = text[4:].strip() if low.startswith("/add") else text
            entries = split_pasted_entries(payload)
            existing_ids = {m["id"] for m in manual_leads}
            replies: list[str] = []
            for entry in entries:
                lead = parse_manual_entry_from_text(entry)
                raw = RawListing(
                    id=lead["id"],
                    title=lead["title"],
                    url=lead["url"],
                    source=lead["source"],
                    source_id="manual",
                    body=lead["raw_text"],
                    price_hint=lead["price"],
                    location_hint=lead["location"],
                    is_manual=True,
                    manual_status=lead["status"],
                    manual_notes=lead["notes"],
                )
                evaluated = evaluate_listing(raw, rules)
                if lead["id"] not in existing_ids:
                    manual_leads.append(lead)
                    existing_ids.add(lead["id"])
                if evaluated:
                    replies.append(format_deal_message(evaluated, dashboard_url))
                else:
                    replies.append(
                        f"ℹ️ Salvato in watchlist manuale: <b>{html.escape(lead['title'][:80])}</b>"
                    )
            if replies and not dry_run:
                send_message(token, allowed_chat, "\n\n──────────\n\n".join(replies[:5]))

    if not dry_run and max_update_id >= offset:
        state["telegram_offset"] = max_update_id + 1

    return manual_leads, processed


def send_new_deal_alerts(
    deals: list[EvaluatedDeal],
    state: dict[str, Any],
    rules: dict[str, Any],
    dry_run: bool = False,
) -> int:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    dashboard_url = os.environ.get("DASHBOARD_URL", "").strip()
    if not token or not chat_id:
        return 0

    notify_verdicts = set(rules.get("telegram", {}).get("notify_verdicts", []))
    max_per_run = int(rules.get("telegram", {}).get("max_notifications_per_run", 10))
    notified_list: list[str] = list(state.get("notified_ids", []))
    notified_set = set(notified_list)
    notified_sigs: list[str] = list(state.get("notified_signatures", []))
    notified_sigs_set = set(notified_sigs)
    notified_prices: dict[str, float] = dict(state.get("notified_prices", {}))
    notified_verdicts: dict[str, str] = dict(state.get("notified_verdicts", {}))

    to_send: list[tuple[EvaluatedDeal, float | None, str]] = []
    for d in sorted(deals, key=lambda x: (-x.score, x.price or 99999)):
        if d.is_manual or d.verdict not in notify_verdicts:
            continue

        sig = f"{d.source_id}|{d.title[:55].lower()}|{round(d.price or 0)}"
        prev_price = notified_prices.get(d.id)
        prev_verdict = notified_verdicts.get(d.id)

        # Ri-notifica se lo stesso annuncio cala di almeno il 5% o passa a un verdetto superiore (es. WATCH -> HOT)!
        is_price_drop = (
            d.id in notified_set
            and prev_price is not None
            and d.price is not None
            and d.price <= prev_price * 0.95
        )
        is_verdict_upgrade = (
            d.id in notified_set
            and prev_verdict is not None
            and VERDICT_RANK.get(d.verdict, 0) > VERDICT_RANK.get(prev_verdict, 0)
        )

        if d.id in notified_set and not (is_price_drop or is_verdict_upgrade):
            # Backfill per annunci notificati prima della v2 (senza prezzo/verdetto salvato) cosi i futuri ribassi scattano
            if d.price is not None and d.id not in notified_prices:
                notified_prices[d.id] = d.price
            if d.id not in notified_verdicts:
                notified_verdicts[d.id] = d.verdict
            continue
        if d.id not in notified_set and sig in notified_sigs_set:
            notified_list.append(d.id)
            notified_set.add(d.id)
            continue

        to_send.append((d, prev_price if is_price_drop else None, sig))
        notified_sigs_set.add(sig)
        if len(to_send) >= max_per_run:
            break

    sent = 0
    for deal, drop_from, sig in to_send:
        msg = format_deal_message(deal, dashboard_url, price_drop_from=drop_from)
        if dry_run:
            print(f"[DRY-RUN Telegram] {deal.verdict} | {deal.title}")
            sent += 1
            continue
        if send_message(token, chat_id, msg):
            if deal.id not in notified_set:
                notified_list.append(deal.id)
                notified_set.add(deal.id)
            notified_sigs.append(sig)
            if deal.price is not None:
                notified_prices[deal.id] = deal.price
            notified_verdicts[deal.id] = deal.verdict
            sent += 1

    if not dry_run:
        # Mantiene ordine cronologico (ultimi 1000) anziche alfabetico
        state["notified_ids"] = list(dict.fromkeys(notified_list))[-1000:]
        state["notified_signatures"] = list(dict.fromkeys(notified_sigs))[-1000:]
        state["notified_prices"] = {k: notified_prices[k] for k in state["notified_ids"] if k in notified_prices}
        state["notified_verdicts"] = {k: notified_verdicts[k] for k in state["notified_ids"] if k in notified_verdicts}
    return sent
