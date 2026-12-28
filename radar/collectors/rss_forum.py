from __future__ import annotations

import html
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from radar.models import RawListing, SourceHealth
from radar.scoring import extract_price, make_stable_id

PEPPER_MERCHANT_TAG = "{http://www.pepper.com/rss}merchant"

RE_HTML_TAGS = re.compile(r"<[^>]+>")
RE_WHITESPACE = re.compile(r"\s+")


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(RE_HTML_TAGS.sub(" ", raw))
    return RE_WHITESPACE.sub(" ", text).strip()


def _text_of(elem: ET.Element | None, *tag_names: str) -> str:
    if elem is None:
        return ""
    for tag in tag_names:
        found = elem.find(tag)
        if found is not None and found.text:
            return found.text.strip()
    return ""


def parse_rss_xml(xml_bytes: bytes, source_id: str, source_name: str) -> list[RawListing]:
    root = ET.fromstring(xml_bytes)
    listings: list[RawListing] = []

    # Supporta sia RSS 2.0 (<item>) che Atom (<entry>)
    items = root.findall(".//item")
    if not items:
        items = root.findall(".//{http://www.w3.org/2005/Atom}entry")

    for item in items:
        title = _strip_html(
            _text_of(item, "title", "{http://www.w3.org/2005/Atom}title")
        )
        link = _text_of(item, "link", "{http://www.w3.org/2005/Atom}link")
        if not link:
            link_elem = item.find("{http://www.w3.org/2005/Atom}link")
            if link_elem is not None:
                link = (link_elem.attrib.get("href") or "").strip()

        desc = _strip_html(
            _text_of(
                item,
                "{http://purl.org/rss/1.0/modules/content/}encoded",
                "description",
                "{http://www.w3.org/2005/Atom}content",
                "{http://www.w3.org/2005/Atom}summary",
            )
        )
        pub_date = _text_of(
            item,
            "pubDate",
            "{http://www.w3.org/2005/Atom}updated",
            "{http://www.w3.org/2005/Atom}published",
        )
        guid = _text_of(item, "guid", "{http://www.w3.org/2005/Atom}id") or link or title

        if not title or not link:
            continue

        # Salta thread molto vecchi (es. topic > 45 giorni riesumati sui forum)
        if pub_date:
            try:
                parsed_dt = parsedate_to_datetime(pub_date)
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                if parsed_dt < datetime.now(timezone.utc) - timedelta(days=45):
                    continue
            except Exception:
                pass

        # Supporto nativo Pepper RSS (MyDealz / Dealabs): prezzo e negozio esatti dal tag <pepper:merchant>
        price_hint: float | None = None
        location_hint = ""
        merch = item.find(PEPPER_MERCHANT_TAG)
        if merch is not None:
            raw_p = (merch.attrib.get("price") or "").strip()
            if raw_p:
                price_hint = extract_price(raw_p) or extract_price(f"{raw_p} €")
            m_name = (merch.attrib.get("name") or "").strip()
            if m_name:
                location_hint = f"UE · {m_name}"

        listings.append(
            RawListing(
                id=make_stable_id(source_id, guid),
                title=title,
                url=link,
                source=source_name,
                source_id=source_id,
                body=desc[:3000],
                published_at=pub_date,
                price_hint=price_hint,
                location_hint=location_hint,
            )
        )
    return listings


def fetch_rss_sources(
    sources_cfg: dict[str, Any],
) -> tuple[list[RawListing], list[SourceHealth]]:
    all_listings: list[RawListing] = []
    health_list: list[SourceHealth] = []
    ua = sources_cfg.get("user_agent", "PCDealRadar/1.0")
    timeout = int(sources_cfg.get("http_timeout_seconds", 15))
    now_iso = datetime.now(timezone.utc).isoformat()

    for src in sources_cfg.get("rss_sources", []):
        sid = src["id"]
        name = src["name"]
        if not src.get("enabled", True):
            health_list.append(
                SourceHealth(sid, name, "skipped", message="Disabilitato in config", checked_at=now_iso)
            )
            continue

        try:
            req = urllib.request.Request(src["url"], headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            items = parse_rss_xml(data, sid, name)
            all_listings.extend(items)
            health_list.append(
                SourceHealth(
                    source_id=sid,
                    name=name,
                    status="ok",
                    fetched=len(items),
                    message=f"{len(items)} thread letti",
                    checked_at=now_iso,
                )
            )
        except Exception as exc:
            health_list.append(
                SourceHealth(
                    source_id=sid,
                    name=name,
                    status="error",
                    message=f"{type(exc).__name__}: {exc}",
                    checked_at=now_iso,
                )
            )

    return all_listings, health_list
