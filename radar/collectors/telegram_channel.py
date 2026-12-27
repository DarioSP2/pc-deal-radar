from __future__ import annotations

import html
import re
import urllib.request
from datetime import datetime, timezone
from typing import Any

from radar.models import RawListing, SourceHealth
from radar.scoring import make_stable_id

RE_POST_BLOCK = re.compile(
    r'data-post="([^"]+)"(.*?)<div class="tgme_widget_message_footer',
    re.S | re.I,
)
RE_MSG_TEXT = re.compile(
    r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
    re.S | re.I,
)
RE_MSG_TIME = re.compile(r'<time[^>]+datetime="([^"]+)"', re.I)
RE_HREF = re.compile(r'href="(https?://[^"]+)"', re.I)
RE_BR = re.compile(r"<br\s*/?>", re.I)
RE_TAGS = re.compile(r"<[^>]+>")
RE_WS = re.compile(r"[ \t]+")


def _clean_tg_html(raw: str) -> str:
    with_nl = RE_BR.sub("\n", raw)
    stripped = html.unescape(RE_TAGS.sub("", with_nl))
    lines = [RE_WS.sub(" ", ln).strip() for ln in stripped.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def parse_telegram_channel_html(
    page_html: str,
    channel: str,
    source_id: str,
    source_name: str,
) -> list[RawListing]:
    listings: list[RawListing] = []
    # Cerchiamo anche il footer subito dopo per recuperare il timestamp <time>
    blocks = list(re.finditer(r'data-post="([^"]+)"', page_html, re.I))
    for idx, m in enumerate(blocks):
        post_ref = m.group(1).strip()  # es. JustTrackIt/24832
        start = m.end()
        end = blocks[idx + 1].start() if idx + 1 < len(blocks) else len(page_html)
        chunk = page_html[start:end]

        tm = RE_MSG_TEXT.search(chunk)
        if not tm:
            continue
        raw_msg_html = tm.group(1)
        clean_text = _clean_tg_html(raw_msg_html)
        if not clean_text:
            continue

        lines = clean_text.splitlines()
        title = lines[0][:200]

        # Preferisci link diretto prodotto (es. amzlink.to / amazon.) rispetto al link del post Telegram
        links = [html.unescape(u) for u in RE_HREF.findall(raw_msg_html)]
        product_url = ""
        for u in links:
            low = u.lower()
            if "t.me/" in low or "justtrack.it/jbi.php" in low:
                continue
            product_url = u
            break
        if not product_url:
            product_url = f"https://t.me/{post_ref}"

        tmatch = RE_MSG_TIME.search(chunk)
        pub_at = tmatch.group(1) if tmatch else datetime.now(timezone.utc).isoformat()

        listings.append(
            RawListing(
                id=make_stable_id(source_id, post_ref),
                title=title,
                url=product_url,
                source=source_name,
                source_id=source_id,
                body=clean_text[:2500],
                published_at=pub_at,
                location_hint="Amazon / UE",
            )
        )
    return listings


def fetch_telegram_channels(
    sources_cfg: dict[str, Any],
) -> tuple[list[RawListing], list[SourceHealth]]:
    all_listings: list[RawListing] = []
    health_list: list[SourceHealth] = []
    ua = sources_cfg.get("user_agent", "PCDealRadar/1.0")
    timeout = int(sources_cfg.get("http_timeout_seconds", 15))
    now_iso = datetime.now(timezone.utc).isoformat()

    for ch in sources_cfg.get("telegram_channels", []):
        sid = ch["id"]
        name = ch["name"]
        channel = ch["channel"].lstrip("@")
        if not ch.get("enabled", True):
            health_list.append(
                SourceHealth(sid, name, "skipped", message="Disabilitato in config", checked_at=now_iso)
            )
            continue

        url = f"https://t.me/s/{channel}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                page_html = resp.read().decode("utf-8", errors="ignore")
            items = parse_telegram_channel_html(page_html, channel, sid, name)
            all_listings.extend(items)
            health_list.append(
                SourceHealth(
                    source_id=sid,
                    name=name,
                    status="ok",
                    fetched=len(items),
                    message=f"{len(items)} post pubblici letti da @{channel}",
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
