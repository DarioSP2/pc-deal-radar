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
from radar.scoring import canonicalize_url, extract_all_currency_prices, extract_price, make_stable_id

RE_ANCHOR = re.compile(r'<a[^>]+href=["\'](https?://[^"\']+)["\'][^>]*>(.*?)</a>', re.S | re.I)
RE_URL = re.compile(r"https?://[^\s<>\"'\)\]]+")
RE_HTML_TAGS = re.compile(r"<[^>]+>")
RE_WS = re.compile(r"\s+")
RE_SUBITO_ITEM = re.compile(
    r"\.htm(?:$|\?|#)|(?:link|click|email)\.subito\.it|subito\.it/(?:vi/|[^\s]+/\d+)",
    re.IGNORECASE,
)
RE_EBAY_ITEM = re.compile(r"ebay\.[a-z]+/(?:itm|clk)/|rover\.ebay\.com|ebay\.us/", re.IGNORECASE)
RE_EBAY_BUY_NOW = re.compile(
    r"(?:(?:compralo\s+subito|buy\s+it\s+now|sofort[- ]?kaufen)[^€\d]{0,60}(?:€|\beur\b|\beuro\b)[ \t]*[0-9]{1,2}[.,' ]?[0-9]{2,3}(?:[.,][0-9]{1,2})?"
    r"|(?:compralo\s+subito|buy\s+it\s+now|sofort[- ]?kaufen)[^€\d]{0,60}[0-9]{1,2}[.,' ]?[0-9]{2,3}(?:[.,][0-9]{1,2})?[ \t]*(?:€|\beur\b|\beuro\b)"
    r"|(?:€|\beur\b|\beuro\b)[ \t]*[0-9]{1,2}[.,' ]?[0-9]{2,3}(?:[.,][0-9]{1,2})?[^a-zA-Z]{0,24}(?:compralo\s+subito|buy\s+it\s+now|sofort[- ]?kaufen)"
    r"|[0-9]{1,2}[.,' ]?[0-9]{2,3}(?:[.,][0-9]{1,2})?[ \t]*(?:€|\beur\b|\beuro\b)[^a-zA-Z]{0,24}(?:compralo\s+subito|buy\s+it\s+now|sofort[- ]?kaufen))",
    re.IGNORECASE,
)
RE_EBAY_AUCTION = re.compile(
    r"\b(?:\d+\s*offert[ae]|\d+\s*bids?|asta\s+online|offerta\s+corrente|gebot[e]?)\b",
    re.IGNORECASE,
)
RE_PRODUCT_LINK = re.compile(
    r"(?:facebook\.com/marketplace/item/\d+"
    r"|wallapop\.com/item/[^\s\"'<>]+"
    r"|hwupgrade\.it/forum/showthread\.php\?(?:[^\"'<>]*&)?t=\d+"
    r"|forum\.tomshw\.it/threads/[^\s\"'<>]+"
    r"|idealo\.[a-z]+/(?:confronta-prezzi|preisvergleich|offer|go)/"
    r"|geizhals\.[a-z]+/.+-a\d+\.html"
    r"|trovaprezzi\.it/(?:fprezzo_|prezzo_|goto/)"
    r"|amazon\.[a-z.]+/(?:dp|gp/product|gp/offer-listing)/[a-z0-9]{10}"
    r"|amzn\.(?:to|eu)/"
    r"|keepa\.com/r/\?"
    r"|keepa\.com/product/\d+-[a-z0-9]{10}(?:$|\?|#))",
    re.IGNORECASE,
)
RE_KEEPA_ASIN = re.compile(r"(?:[?&]asin=|/dp/|/product/\d+-)([A-Z0-9]{10})\b", re.IGNORECASE)
RE_KEEPA_DOMAIN = re.compile(r"(?:[?&]domain=|/product/)(\d+)\b", re.IGNORECASE)
RE_KEEPA_SUBJ_PREFIX = re.compile(
    r"^[^\w€$£]*(?:avviso\s+prezzo|price\s+alert)[^:]{0,45}:\s*",
    re.IGNORECASE,
)
RE_SUBITO_EMPTY_PING = re.compile(
    r"\bnuov[oi]\s+annunci[o]?\s+per\s+te\b|nuovo\s+messaggio|ti\s+ha\s+risposto|messaggio\s+per\s+te",
    re.IGNORECASE,
)
RE_HW_TOKEN = re.compile(
    r"\b(?:rtx|rx|geforce|ryzen|intel|core|ddr[45]|nvme|ssd|hdd|aio|psu|b650|b850|x670|x870|mhz|cl\d{2}|[124]\s*tb|(?:16|32|64)\s*gb|\d{3,4}\s*w)\b",
    re.IGNORECASE,
)
RE_KEEPA_USED_PRICE = re.compile(
    r"(?:usato|used|attuale|current|warehouse|seconda\s+mano|sceso\s+(?:a|sotto)|buy\s+box)[^€\d\n]{0,30}"
    r"(?:(?:€|\beur\b|\beuro\b)[ \t]*[0-9]{1,2}[.,' ]?[0-9]{2,3}(?:[.,][0-9]{1,2})?|[0-9]{1,2}[.,' ]?[0-9]{2,3}(?:[.,][0-9]{1,2})?[ \t]*(?:€|\beur\b|\beuro\b))",
    re.IGNORECASE,
)
RE_BUNDLE_PREFIX = re.compile(r"\b(?:blocco|bundle|kit\s+upgrade|combo)\b", re.IGNORECASE)


