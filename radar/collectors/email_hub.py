from __future__ import annotations

import email
import html
import imaplib
import os
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr
from typing import Any

from radar.models import RawListing, SourceHealth
from radar.scoring import make_stable_id

RE_ANCHOR = re.compile(r'<a[^>]+href=["\'](https?://[^"\']+)["\'][^>]*>(.*?)</a>', re.S | re.I)
RE_URL = re.compile(r"https?://[^\s<>\"'\)\]]+")
RE_HTML_TAGS = re.compile(r"<[^>]+>")
RE_WS = re.compile(r"\s+")

IGNORED_LINK_HINTS = (
    "unsubscribe",
    "disiscrivi",
    "privacy",
    "help",
    "support",
    "facebook.com/tr",
    "doubleclick",
    "mailto:",
    "manage-alerts",
    "settings",
    "impostazioni",
    "login",
    "app.adjust",
    "play.google.com",
    "apps.apple.com",
)

DEAL_URL_HINTS = (
    "subito.it/",
    "ebay.",
    "idealo.",
    "trovaprezzi.",
    "geizhals.",
    "amazon.",
    "amzn.",
    "keepa.com",
    "wallapop.com",
    "facebook.com/marketplace",
    "ldlc.com",
    "bpm-power.com",
)


def _decode_mime(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    decoded: list[str] = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(enc or "utf-8", errors="ignore"))
        else:
            decoded.append(str(chunk))
    return "".join(decoded).strip()


def _strip_html(raw: str) -> str:
    return RE_WS.sub(" ", html.unescape(RE_HTML_TAGS.sub(" ", raw))).strip()


def _extract_email_parts(msg: Message) -> tuple[str, str]:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="ignore")
            if ctype == "text/plain":
                plain_parts.append(text)
            elif ctype == "text/html":
                html_parts.append(text)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="ignore")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(text)
            else:
                plain_parts.append(text)

    return "\n".join(plain_parts), "\n".join(html_parts)


def _is_useful_link(url: str) -> bool:
    low = url.lower()
    if any(bad in low for bad in IGNORED_LINK_HINTS):
        return False
    return True


def _find_drafts_folder(imap_list_lines: list[bytes]) -> str | None:
    """Trova il nome esatto della cartella Bozze (es. '[Gmail]/Bozze' o '[Gmail]/Drafts') via flag IMAP \\Drafts."""
    for raw in imap_list_lines:
        line = raw.decode("utf-8", errors="ignore")
        if "\\Drafts" in line or "\\drafts" in line.lower():
            m = re.search(r'"([^"]+)"\s*$', line.strip())
            if m:
                return m.group(1)
            parts = line.strip().split(" ")
            if parts:
                return parts[-1].strip('"')
    return None


def _source_label_for_sender(
    sender_email: str,
    known_domains: dict[str, str],
    subject: str = "",
    from_drafts: bool = False,
) -> tuple[str, str]:
    if from_drafts or "muse marketplace" in subject.lower():
        return "email_muse", "Meta Muse (Marketplace)"
    domain = sender_email.split("@")[-1].lower() if "@" in sender_email else ""
    for k, label in known_domains.items():
        if domain == k or domain.endswith("." + k):
            sid = "email_" + re.sub(r"[^a-z0-9]+", "_", k.split(".")[0])
            return sid, label
    if "muse.ai" in domain:
        return "email_muse", "Meta Muse (Marketplace)"
    return "email_hub", "Email Alert"


