from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from radar.models import EvaluatedDeal, RawListing
from radar.scoring import evaluate_listing, extract_price, make_stable_id

RE_URL = re.compile(r"https?://[^\s<>\"'\)\]]+")

VERDICT_BADGES: dict[str, str] = {
    "HOT_5070TI": "🔥 PRIORITÀ 5070 Ti",
    "WATCH_5070TI": "👀 5070 Ti DA TRATTARE",
    "AFFARONE_4080S": "💎 4080 SUPER AFFARONE",
    "HOT_HYBRID": "🧩 IBRIDO AM5",
    "SUSPECT_SCAM": "⚠️ SOSPETTO TRUFFA / ESCA",
    "CHECK_NO_PRICE": "🔎 SENZA PREZZO (VERIFICA)",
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


def format_deal_message(deal: EvaluatedDeal, dashboard_url: str = "") -> str:
    badge = VERDICT_BADGES.get(deal.verdict, deal.verdict)
    price_str = f"{deal.price:,.0f} €".replace(",", ".") if deal.price is not None else "Prezzo N/D"
    loc_flag = "📍 " if deal.is_local else "🌍 "
    specs = [s for s in (deal.gpu, deal.cpu, deal.ram, deal.storage, deal.psu) if s and s != "—"]

    lines = [
        f"<b>{html.escape(badge)}</b>  |  Score <b>{deal.score}/100</b>",
        f"💰 <b>{html.escape(price_str)}</b>  —  {loc_flag}{html.escape(deal.location)}",
        f"📌 {html.escape(deal.title)}",
        f"🔎 Fonte: <i>{html.escape(deal.source)}</i>",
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
    """Splitta un riepilogo multi-annuncio (es. copia-incolla da Meta Muse) in singoli blocchi."""
    cleaned = raw_text.strip()
    if not cleaned:
        return []

    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    # Se ci sono piu righe che iniziano con elenco puntato/numerato o contengono URL distinti, splitta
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
    urls = RE_URL.findall(entry_text)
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
        res = _tg_request(token, "getUpdates", {"offset": offset, "timeout": 1, "limit": 30})
    except Exception as exc:
        print(f"[Telegram] Errore getUpdates: {exc}")
        return manual_leads, 0

    if not res.get("ok"):
        return manual_leads, 0

    updates = res.get("result", [])
    processed = 0
    max_update_id = offset - 1

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid > max_update_id:
            max_update_id = uid

        msg = upd.get("message") or upd.get("edited_message")
        if not msg:
            continue
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if chat_id != allowed_chat:
            continue  # Sicurezza: accetta comandi solo dalla chat del proprietario

        text = (msg.get("text") or msg.get("caption") or "").strip()
        if not text:
            continue
        processed += 1

        low = text.lower()
        if low.startswith("/help") or low.startswith("/start"):
            reply = (
                "<b>PC Deal Radar — Comandi rapidi</b>\n"
                "• Incolla un annuncio FB/Wallapop (o un riepilogo di <b>Meta Muse</b>) oppure usa <code>/add testo + link</code>\n"
                "• <code>/status</code> — riepilogo piste e ultimi alert\n"
                "• <code>/note &lt;parola&gt; &lt;nota&gt;</code> — aggiorna note/stato di una pista\n"
                "• <code>/archive &lt;parola&gt;</code> — archivia un annuncio su tutti i dispositivi\n"
                "• <code>/del &lt;parola&gt;</code> — elimina permanentemente un annuncio su tutti i dispositivi\n"
            )
            if not dry_run:
                send_message(token, allowed_chat, reply)

        elif low.startswith("/status"):
            top = sorted(
                [d for d in active_deals if d.verdict != "ARCHIVED"],
                key=lambda x: (-x.score, x.price or 99999),
            )[:5]
            lines = [f"📊 <b>PC Deal Radar — Stato</b> ({len(active_deals)} voci in dashboard)"]
            for d in top:
                p = f"{d.price:,.0f} €".replace(",", ".") if d.price else "N/D"
                lines.append(f"• [{d.score}] <b>{p}</b> — {html.escape(d.title[:70])} ({html.escape(d.status)})")
            if dashboard_url:
                lines.append(f'\n🌐 <a href="{html.escape(dashboard_url)}">Apri Dashboard Mobile</a>')
            if not dry_run:
                send_message(token, allowed_chat, "\n".join(lines))

        elif low.startswith("/archive "):
            needle = text[9:].strip().lower()
            changed = []
            archived_ids = set(state.get("archived_ids", []))
            for lead in manual_leads:
                hay = f"{lead.get('id', '')} {lead.get('title', '')} {lead.get('location', '')}".lower()
                if needle and needle in hay and lead.get("status") != "archiviato":
                    lead["status"] = "archiviato"
                    changed.append(lead["title"][:60])
            for deal in active_deals:
                hay = f"{deal.id} {deal.title} {deal.location} {deal.source}".lower()
                if needle and needle in hay and not deal.is_manual and deal.id not in archived_ids:
                    archived_ids.add(deal.id)
                    changed.append(deal.title[:60])
            if not dry_run:
                state["archived_ids"] = sorted(archived_ids)[-1000:]
            msg_out = (
                "🗄️ Archiviati:\n" + "\n".join(f"• {html.escape(c)}" for c in changed)
                if changed
                else f"Nessun annuncio trovato per <code>{html.escape(needle)}</code>."
            )
            if not dry_run:
                send_message(token, allowed_chat, msg_out)

        elif low.startswith("/del ") or low.startswith("/delete "):
            needle = text.split(" ", 1)[1].strip().lower()
            removed = []
            deleted_ids = set(state.get("deleted_ids", []))
            kept_leads = []
            for lead in manual_leads:
                hay = f"{lead.get('id', '')} {lead.get('title', '')} {lead.get('location', '')}".lower()
                if needle and needle in hay:
                    removed.append(lead["title"][:60])
                    deleted_ids.add(lead["id"])
                else:
                    kept_leads.append(lead)
            manual_leads[:] = kept_leads
            for deal in active_deals:
                hay = f"{deal.id} {deal.title} {deal.location} {deal.source}".lower()
                if needle and needle in hay and deal.id not in deleted_ids:
                    deleted_ids.add(deal.id)
                    removed.append(deal.title[:60])
            if not dry_run:
                state["deleted_ids"] = sorted(deleted_ids)[-1000:]
            msg_out = (
                "🗑️ Eliminati permanentemente:\n" + "\n".join(f"• {html.escape(r)}" for r in removed)
                if removed
                else f"Nessun annuncio trovato per <code>{html.escape(needle)}</code>."
            )
            if not dry_run:
                send_message(token, allowed_chat, msg_out)

        elif low.startswith("/note "):
            parts = text[6:].strip().split(" ", 1)
            if len(parts) == 2:
                needle, note_text = parts[0].lower(), parts[1].strip()
                updated = []
                for lead in manual_leads:
                    hay = f"{lead.get('id', '')} {lead.get('title', '')} {lead.get('location', '')}".lower()
                    if needle in hay:
                        for st in ("trattativa", "contattato", "archiviato", "nuovo"):
                            if note_text.lower().startswith(st):
                                lead["status"] = st
                                break
                        lead["notes"] = note_text
                        updated.append(lead["title"][:60])
                msg_out = (
                    "📝 Aggiornate:\n" + "\n".join(f"• {html.escape(u)}" for u in updated)
                    if updated
                    else f"Nessuna pista trovata per <code>{html.escape(needle)}</code>."
                )
            else:
                msg_out = "Usa: <code>/note crevalcore contattato — attesa foto fattura</code>"
            if not dry_run:
                send_message(token, allowed_chat, msg_out)

        elif low.startswith("/add") or any(k in low for k in ("http", "5070", "4080", "7800x3d", "9800x3d", "€")):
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
                        f"ℹ️ Salvato in watchlist manuale (fuori categoria 5070 Ti / 4080S / AM5): <b>{html.escape(lead['title'][:80])}</b>"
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
    notified_set = set(state.get("notified_ids", []))
    notified_sigs = set(state.get("notified_signatures", []))

    to_send = []
    for d in sorted(deals, key=lambda x: (-x.score, x.price or 99999)):
        if d.is_manual or d.verdict not in notify_verdicts or d.id in notified_set:
            continue
        sig = f"{d.source_id}|{d.title[:60].lower()}|{round(d.price or 0)}"
        if sig in notified_sigs:
            notified_set.add(d.id)
            continue
        to_send.append((d, sig))
        notified_sigs.add(sig)
        if len(to_send) >= max_per_run:
            break

    sent = 0
    for deal, _sig in to_send:
        msg = format_deal_message(deal, dashboard_url)
        if dry_run:
            print(f"[DRY-RUN Telegram] {deal.verdict} | {deal.title}")
            sent += 1
            continue
        if send_message(token, chat_id, msg):
            notified_set.add(deal.id)
            sent += 1

    if not dry_run:
        state["notified_ids"] = sorted(notified_set)[-1000:]
        state["notified_signatures"] = sorted(notified_sigs)[-1000:]
    return sent