RE_GENERIC_PC_PREFIX = re.compile(
    r"^(?:pc(?:\s+da)?\s+gaming(?:\s+high[- ]?end)?|pc\s+(?:fisso|completo|assemblato|desktop)|computer(?:\s+gaming)?|build(?:\s+gaming)?)(?:\s+(?:rtx\s*)?(?:5080|5070\s*ti|4080\s*super))?\s*[–—:\-]*\s*",
    re.IGNORECASE,
)


def _format_muse_pipe_line(raw_line: str) -> tuple[str, str]:
    """Uniforma le righe pipe di Meta Muse nel formato pulito 'PC Città (XX) — Specs' + location_hint."""
    no_url = RE_URL.sub("", raw_line).strip()
    no_url = re.sub(r"^[\s\-•*\d.)\]]+", "", no_url).strip()
    no_url = re.sub(r"^[^\w€$£(\[]+", "", no_url).strip()
    if "|" not in no_url:
        return no_url.strip(" -•*|\t:"), ""

    parts = [p.strip(" -•*\t:") for p in no_url.split("|") if p.strip(" -•*\t:")]
    if len(parts) < 2:
        return no_url.strip(" -•*|\t:"), ""

    city = ""
    desc_parts: list[str] = []
    for idx, p in enumerate(parts):
        # Salta il campo prezzo (es. "2650 €", "2.600 €")
        if len(p) <= 25 and extract_price(p) is not None and not RE_HW_TOKEN.search(p):
            continue
        # Riconosce il campo citta (es. "Bologna", "Prato (PO)", "Milano (MI)") verso fine riga
        is_city_candidate = (
            idx >= len(parts) - 2
            and len(p) <= 40
            and not RE_HW_TOKEN.search(p)
            and not re.search(r"\d{3,}", p)
            and re.search(r"[A-Za-zÀ-ÿ]{3,}", p)
        )
        if is_city_candidate and not city:
            city = p
            continue
        desc_parts.append(p)

    if not desc_parts:
        return no_url.strip(" -•*|\t:"), city

    # Rimuove prefissi generici "PC GAMING HIGH-END – " dal primo campo se seguiti da specifiche vere
    first_stripped = RE_GENERIC_PC_PREFIX.sub("", desc_parts[0]).strip(" –—-:")
    if len(desc_parts) >= 2 and len(first_stripped) < 4:
        desc_parts = desc_parts[1:]
    elif first_stripped:
        desc_parts[0] = first_stripped

    # Espande separatori " / " dentro i campi specs in " + " uniforme come in manual_leads.json
    spec_tokens: list[str] = []
    for dp in desc_parts:
        for tok in re.split(r"\s+/\s+", dp):
            t = tok.strip(" -•*\t:")
            if t and t.lower() not in {s.lower() for s in spec_tokens}:
                spec_tokens.append(t)
    specs_str = " + ".join(spec_tokens)

    is_pc_line = bool(
        re.search(r"\b(?:pc|computer|build|7800x3d|9800x3d|9850x3d|9950x3d|7700|9700x|aio)\b", no_url, re.IGNORECASE)
    ) and not bool(RE_BUNDLE_PREFIX.search(no_url))
    if city:
        if is_pc_line:
            return f"PC {city} — {specs_str}", city
        return f"{specs_str} ({city})", city
    return specs_str, ""