def parse_alert_email(
    subject: str,
    sender_email: str,
    plain_body: str,
    html_body: str,
    date_header: str,
    known_domains: dict[str, str],
    from_drafts: bool = False,
) -> list[RawListing]:
    """Estrae uno o piu annunci sanitizzati da una email di alert (Subito, eBay, Idealo, Keepa, Geizhals, Muse)."""
    source_id, source_name = _source_label_for_sender(
        sender_email, known_domains, subject=subject, from_drafts=from_drafts
    )
    text_body = plain_body.strip() or _strip_html(html_body)

    # 1. Prova estrazione multi-annuncio da link HTML significativi (es. digest Subito/eBay/Idealo)
    extracted: list[RawListing] = []
    seen_urls: set[str] = set()

    if html_body:
        anchors = list(RE_ANCHOR.finditer(html_body))
        for idx, match in enumerate(anchors):
            url = html.unescape(match.group(1)).strip()
            anchor_text = _strip_html(match.group(2))
            if not _is_useful_link(url) or url in seen_urls:
                continue
            low_url = url.lower()
            is_item_link = (
                "/itm/" in low_url
                or low_url.endswith(".htm")
                or "/marketplace/item/" in low_url
                or any(h in low_url for h in ("idealo.", "geizhals.", "trovaprezzi.", "keepa.com", "amazon."))
            )
            if not is_item_link or len(anchor_text) < 12:
                continue

            # Isola il contesto entro i confini tra il link precedente e il link successivo per evitare contaminazioni
            prev_end = anchors[idx - 1].end() if idx > 0 else 0
            next_start = anchors[idx + 1].start() if idx + 1 < len(anchors) else len(html_body)
            start = max(prev_end, match.start() - 220)
            end = min(next_start, match.end() + 220)
            # Taglia al primo contenitore chiuso (</div>, </tr>, </li>) subito dopo il link se contiene gia il testo
            after_chunk = html_body[match.end() : end]
            block_close = re.search(r"</(?:div|tr|li|p)>", after_chunk, re.IGNORECASE)
            if block_close:
                end = match.end() + block_close.start()
            context = _strip_html(html_body[start:end])

            # Se il testo cliccabile del link e l'URL grezzo (tipico di Muse Mail), ricava il titolo dal contesto!
            clean_title = anchor_text
            if clean_title.lower().startswith(("http://", "https://")) or len(clean_title) < 12:
                ctx_no_url = RE_URL.sub("", context).strip(" -•*|\t:")
                clean_title = ctx_no_url or subject or anchor_text

            seen_urls.add(url)
            extracted.append(
                RawListing(
                    id=make_stable_id(source_id, url),
                    title=clean_title[:200],
                    url=url,
                    source=source_name,
                    source_id=source_id,
                    body=f"{subject}\n{context}"[:2500],
                    published_at=date_header,
                )
            )

    if extracted:
        return extracted[:15]

    # 2. Gestione digest testuali (es. riepiloghi di Meta Muse o email solo testo con righe/URL)
    lines = [ln.strip() for ln in text_body.splitlines() if ln.strip()]
    url_lines = [ln for ln in lines if RE_URL.search(ln)]
    if len(url_lines) >= 2:
        for ln in url_lines[:15]:
            urls = [u for u in RE_URL.findall(ln) if _is_useful_link(u)]
            if not urls:
                continue
            url = urls[0]
            if url in seen_urls:
                continue
            seen_urls.add(url)
            title = RE_URL.sub("", ln).strip(" -•*|\t") or subject
            extracted.append(
                RawListing(
                    id=make_stable_id(source_id, url),
                    title=title[:200],
                    url=url,
                    source=source_name,
                    source_id=source_id,
                    body=f"{subject}\n{ln}"[:2000],
                    published_at=date_header,
                )
            )
        if extracted:
            return extracted

    # 3. Fallback singolo annuncio per email (tipico di Keepa, Idealo single drop, Geizhals alert)
    all_urls = [u for u in RE_URL.findall(f"{plain_body}\n{html_body}") if _is_useful_link(u)]
    best_url = ""
    for u in all_urls:
        if any(h in u.lower() for h in DEAL_URL_HINTS):
            best_url = u
            break
    if not best_url and all_urls:
        best_url = all_urls[0]

    if not subject and not text_body:
        return []

    first_body_line = next((ln.strip(" -•*|\t") for ln in text_body.splitlines() if ln.strip()), "")
    first_body_clean = RE_URL.sub("", first_body_line).strip(" -•*|\t:")
    if (from_drafts or "muse marketplace" in subject.lower()) and len(first_body_clean) >= 10:
        fallback_title = first_body_clean
    else:
        fallback_title = subject or first_body_clean or text_body[:120]

    return [
        RawListing(
            id=make_stable_id(source_id, best_url or f"{subject}:{date_header}"),
            title=fallback_title[:200],
            url=best_url or "https://mail.google.com/",
            source=source_name,
            source_id=source_id,
            body=text_body[:2500],
            published_at=date_header,
        )
    ]


