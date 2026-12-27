from __future__ import annotations

import html
import re
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any

from radar.models import RawListing, SourceHealth
from radar.scoring import make_stable_id

RE_TBODY = re.compile(r'id="threadbits_forum_\d+"(.*?)</tbody>', re.S | re.I)
RE_TR = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
RE_THREAD_LINK = re.compile(r'id="thread_title_(\d+)"[^>]*>(.*?)</a>', re.S | re.I)
RE_FIRST_POST = re.compile(r'id="post_message_\d+"[^>]*>(.*?)</div>', re.S | re.I)
RE_TAGS = re.compile(r"<[^>]+>")
RE_WS = re.compile(r"\s+")

# Parole chiave nel titolo che giustificano una lettura educata del primo post (solo per thread mai visti)
RE_CANDIDATE_TITLE = re.compile(
    r"\b(?:5070|4080|7800x3d|9800x3d|7950x3d|am5|ddr5|b650|b850|x670|x870|2\s*tb|nvme|blocco|pc\s*(?:gaming|desktop|completo|fisso)|rtx)\b",
    re.IGNORECASE,
)
RE_QUICK_SKIP = re.compile(
    r"\b(?:notebook|portatile|laptop|macbook|ddr4|ddr3|am4|4060|3060|3070|3080|2080|1080|ipad|iphone|cerco|venduto)\b",
    re.IGNORECASE,
)


def _clean_html(raw: str) -> str:
    return RE_WS.sub(" ", html.unescape(RE_TAGS.sub(" ", raw))).strip()


def parse_hwupgrade_forum_html(page_html: str) -> list[tuple[str, str, str]]:
    """Estrae (thread_id, title, url) saltando i thread in rilievo/sticky."""
    m = RE_TBODY.search(page_html)
    chunk = m.group(1) if m else page_html
    results: list[tuple[str, str, str]] = []

    for row in RE_TR.findall(chunk):
        low = row.lower()
        if "sticky" in low or "in rilievo" in low or "annuncio:" in low:
            continue
        tm = RE_THREAD_LINK.search(row)
        if not tm:
            continue
        tid = tm.group(1).strip()
        title = _clean_html(tm.group(2))
        if not title:
            continue
        url = f"https://www.hwupgrade.it/forum/showthread.php?t={tid}"
        results.append((tid, title, url))

    return results


def _fetch_first_post(url: str, ua: str, timeout: int) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_html = resp.read().decode("latin-1", errors="ignore")
    m = RE_FIRST_POST.search(raw_html)
    if not m:
        return ""
    return _clean_html(m.group(1))[:3000]


def fetch_hwupgrade_sources(
    sources_cfg: dict[str, Any],
    seen_ids: dict[str, str],
) -> tuple[list[RawListing], list[SourceHealth]]:
    all_listings: list[RawListing] = []
    health_list: list[SourceHealth] = []
    ua = sources_cfg.get("user_agent", "PCDealRadar/1.0")
    timeout = int(sources_cfg.get("http_timeout_seconds", 15))
    now_iso = datetime.now(timezone.utc).isoformat()

    for src in sources_cfg.get("hwupgrade_sources", []):
        sid = src["id"]
        name = src["name"]
        if not src.get("enabled", True):
            health_list.append(
                SourceHealth(sid, name, "skipped", message="Disabilitato in config", checked_at=now_iso)
            )
            continue

        max_details = int(src.get("max_detail_fetches", 4))
        details_fetched = 0

        try:
            req = urllib.request.Request(src["url"], headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                page_html = resp.read().decode("latin-1", errors="ignore")

            threads = parse_hwupgrade_forum_html(page_html)
            for tid, title, url in threads:
                listing_id = make_stable_id(sid, tid)
                # Se il thread e gia stato analizzato in un run precedente, non rileggerlo senza corpo
                if listing_id in seen_ids:
                    continue
                body = ""
                # Legge il primo post SOLO per thread nuovi e potenzialmente in target (rate-limited)
                if (
                    details_fetched < max_details
                    and RE_CANDIDATE_TITLE.search(title)
                    and not RE_QUICK_SKIP.search(title)
                ):
                    try:
                        time.sleep(0.5)
                        body = _fetch_first_post(url, ua, timeout)
                        details_fetched += 1
                    except Exception:
                        body = ""

                all_listings.append(
                    RawListing(
                        id=listing_id,
                        title=title,
                        url=url,
                        source=name,
                        source_id=sid,
                        body=body,
                        published_at=now_iso,
                    )
                )

            health_list.append(
                SourceHealth(
                    source_id=sid,
                    name=name,
                    status="ok",
                    fetched=len(threads),
                    message=f"{len(threads)} thread ({details_fetched} dettagli letti)",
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