KEEPA_AMAZON_DOMAINS: dict[str, tuple[str, str]] = {
    "1": ("www.amazon.com", "Amazon.com"),
    "2": ("www.amazon.co.uk", "Amazon.co.uk"),
    "3": ("www.amazon.de", "Amazon.de"),
    "4": ("www.amazon.fr", "Amazon.fr"),
    "6": ("www.amazon.ca", "Amazon.ca"),
    "8": ("www.amazon.it", "Amazon.it"),
    "9": ("www.amazon.es", "Amazon.es"),
}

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
    "optout",
    "deletetracking",
    "keepa.com/user/",
    "keepa.com/manage",
    "keepa.com/channels",
    "token=",
    "pricealerts",
    "/myaccount",
    "assistenza.subito.it",
    "/hc/it/articles/",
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
    "hwupgrade.it/forum/showthread.php",
    "forum.tomshw.it/threads/",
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
    if not low.startswith(("http://", "https://")):
        return False
    return not any(bad in low for bad in IGNORED_LINK_HINTS)


def _is_item_link(url: str) -> bool:
    low = url.lower()
    if RE_SUBITO_ITEM.search(low) or RE_EBAY_ITEM.search(low):
        return True
    return bool(RE_PRODUCT_LINK.search(low))


def _parse_keepa_email(
    subject: str,
    plain_body: str,
    html_body: str,
    text_body: str,
    date_header: str,
    source_id: str,
    source_name: str,
) -> list[RawListing]:
    """Keepa invia 1 email per singolo prodotto: estrae 1 solo annuncio pulito con URL diretto Amazon (zero token)."""
    raw_all = f"{subject}\n{plain_body}\n{html_body}"
    asin_m = RE_KEEPA_ASIN.search(raw_all)
    dom_m = RE_KEEPA_DOMAIN.search(raw_all)

    is_used = bool(
        re.search(r"path=used|\busato\b|seconda\s+mano|warehouse", f"{subject}\n{text_body}\n{html_body}", re.IGNORECASE)
    )
    dom_id = dom_m.group(1) if dom_m else "8"
    if not dom_m:
        low_body = text_body.lower()
        for k, (host, _) in KEEPA_AMAZON_DOMAINS.items():
            if host.replace("www.", "") in low_body:
                dom_id = k
                break
    amz_host, amz_label = KEEPA_AMAZON_DOMAINS.get(dom_id, ("www.amazon.it", "Amazon.it"))

    if asin_m:
        asin = asin_m.group(1).upper()
        best_url = f"https://{amz_host}/dp/{asin}" + ("?aod=1" if is_used else "")
    else:
        safe_urls = [
            canonicalize_url(html.unescape(u))
            for u in RE_URL.findall(f"{plain_body}\n{html_body}")
            if _is_useful_link(html.unescape(u))
        ]
        best_url = next((u for u in safe_urls if "amazon." in u.lower() or "amzn." in u.lower()), "")
        if not best_url:
            best_url = next((u for u in safe_urls if "keepa.com/r/" in u.lower() or "keepa.com/product/" in u.lower()), "")
        if not best_url:
            best_url = "https://www.amazon.it/"

    clean_title = RE_KEEPA_SUBJ_PREFIX.sub("", subject).strip() or text_body[:120].strip()
    if is_used and "usato" not in clean_title.lower():
        clean_title = f"{clean_title} (Amazon Usato)"

    price_hint = extract_price(subject)
    if price_hint is None:
        # In corpi Keepa multi-prezzo (es. Listino 1.599 / Nuovo 1.499 / Usato 1.199) cerca prima il prezzo Usato/attuale o il minimo!
        used_m = RE_KEEPA_USED_PRICE.search(text_body)
        if used_m:
            price_hint = extract_price(used_m.group(0))
        if price_hint is None:
            all_cur = extract_all_currency_prices(text_body)
            price_hint = min(all_cur) if all_cur else extract_price(text_body)

    if not clean_title:
        return []

    from email.utils import parsedate_to_datetime
    day_key = ""
    if date_header:
        try:
            day_key = parsedate_to_datetime(date_header).strftime("%Y-%m-%d")
        except Exception:
            day_key = date_header[:10]
    # Include la data nell'ID Keepa: eliminare un drop esaurito oggi NON silenzia per sempre quell'ASIN su cali futuri!
    keepa_key = f"{best_url}#{day_key}" if day_key else best_url

    return [
        RawListing(
            id=make_stable_id(source_id, keepa_key),
            title=clean_title[:200],
            url=best_url,
            source=source_name,
            source_id=source_id,
            body=f"{subject}\n{text_body}"[:2500],
            published_at=date_header,
            price_hint=price_hint,
            location_hint=f"{amz_label} (Usato)" if is_used else amz_label,
        )
    ]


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