def fetch_email_hub(sources_cfg: dict[str, Any]) -> tuple[list[RawListing], SourceHealth]:
    cfg = sources_cfg.get("email_hub", {})
    now_iso = datetime.now(timezone.utc).isoformat()
    if not cfg.get("enabled", True):
        return [], SourceHealth("email_hub", "Hub Email IMAP", "skipped", message="Disabilitato", checked_at=now_iso)

    user = os.environ.get("IMAP_USER", "").strip()
    password = os.environ.get("IMAP_PASSWORD", "").strip()
    if not user or not password:
        return [], SourceHealth(
            "email_hub",
            "Hub Email IMAP (Subito/Idealo/Keepa/eBay)",
            "skipped",
            message="Non configurato (imposta IMAP_USER e IMAP_PASSWORD nei GitHub Secrets)",
            checked_at=now_iso,
        )

    host = os.environ.get("IMAP_HOST", "").strip() or cfg.get("default_imap_host", "imap.gmail.com")
    port = int(os.environ.get("IMAP_PORT", "") or cfg.get("default_imap_port", 993))
    folder = os.environ.get("IMAP_FOLDER", "").strip() or cfg.get("default_folder", "PC-Radar")
    lookback_days = int(cfg.get("lookback_days", 14))
    max_msgs = int(cfg.get("max_messages_per_run", 60))
    known_domains = cfg.get("known_sender_domains", {})

    listings: list[RawListing] = []
    used_inbox_fallback = False

    try:
        with imaplib.IMAP4_SSL(host, port) as imap:
            imap.login(user, password)
            status, _ = imap.select(f'"{folder}"', readonly=True)
            if status != "OK":
                used_inbox_fallback = True
                status, _ = imap.select("INBOX", readonly=True)
                if status != "OK":
                    raise RuntimeError(f"Impossibile aprire cartella {folder} o INBOX")

            since_str = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
            typ, data = imap.search(None, "SINCE", since_str)
            emails_read = 0
            if typ == "OK" and data and data[0]:
                msg_ids = data[0].split()[-max_msgs:]
                for mid in reversed(msg_ids):
                    typ, msg_data = imap.fetch(mid, "(RFC822)")
                    if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                        continue
                    msg = email.message_from_bytes(msg_data[0][1])
                    _, sender_addr = parseaddr(msg.get("From", ""))
                    sender_addr = sender_addr.lower()

                    # Se siamo in fallback su INBOX, filtriamo strettamente ai domini alert noti per privacy
                    if used_inbox_fallback:
                        domain = sender_addr.split("@")[-1] if "@" in sender_addr else ""
                        if not any(domain == d or domain.endswith("." + d) for d in list(known_domains) + ["muse.ai"]):
                            continue

                    subject = _decode_mime(msg.get("Subject"))
                    date_hdr = _decode_mime(msg.get("Date")) or now_iso
                    plain_body, html_body = _extract_email_parts(msg)
                    parsed = parse_alert_email(subject, sender_addr, plain_body, html_body, date_hdr, known_domains)
                    listings.extend(parsed)
                    emails_read += 1

            # 2. Legge anche eventuali Bozze (Drafts) create da Meta Muse senza click di approvazione!
            drafts_read = 0
            try:
                ltyp, ldata = imap.list()
                drafts_folder = _find_drafts_folder(ldata) if (ltyp == "OK" and ldata) else None
                candidate_drafts = [f for f in (drafts_folder, "[Gmail]/Bozze", "[Gmail]/Drafts", "Drafts") if f]
                for dfolder in dict.fromkeys(candidate_drafts):
                    dstatus, _ = imap.select(f'"{dfolder}"', readonly=True)
                    if dstatus != "OK":
                        continue
                    dtyp, ddata = imap.search(None, "SINCE", since_str)
                    if dtyp == "OK" and ddata and ddata[0]:
                        for dmid in reversed(ddata[0].split()[-25:]):
                            ftyp, fdata = imap.fetch(dmid, "(RFC822)")
                            if ftyp != "OK" or not fdata or not isinstance(fdata[0], tuple):
                                continue
                            dmsg = email.message_from_bytes(fdata[0][1])
                            dsubj = _decode_mime(dmsg.get("Subject"))
                            if "muse marketplace" not in dsubj.lower() and "pc-radar" not in dsubj.lower():
                                continue
                            ddate = _decode_mime(dmsg.get("Date")) or now_iso
                            dplain, dhtml = _extract_email_parts(dmsg)
                            dparsed = parse_alert_email(
                                dsubj, "draft@muse.ai", dplain, dhtml, ddate, known_domains, from_drafts=True
                            )
                            listings.extend(dparsed)
                            drafts_read += 1
                    break
            except Exception:
                pass

        folder_note = "INBOX (filtrata)" if used_inbox_fallback else folder
        draft_note = f" + {drafts_read} bozze Muse" if drafts_read else ""
        return listings, SourceHealth(
            source_id="email_hub",
            name="Hub Email IMAP (Subito/Idealo/Keepa/eBay/Muse)",
            status="ok",
            fetched=len(listings),
            message=f"{emails_read} email da {folder_note}{draft_note} → {len(listings)} voci",
            checked_at=now_iso,
        )
    except Exception as exc:
        return [], SourceHealth(
            source_id="email_hub",
            name="Hub Email IMAP",
            status="error",
            message=f"{type(exc).__name__}: {exc}",
            checked_at=now_iso,
        )