def _resolve_draft_item_source(
    url: str, default_sid: str, default_name: str, from_drafts: bool
) -> tuple[str, str]:
    """Dentro una bozza Muse mista (Subito + HWUpgrade + Tom's + Wallapop), assegna la fonte in base al dominio URL."""
    if not from_drafts:
        return default_sid, default_name
    low = url.lower()
    if "subito.it" in low:
        return "email_subito", "Subito.it (via Muse)"
    if "hwupgrade.it" in low:
        return "email_hwupgrade", "HWUpgrade (via Muse)"
    if "tomshw.it" in low:
        return "email_tomshw", "Tom's Hardware (via Muse)"
    if "wallapop.com" in low:
        return "email_wallapop", "Wallapop (via Muse)"
    if "facebook.com" in low:
        return "email_muse", "Meta Muse (Marketplace)"
    return default_sid, default_name


def _source_label_for_sender(
    sender_email: str,
    known_domains: dict[str, str],
    subject: str = "",
    from_drafts: bool = False,
) -> tuple[str, str]:
    low_subj = subject.lower()
    if from_drafts and "subito" in low_subj:
        return "email_subito", "Subito.it (via Muse)"
    if from_drafts or "muse marketplace" in low_subj:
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

    # 0. Keepa e sempre 1 email = 1 prodotto: parser dedicato che genera URL diretto Amazon senza token/link di servizio
    if source_id == "email_keepa":
        return _parse_keepa_email(subject, plain_body, html_body, text_body, date_header, source_id, source_name)

    # 0b. Ignora notifiche di chat Subito ("nuovo messaggio" / "ti ha risposto") che contengono link /vi/ e assistenza
    if source_id == "email_subito" and not from_drafts and re.search(r"messaggio|ti\s+ha\s+risposto", subject, re.IGNORECASE):
        return []

    extracted: list[RawListing] = []
    seen_urls: set[str] = set()
    skipped_ebay_auctions = False

    # 1. Estrazione multi-annuncio da link HTML significativi (Subito/eBay/Idealo/Keepa/Muse)
    if html_body:
        all_anchors = list(RE_ANCHOR.finditer(html_body))
        cta_labels = {
            "vedi",
            "vedi oggetto",
            "vedi annuncio",
            "vai all'annuncio",
            "vai all'offerta",
            "scopri di più",
            "scopri di piu",
            "acquista",
            "apri",
            "rispondi",
        }

        def _anchor_quality(m: re.Match[str]) -> tuple[int, int]:
            txt = _strip_html(m.group(2))
            low = txt.lower()
            if not txt:
                return (0, 0)
            if low in cta_labels or low.startswith(("http://", "https://")):
                return (1, len(txt))
            return (2 if len(txt) >= 10 else 1, len(txt))

        # Deduplica gli anchor per URL canonico PRIMA del ciclo: se una card ha prima <a href=X><img/></a>
        # e poi <a href=X>Titolo</a>, seleziona l'anchor con il titolo vero evitando tagli prematuri!
        best_by_url: dict[str, re.Match[str]] = {}
        for m in all_anchors:
            raw_u = html.unescape(m.group(1)).strip()
            if not _is_useful_link(raw_u) or not _is_item_link(raw_u):
                continue
            cu = canonicalize_url(raw_u)
            if cu not in best_by_url or _anchor_quality(m) > _anchor_quality(best_by_url[cu]):
                best_by_url[cu] = m

        item_anchors = sorted(best_by_url.values(), key=lambda m: m.start())
        for idx, match in enumerate(item_anchors):
            url = canonicalize_url(html.unescape(match.group(1)).strip())
            anchor_text = _strip_html(match.group(2))
            if url in seen_urls:
                continue

            # Confina il contesto tra la card precedente e quella successiva (evitando tagli prematuri su tabelle)
            prev_end = item_anchors[idx - 1].end() if idx > 0 else 0
            next_start = item_anchors[idx + 1].start() if idx + 1 < len(item_anchors) else len(html_body)
            start = max(prev_end, match.start() - 220)
            max_end = min(next_start, match.end() + 420)

            # Prova prima a fermarsi al blocco contenitore; se li manca il prezzo, estendi fino a </tr> o next_start
            after_chunk = html_body[match.end() : max_end]
            end = max_end
            tight_close = re.search(r"</(?:div|li|p)>", after_chunk, re.IGNORECASE)
            if tight_close:
                cand_end = match.end() + tight_close.start()
                cand_ctx = _strip_html(html_body[start:cand_end])
                if extract_price(cand_ctx) is not None:
                    end = cand_end
                else:
                    row_close = re.search(r"</tr>", after_chunk, re.IGNORECASE)
                    if row_close:
                        end = match.end() + row_close.start()

            context = _strip_html(html_body[start:end])

            low_anchor = anchor_text.lower()
            is_cta = low_anchor in cta_labels
            clean_title = anchor_text
            loc_hint = ""
            if not clean_title or is_cta or clean_title.lower().startswith(("http://", "https://")) or len(clean_title) < 10:
                ctx_no_url = RE_URL.sub("", context).strip(" -•*|\t:")
                clean_title = ctx_no_url or subject or anchor_text
            if from_drafts or source_id == "email_muse":
                fmt_title, loc_hint = _format_muse_pipe_line(context if "|" in context else clean_title)
                if len(fmt_title) >= 8:
                    clean_title = fmt_title

            if len(clean_title) < 8:
                continue

            # Su eBay: esclude le aste pure ("0 offerte" / "3 bids") e preferisce il prezzo Compralo Subito valido
            ebay_price_hint: float | None = None
            if source_id == "email_ebay":
                bn_m = RE_EBAY_BUY_NOW.search(context)
                bn_price = extract_price(bn_m.group(0)) if bn_m else None
                if bn_price is not None:
                    ebay_price_hint = bn_price
                elif RE_EBAY_AUCTION.search(context):
                    skipped_ebay_auctions = True
                    continue

            seen_urls.add(url)
            item_sid, item_sname = _resolve_draft_item_source(url, source_id, source_name, from_drafts)
            extracted.append(
                RawListing(
                    id=make_stable_id(item_sid, url),
                    title=clean_title[:200],
                    url=url,
                    source=item_sname,
                    source_id=item_sid,
                    body=f"{subject}\n{context}"[:2500],
                    published_at=date_header,
                    price_hint=ebay_price_hint,
                    location_hint=loc_hint,
                )
            )

    if extracted:
        return extracted[:20]
    if skipped_ebay_auctions:
        return []

    # 2. Digest testuali multi-riga o bozze Muse (anche a 1 sola riga con eventuale preambolo)
    lines = [ln.strip() for ln in text_body.splitlines() if ln.strip()]
    url_lines = [ln for ln in lines if RE_URL.search(ln)]
    if len(url_lines) >= 2 or (from_drafts and len(url_lines) >= 1):
        for ln in url_lines[:20]:
            urls = [canonicalize_url(u) for u in RE_URL.findall(ln) if _is_useful_link(u)]
            if not urls:
                continue
            url = urls[0]
            if url in seen_urls:
                continue
            seen_urls.add(url)
            loc_hint = ""
            if from_drafts or source_id == "email_muse":
                title, loc_hint = _format_muse_pipe_line(ln)
                title = title or subject
            else:
                title = RE_URL.sub("", ln).strip(" -•*|\t:") or subject
            item_sid, item_sname = _resolve_draft_item_source(url, source_id, source_name, from_drafts)
            extracted.append(
                RawListing(
                    id=make_stable_id(item_sid, url),
                    title=title[:200],
                    url=url,
                    source=item_sname,
                    source_id=item_sid,
                    body=f"{subject}\n{ln}"[:2000],
                    published_at=date_header,
                    location_hint=loc_hint,
                )
            )
        if extracted:
            return extracted

    # Ignora i promemoria vuoti di Subito ("ha N nuovi annunci per te") senza singoli annunci .htm:
    # ora li apre direttamente Meta Muse salvando gli annunci reali nella bozza "PC-Radar Subito".
    if source_id == "email_subito" and not from_drafts and RE_SUBITO_EMPTY_PING.search(subject):
        return []

    # 3. Fallback singolo annuncio per email (Keepa / Idealo single drop / Muse single-item draft)
    all_urls = [canonicalize_url(u) for u in RE_URL.findall(f"{plain_body}\n{html_body}") if _is_useful_link(u)]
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
    fallback_loc = ""
    if (from_drafts or "muse marketplace" in subject.lower()) and len(first_body_clean) >= 10:
        fallback_title, fallback_loc = _format_muse_pipe_line(first_body_line)
        fallback_title = fallback_title or first_body_clean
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
            location_hint=fallback_loc,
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
    drafts_error = ""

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
                # Ordine cronologico (piu vecchie -> piu recenti) cosi l'email/prezzo piu recente vince sempre in runner.py!
                for mid in msg_ids:
                    typ, msg_data = imap.fetch(mid, "(RFC822)")
                    if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                        continue
                    msg = email.message_from_bytes(msg_data[0][1])
                    _, sender_addr = parseaddr(msg.get("From", ""))
                    sender_addr = sender_addr.lower()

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

            # 2. Legge anche le Bozze (Drafts) create da Meta Muse senza click di approvazione
            drafts_read = 0
            try:
                ltyp, ldata = imap.list()
                drafts_folder = _find_drafts_folder(ldata) if (ltyp == "OK" and ldata) else None
                candidate_drafts = [f for f in (drafts_folder, "[Gmail]/Bozze", "[Gmail]/Drafts", "Drafts") if f]
                opened_drafts = False
                for dfolder in dict.fromkeys(candidate_drafts):
                    dstatus, _ = imap.select(f'"{dfolder}"', readonly=True)
                    if dstatus != "OK":
                        continue
                    opened_drafts = True
                    dtyp, ddata = imap.search(None, "SINCE", since_str)
                    if dtyp == "OK" and ddata and ddata[0]:
                        # Ordine cronologico anche sulle Bozze Muse: la bozza piu recente sovrascrive le precedenti
                        for dmid in ddata[0].split()[-25:]:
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
                if not opened_drafts:
                    drafts_error = "cartella Bozze non trovata"
            except Exception as dexc:
                drafts_error = f"errore Bozze ({type(dexc).__name__})"

        folder_note = "INBOX (filtrata)" if used_inbox_fallback else folder
        draft_note = f" + {drafts_read} bozze Muse" if drafts_read else ""
        if drafts_error:
            draft_note += f" [avviso: {drafts_error}]"
        return listings, SourceHealth(
            source_id="email_hub",
            name="Hub Email IMAP (Subito/Idealo/Keepa/eBay/Muse)",
            status="error" if drafts_error else "ok",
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
