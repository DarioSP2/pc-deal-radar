from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from radar.models import EvaluatedDeal, RawListing

# --- Pattern GPU Target ---
RE_5080 = re.compile(r"\b(?:rtx\s*)?5080\b", re.IGNORECASE)
RE_5070TI = re.compile(r"\b(?:rtx\s*)?5070\s*ti\b", re.IGNORECASE)
RE_4080SUPER = re.compile(r"\b(?:rtx\s*)?4080\s*(?:super|s)\b", re.IGNORECASE)

# GPU escluse esplicitamente: prefisso rtx/rx o suffisso ti/xt/xtx/gre obbligatorio per NON colpire CPU Ryzen 7600/7700/7800/7900 o DDR5 6800!
EXCLUDED_GPU_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("RTX 4070 Ti Super", re.compile(r"\b(?:rtx\s*)?4070\s*ti\s*super\b", re.IGNORECASE)),
    ("RTX 4070 Ti", re.compile(r"\b(?:rtx\s*)?4070\s*ti\b", re.IGNORECASE)),
    ("RTX 4070 Super", re.compile(r"\b(?:rtx\s*)?4070\s*super\b", re.IGNORECASE)),
    ("RTX 4070", re.compile(r"\b(?:rtx\s*)?4070\b", re.IGNORECASE)),
    ("RTX 5070 12GB", re.compile(r"\b(?:rtx\s*)?5070\b(?!\s*ti\b)", re.IGNORECASE)),
    ("RTX 4080 liscia", re.compile(r"\b(?:rtx\s*)?4080\b(?!\s*(?:super|s)\b)", re.IGNORECASE)),
    ("RTX 5060", re.compile(r"\b(?:rtx\s*)?5060(?:\s*ti)?\b", re.IGNORECASE)),
    ("RTX 4060", re.compile(r"\b(?:rtx\s*)?4060(?:\s*ti)?\b", re.IGNORECASE)),
    ("RTX 30xx", re.compile(r"\brtx\s*30(?:60|70|80|90)(?:\s*ti)?\b|\b30(?:60|70|80|90)\s*ti\b", re.IGNORECASE)),
    ("AMD RX 9060/9070", re.compile(r"\brx\s*90(?:60|70)(?:\s*xt)?\b|\b90(?:60|70)\s*xt\b", re.IGNORECASE)),
    (
        "AMD RX 7xxx/6xxx",
        re.compile(
            r"\brx\s*[67](?:600|700|800|900|950)(?:\s*(?:xt|xtx|gre))?\b|\b[67](?:600|700|800|900|950)\s*(?:xt|xtx|gre)\b",
            re.IGNORECASE,
        ),
    ),
]

# Esclusioni contestuali con word-boundary (evita falsi positivi su "non cerco scambi", "nessun guasto", "Grottaferrata")
CONTEXTUAL_EXCLUDE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("annuncio cerco/compro", re.compile(r"(?:^|\n)\s*(?:\[?(?:cerco|compro|acquisto)\]?)\b", re.IGNORECASE)),
    ("guasto/rotto", re.compile(r"(?<!\bnon\s)(?<!\bnessun\s)(?<!\bmai\s)(?<!\bsenza\s)\b(?:guast[oa]|rott[oa])\b", re.IGNORECASE)),
]

# --- Pattern CPU / Piattaforma ---
CPU_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Ryzen 7 9850X3D", re.compile(r"\b9850\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 7 9800X3D", re.compile(r"\b9800\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 7 7800X3D", re.compile(r"\b7800\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 9 9950X3D", re.compile(r"\b9950\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 9 9900X3D", re.compile(r"\b9900\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 9 7950X3D", re.compile(r"\b7950\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 9 7900X3D", re.compile(r"\b7900\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 5 7600X3D", re.compile(r"\b7600\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 7 9700X", re.compile(r"\b9700\s*x\b", re.IGNORECASE)),
    ("Ryzen 7 7700X", re.compile(r"\b7700\s*x\b", re.IGNORECASE)),
    ("Ryzen 7 7700", re.compile(r"\bryzen\s*(?:7\s*)?7700\b", re.IGNORECASE)),
    ("Ryzen 5 9600X", re.compile(r"\b9600\s*x\b", re.IGNORECASE)),
    ("Ryzen 5 7600X", re.compile(r"\b7600\s*x\b", re.IGNORECASE)),
    ("Ryzen 5 7600", re.compile(r"\bryzen\s*(?:5\s*)?7600\b", re.IGNORECASE)),
    ("Intel Core", re.compile(r"\b(?:i[579][-\s]?(?:12|13|14)\d{3}[kf]*|(?:core\s+)?ultra\s+[579]\s+\d{3}[kf]*)\b", re.IGNORECASE)),
]

RE_AM5_MOBO = re.compile(r"\b(?:b650e?|b850|b840|x670e?|x870e?|mobo|scheda\s+madre|mainboard|motherboard)\b", re.IGNORECASE)
RE_DDR5 = re.compile(r"\bddr5\b", re.IGNORECASE)
RE_DDR4 = re.compile(r"\bddr4\b|\bam4\b", re.IGNORECASE)
RE_RAM_32 = re.compile(r"\b(?:32\s*(?:gb|go)|2\s*[x×]\s*16\s*(?:gb|go)?)\b", re.IGNORECASE)
RE_RAM_64 = re.compile(r"\b(?:64\s*(?:gb|go)|2\s*[x×]\s*32\s*(?:gb|go)?)\b", re.IGNORECASE)
RE_RAM_16 = re.compile(r"\b(?:16\s*(?:gb|go)|2\s*[x×]\s*8\s*(?:gb|go)?)\b", re.IGNORECASE)
RE_RAM_SPEED = re.compile(r"\b(5600|6000|6200|6400|6800)\s*(?:mhz|mt/s)?\b", re.IGNORECASE)
RE_RAM_CL = re.compile(r"\bcl\s*(28|30|32|34|36|38|40)\b", re.IGNORECASE)

RE_SSD_2TB = re.compile(r"\b(?:2\s*(?:tb|to)|2000\s*(?:gb|go))\b", re.IGNORECASE)
RE_SSD_4TB = re.compile(r"\b(?:4\s*(?:tb|to)|4000\s*(?:gb|go))\b", re.IGNORECASE)
RE_SSD_1TB = re.compile(r"\b(?:1\s*(?:tb|to)|1000\s*(?:gb|go))\b", re.IGNORECASE)
RE_NVME = re.compile(
    r"\b(?:nvme|m\.?2|pcie\s*[45](?:\.0)?|gen\s*[45]|nm790|sn850x|sn770|sn580|kc3000|990\s*pro|980\s*pro|p3\s*plus|p310|nv3|exceria|t500|fury\s*renegade)\b",
    re.IGNORECASE,
)
# Evita "pcie5" senza ".0" per non confondere PSU "MSI MPG A850G PCIE5" con SSD PCIe 5.0!
RE_PCIE5_SSD = re.compile(r"\b(?:pcie\s*5\.0|gen\s*5|nm1090|t700|t705|mp700|9100\s*pro)\b", re.IGNORECASE)
RE_SATA_HDD = re.compile(
    r"\b(?:hdd|hard\s*disk|sata|esterno|external|usb\s*3)\b|\b(?:2\.5|3[.,]5)\s*(?:zoll\b|\"|poll(?:ici)?\b)",
    re.IGNORECASE,
)

RE_PSU = re.compile(r"\b(750|850|1000|1200)\s*w\b|rm850|a850gl|atx\s*3\.[01]|12v-?2x6", re.IGNORECASE)
RE_PC_HINT = re.compile(
    r"\b(?:pc\s+(?:completo|gaming|gamer|fisso|fixe|desktop|assemblato|vr)|gaming[-\s]?pc|computer\s+(?:fisso|gaming|completo)|build\s+(?:completa|gaming|am5)|workstation)\b",
    re.IGNORECASE,
)
RE_BUNDLE_HINT = re.compile(r"\b(?:blocco|combo|kit\s+upgrade|bundle)\b", re.IGNORECASE)
RE_CASE_COOLER = re.compile(r"\b(?:case|cabinet|aio|dissipatore|phantom\s*spirit|peerless|360\s*mm|240\s*mm|scheda\s*madre|mobo)\b", re.IGNORECASE)
RE_FATTURA = re.compile(r"\b(?:fattura|fatture|scontrino|garanzia|ricevuta)\b", re.IGNORECASE)

# --- Pattern Prezzi ---
# Supporta sia formato EU/IT (2.450, 1.299,90, 2'499) sia formato EN/Keepa (1,249.99, 1,249) senza mai attraversare newline
_NUM_THOUSANDS = r"[0-9]{1,2}(?:[.' ][0-9]{3}(?:,[0-9]{1,2})?|,[0-9]{3}(?:\.[0-9]{1,2})?)"
_NUM_PLAIN = r"[0-9]{2,4}(?:[.,][0-9]{1,2})?"
_NUM_PLAIN_34 = r"[0-9]{3,4}(?:[.,][0-9]{1,2})?"

RE_PRICE_AFTER_CUR = re.compile(
    rf"(?:€|\beur\b|\beuro\b)[ \t]*({_NUM_THOUSANDS}|{_NUM_PLAIN})(?![0-9%])",
    re.IGNORECASE,
)
RE_PRICE_BEFORE_CUR = re.compile(
    rf"(?<![0-9a-zA-Z.,])({_NUM_THOUSANDS}|{_NUM_PLAIN})[ \t]*(?:€|\beur\b|\beuro\b)",
    re.IGNORECASE,
)
RE_PRICE_LABELED = re.compile(
    rf"\b(?:prezzo|chiedo|richiesta|vendo\s+a|sceso\s+a|ribassato\s+a|a\s+soli|solo\s+pc\s+a)[ \t]*[:=]?[ \t]*({_NUM_THOUSANDS}|{_NUM_PLAIN_34})(?![0-9%])",
    re.IGNORECASE,
)
# Rileva esplicitamente ribassi, promo ("da 1.599 € a 1.249 €", "→ 299 €") o "solo pc" CON valuta esplicita
RE_PRICE_DROP_EXPLICIT = re.compile(
    r"(?:sceso\s+(?:da[^\n]{0,25})?\ba|ribassato\s+(?:da[^\n]{0,25})?\ba|da[ \t]+(?:€|\beur\b|\beuro\b)?[ \t]*[0-9][0-9.,' ]{1,10}(?:[ \t]*(?:€|\beur\b|\beuro\b))?[ \t]+\ba|(?:→|->|=>)[ \t]*(?:offerta[ \t]*[:=]?)?|solo\s+pc\s*(?:a\b|:)?)[ \t]*"
    rf"(?:(?:€|\beur\b|\beuro\b)[ \t]*({_NUM_THOUSANDS}|{_NUM_PLAIN_34})(?![0-9a-zA-Z%])"
    rf"|({_NUM_THOUSANDS}|{_NUM_PLAIN_34})[ \t]*(?:€|\beur\b|\beuro\b))",
    re.IGNORECASE,
)
RE_NO_GPU_HINT = re.compile(
    r"\b(?:senza\s+(?:gpu|scheda\s+video|vga)|(?:gpu|scheda\s+video)\s+non\s+inclus[ao]|non\s+inclus[ao]\s+(?:la\s+)?(?:gpu|scheda\s+video)|usavo\s+con)\b",
    re.IGNORECASE,
)
RE_VISTO_PIACIUTO = re.compile(r"\bvisto\s+e\s+piaciuto\b", re.IGNORECASE)

# Finestra ampia (fino a 65 char) per evitare di confondere 16GB VRAM di modelli lunghi (es. PNY Epic-X RGB Triple Fan Plus OC 16GB) con 16GB RAM
RE_GPU_VRAM = re.compile(
    r"(?:(?:rtx\s*)?(?:5080|5070\s*ti|4080\s*(?:super|s)?|4070\s*ti\s*super)[^,\n]{0,65}?\b16\s*(?:gb|go|g)\b|\b16\s*(?:gb|go)\s*(?:vram|gddr[67]|oc)\b)",
    re.IGNORECASE,
)

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

RE_FB_ITEM_ID = re.compile(r"facebook\.com/marketplace/item/(\d+)", re.IGNORECASE)
RE_EBAY_ITM_ID = re.compile(r"(ebay\.[a-z.]+/itm/)(?:[^/?#]+/)?(\d+)", re.IGNORECASE)
RE_SMALL_SSD = re.compile(r"\b(?:1\s*tb|1000\s*gb|512\s*gb|500\s*gb|256\s*gb|250\s*gb)\b", re.IGNORECASE)
RE_SMALL_RAM = re.compile(r"\b(?:16\s*gb|8\s*gb|2\s*[x×]\s*8\s*(?:gb)?)\b", re.IGNORECASE)


def canonicalize_url(url: str) -> str:
    """Normalizza URL Facebook Marketplace, eBay /itm/[slug/]<id> e rimuove parametri tracking volatili su Subito."""
    clean = url.strip()
    m = RE_FB_ITEM_ID.search(clean)
    if m:
        return f"https://www.facebook.com/marketplace/item/{m.group(1)}"
    em = RE_EBAY_ITM_ID.search(clean)
    if em:
        return f"https://www.{em.group(1).lower()}{em.group(2)}"
    low = clean.lower()
    if "subito.it/" in low and "?" in clean:
        parts = urlsplit(clean)
        kept = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=False)
            if not k.lower().startswith("utm_") and k.lower() not in ("kxconfid", "fbclid")
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), ""))
    return clean


def make_stable_id(source_id: str, url_or_key: str) -> str:
    norm = canonicalize_url(url_or_key)
    digest = hashlib.sha1(f"{source_id}:{norm}".encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"{source_id}-{digest}"


def _parse_italian_number(raw: str) -> float | None:
    cleaned = raw.strip().replace("'", "").replace(" ", "")
    if "," in cleaned and "." in cleaned:
        # Formato misto: l'ultimo separatore e quello decimale ("1,249.99" Keepa/EN vs "1.249,99" EU/IT)
        if cleaned.rfind(".") > cleaned.rfind(","):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) == 3:
            cleaned = "".join(parts)
        else:
            cleaned = cleaned.replace(",", ".")
    elif "." in cleaned:
        parts = cleaned.split(".")
        if len(parts) == 2 and len(parts[1]) == 3:
            cleaned = "".join(parts)
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if val < 70 or val > 9500:
        return None
    return round(val, 2)


def _normalize_spaces(text: str) -> str:
    return text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2009", " ")


def extract_all_currency_prices(text: str) -> list[float]:
    """Restituisce tutti gli importi validi con valuta esplicita (€ / EUR / euro) ordinati per posizione."""
    norm = _normalize_spaces(text)
    found: list[tuple[int, float]] = []
    for regex in (RE_PRICE_AFTER_CUR, RE_PRICE_BEFORE_CUR):
        for match in regex.finditer(norm):
            val = _parse_italian_number(match.group(1))
            if val is not None:
                found.append((match.start(), val))
    found.sort(key=lambda x: x[0])
    return [v for _, v in found]


def extract_price(text: str, price_hint: float | None = None) -> float | None:
    if price_hint is not None and 70 <= price_hint <= 9500:
        return round(float(price_hint), 2)
    text = _normalize_spaces(text)

    # 1. Priorita assoluta a ribassi o "solo pc" espliciti (es. "sceso da 2.850 € a 2.650 €")
    drop_matches = [
        v
        for m in RE_PRICE_DROP_EXPLICIT.finditer(text)
        if (raw_num := (m.group(1) or m.group(2))) and (v := _parse_italian_number(raw_num)) is not None
    ]
    if drop_matches:
        return drop_matches[-1]

    # 2. Prezzi con valuta esplicita (€ / EUR / euro)
    cur_candidates: list[tuple[int, float]] = []
    for regex in (RE_PRICE_AFTER_CUR, RE_PRICE_BEFORE_CUR):
        for match in regex.finditer(text):
            val = _parse_italian_number(match.group(1))
            if val is not None:
                cur_candidates.append((match.start(), val))

    # 3. Fallback su etichette ("chiedo 2400") solo se non ci sono prezzi con valuta
    if not cur_candidates:
        for match in RE_PRICE_LABELED.finditer(text):
            val = _parse_italian_number(match.group(1))
            if val is not None:
                cur_candidates.append((match.start(), val))

    if not cur_candidates:
        return None

    # Ordina per posizione nel testo: se ci sono importi molto piu piccoli (es. monitor +300 € o spedizione),
    # tieni i prezzi principali (>= 50% del massimo) e prendi il primo (prezzo dell'oggetto principale)
    cur_candidates.sort(key=lambda x: x[0])
    max_val = max(v for _, v in cur_candidates)
    main_vals = [v for _, v in cur_candidates if v >= max_val * 0.5]
    return main_vals[0]


def detect_gpu(text: str) -> tuple[str, str]:
    """Restituisce (target_gpu, excluded_gpu)."""
    if RE_5080.search(text):
        return "RTX 5080 16GB", ""
    if RE_5070TI.search(text):
        return "RTX 5070 Ti 16GB", ""
    if RE_4080SUPER.search(text):
        return "RTX 4080 Super 16GB", ""
    for label, pattern in EXCLUDED_GPU_PATTERNS:
        if pattern.search(text):
            return "", label
    return "", ""


def detect_cpu(text: str) -> str:
    for label, pattern in CPU_PATTERNS:
        if pattern.search(text):
            return label
    if re.search(r"\bryzen\s*[579]\b", text, re.IGNORECASE) and RE_AM5_MOBO.search(text):
        return "Ryzen AM5"
    return ""


def detect_ram(text: str) -> str:
    ram_text = RE_GPU_VRAM.sub(" ", text)
    has_speed_cl = bool(RE_RAM_SPEED.search(ram_text) and RE_RAM_CL.search(ram_text))
    if not (RE_DDR5.search(ram_text) or RE_RAM_32.search(ram_text) or RE_RAM_64.search(ram_text) or has_speed_cl):
        return ""
    parts: list[str] = []
    if RE_RAM_64.search(ram_text):
        parts.append("64GB")
    elif RE_RAM_32.search(ram_text):
        parts.append("32GB")
    elif RE_RAM_16.search(ram_text):
        parts.append("16GB")
    if RE_DDR5.search(ram_text):
        parts.append("DDR5")
    sp = RE_RAM_SPEED.search(ram_text)
    if sp:
        parts.append(sp.group(1))
    cl = RE_RAM_CL.search(ram_text)
    if cl:
        parts.append(f"CL{cl.group(1)}")
    if not any(g in parts for g in ("16GB", "32GB", "64GB")):
        parts.append("(GB da confermare)")
    return " ".join(parts)


def detect_storage(text: str) -> str:
    cap = ""
    if RE_SSD_4TB.search(text):
        cap = "4TB"
    elif RE_SSD_2TB.search(text):
        cap = "2TB"
    elif RE_SSD_1TB.search(text):
        cap = "1TB"
    if not cap:
        return ""
    if RE_PCIE5_SSD.search(text):
        return f"{cap} NVMe PCIe 5.0"
    if (
        RE_NVME.search(text)
        or "ssd" in text.lower()
        or re.search(
            r"\b(?:crucial|teamgroup|samsung|kingston|lexar|kioxia|sabrent|wd\s*black|wd\s*blue|g50)\b",
            text,
            re.IGNORECASE,
        )
    ):
        return f"{cap} NVMe"
    return ""


def detect_psu(text: str) -> str:
    m = RE_PSU.search(text)
    if not m:
        return ""
    return m.group(0).upper()


def detect_location(text: str, location_hint: str, rules: dict[str, Any]) -> tuple[str, int]:
    """Restituisce (display_location, local_tier): 1 = Savona/Bologna comodo, 2 = Milano/Basso Piemonte, 0 = altro."""
    combined = f"{location_hint} {text}".lower()

    for city in rules.get("local_tier1_regions", []):
        if re.search(rf"\b{re.escape(city.lower())}\b", combined):
            return (location_hint or city.title()), 1
    for city in rules.get("local_tier2_regions", []):
        if re.search(rf"\b{re.escape(city.lower())}\b", combined):
            return (location_hint or city.title()), 2

    bracket_tags = re.findall(r"\[([^\]]{2,25})\]", text)
    t1_tags = {t.lower() for t in rules.get("local_tier1_tags", [])}
    t2_tags = {t.lower() for t in rules.get("local_tier2_tags", [])}
    region_by_tag = {
        "bo": "Area Bologna",
        "mo": "Area Bologna/Modena",
        "fe": "Area Bologna/Ferrara",
        "sv": "Savona/Liguria",
        "ge": "Genova/Liguria",
        "po": "Prato (~55 min da BO)",
        "fi": "Firenze Nord (~1h da BO)",
        "mi": "Area Milano (Fascia 2)",
        "mb": "Area Milano/Monza (Fascia 2)",
        "al": "Basso Piemonte (Fascia 2)",
        "at": "Basso Piemonte (Fascia 2)",
        "cn": "Basso Piemonte (Fascia 2)",
    }
    for tag in bracket_tags:
        tokens = re.findall(r"[a-z]{2,}", tag.lower())
        for tok in tokens:
            if tok in t1_tags:
                return f"{tok.upper()} ({region_by_tag.get(tok, 'Fascia 1')})", 1
            if tok in t2_tags:
                return f"{tok.upper()} ({region_by_tag.get(tok, 'Fascia 2')})", 2

    if location_hint:
        return location_hint, 0
    if bracket_tags:
        return bracket_tags[0].strip(), 0
    return "Italia / UE", 0


def _is_excluded_text(text: str, rules: dict[str, Any]) -> str | None:
    lowered = f" {text.lower()} "
    for term in rules.get("exclude_terms", []):
        if term.lower() in lowered:
            return term
    for label, pattern in CONTEXTUAL_EXCLUDE_PATTERNS:
        if pattern.search(text):
            return label
    return None


def _count_pc_components(text: str, cpu: str, ram: str, storage: str, psu: str) -> int:
    count = 0
    if cpu:
        count += 1
    if RE_AM5_MOBO.search(text):
        count += 1
    if ram:
        count += 1
    if storage:
        count += 1
    if psu:
        count += 1
    if RE_CASE_COOLER.search(text):
        count += 1
    return count


def evaluate_listing(listing: RawListing, rules: dict[str, Any]) -> EvaluatedDeal | None:
    """Applica i filtri rigidi (5080 / 5070 Ti + 4080 Super affarone + ibrido AM5) e calcola score/verdetto."""
    full_text = f"{listing.title}\n{listing.body}".strip()
    now_iso = datetime.now(timezone.utc).isoformat()
    clean_url = canonicalize_url(listing.url)

    # Se e una pista manuale archiviata, la preserviamo nel tab archivio senza notificarla
    if listing.is_manual and listing.manual_status == "archiviato":
        gpu_ok, gpu_ex = detect_gpu(full_text)
        return EvaluatedDeal(
            id=listing.id,
            title=listing.title,
            url=clean_url,
            source=listing.source,
            source_id=listing.source_id,
            category="archived",
            verdict="ARCHIVED",
            score=0,
            price=extract_price(full_text, listing.price_hint),
            location=listing.location_hint or "Area Bologna",
            is_local=True,
            gpu=gpu_ok or gpu_ex or "N/D",
            cpu=detect_cpu(full_text),
            ram=detect_ram(full_text),
            storage=detect_storage(full_text),
            psu=detect_psu(full_text),
            reasons=[],
            warnings=["Archiviato manualmente"],
            published_at=listing.published_at or now_iso,
            first_seen_at=now_iso,
            is_manual=True,
            status="archiviato",
            notes=listing.manual_notes,
        )

    if not listing.is_manual:
        if _is_excluded_text(full_text, rules):
            return None

    gpu_target, gpu_excluded = detect_gpu(full_text)
    cpu = detect_cpu(full_text)
    if gpu_excluded and not listing.is_manual:
        # Non scartare un blocco AM5 che cita una GPU esclusa solo come "non inclusa" / "usavo con RTX 4070"
        is_no_gpu_bundle = bool(RE_NO_GPU_HINT.search(full_text)) and (
            bool(RE_BUNDLE_HINT.search(full_text)) or ("X3D" in cpu and bool(RE_AM5_MOBO.search(full_text)))
        )
        if not is_no_gpu_bundle:
            return None

    ram = detect_ram(full_text)
    storage = detect_storage(full_text)
    psu = detect_psu(full_text)
    price = extract_price(full_text, listing.price_hint)
    location, local_tier = detect_location(full_text, listing.location_hint, rules)
    is_local = local_tier in (1, 2)

    comp_count = _count_pc_components(full_text, cpu, ram, storage, psu)
    title_cpu = detect_cpu(listing.title)
    title_has_pc = bool(RE_PC_HINT.search(listing.title)) or bool(title_cpu) or bool(detect_ram(listing.title))
    body_explicit_pc = bool(RE_PC_HINT.search(listing.body))
    if listing.source_id == "hwupgrade_comp" and not title_has_pc and not body_explicit_pc:
        is_pc = False
    elif gpu_target and not title_has_pc and not body_explicit_pc and comp_count < 3:
        is_pc = False
    else:
        is_pc = bool(RE_PC_HINT.search(full_text)) or comp_count >= 2

    category = ""
    if gpu_target == "RTX 5080 16GB":
        category = "pc_5080" if is_pc else "gpu_5080"
    elif gpu_target == "RTX 5070 Ti 16GB":
        category = "pc_5070ti" if is_pc else "gpu_5070ti"
    elif gpu_target == "RTX 4080 Super 16GB":
        category = "pc_4080super" if is_pc else "gpu_4080super"
    else:
        title_low = listing.title.lower()
        if ("am4" in title_low or "ddr4" in title_low) and "am5" not in title_low:
            return None
        if RE_DDR4.search(full_text) and not RE_DDR5.search(full_text):
            return None
        has_x3d = "X3D" in cpu
        has_mobo = bool(RE_AM5_MOBO.search(full_text))
        has_bundle_words = bool(RE_BUNDLE_HINT.search(full_text))
        has_32gb_ddr5 = bool(RE_DDR5.search(full_text) and (RE_RAM_32.search(full_text) or RE_RAM_64.search(full_text)))
        has_am5_mention = bool(re.search(r"\bam5\b", full_text, re.IGNORECASE))

        if (has_x3d and (has_mobo or has_bundle_words or has_32gb_ddr5)) or (
            has_bundle_words and (has_mobo or has_am5_mention) and has_32gb_ddr5
        ):
            if listing.source_id == "toms_hw_valutazione" and price is None:
                return None
            category = "am5_bundle"
        elif (
            RE_DDR5.search(full_text)
            and (RE_RAM_32.search(full_text) or RE_RAM_64.search(full_text))
            and not is_pc
            and not has_mobo
            and not cpu
        ):
            # Evita che un kit 16GB/8GB o titolo troncato eBay erediti "32gb" dall'oggetto della ricerca salvata
            has_title_ram_ok = bool(RE_RAM_32.search(listing.title) or RE_RAM_64.search(listing.title))
            if listing.source_id == "email_ebay" and not has_title_ram_ok:
                return None
            if RE_SMALL_RAM.search(listing.title) and not has_title_ram_ok:
                return None
            category = "ram_ddr5_32gb"
        elif (
            (RE_SSD_2TB.search(full_text) or RE_SSD_4TB.search(full_text))
            and RE_NVME.search(full_text)
            and not RE_SATA_HDD.search(full_text)
            and not is_pc
            and not cpu
            and not has_mobo
        ):
            # Evita che SSD 512GB/1TB o titoli troncati eBay ("WD BLACK SN7...") ereditino "2tb" dall'oggetto email!
            has_title_ssd_ok = bool(RE_SSD_2TB.search(listing.title) or RE_SSD_4TB.search(listing.title))
            if listing.source_id == "email_ebay" and not has_title_ssd_ok:
                return None
            if RE_SMALL_SSD.search(listing.title) and not has_title_ssd_ok:
                return None
            category = "ssd_2tb_pcie4"
        else:
            return None

    budget = rules["budget"]
    core_2tb = int(budget["reference_core_2tb"])
    net_cap = int(budget["net_pc_cap"])  # 2.415 € (cap netto solo PC, escluso adattatore PSVR2 85 €)
    thresholds = rules["thresholds"][category]
    scam_below = thresholds["scam_below"]
    hot_max = thresholds["hot_max"]
    watch_max = thresholds["watch_max"]

    # Fascia 2 (Milano / Basso Piemonte / Prato): soglia PC leggermente piu stretta su annunci automatici
    if local_tier == 2 and not listing.is_manual:
        if category in ("pc_5070ti", "pc_5080"):
            watch_max = min(watch_max, 2600 if "prato" in location.lower() else 2550)
        elif category == "pc_4080super":
            watch_max = min(watch_max, 2050)

    is_pc_cat = category in ("pc_5080", "pc_5070ti", "pc_4080super")
    reasons: list[str] = []
    warnings: list[str] = []
    verdict = ""
    score = 50
    target_hint = ""
    effective_price: float | None = price
    discount_pct: int | None = None

    # --- Calcolo TCO effettivo per PC completi (prezzo reale chiavi in mano) ---
    tco_parts: list[str] = []
    if is_pc_cat and price is not None:
        tco = price
        if "1TB" in storage:
            tco += 150
            tco_parts.append("+150 € 2° SSD")
        if cpu and "Intel" in cpu:
            tco += 350
            tco_parts.append("+350 € piattaforma Intel (no upgrade X3D)")
        elif cpu and "X3D" not in cpu:
            tco += 200
            tco_parts.append("+200 € upgrade X3D")
        if "16GB" in ram:
            tco += 250
            tco_parts.append("+250 € upgrade 32GB")
        effective_price = round(tco, 2)

    if price is None:
        if category in ("pc_5080", "gpu_5080", "pc_5070ti", "gpu_5070ti", "am5_bundle") or listing.is_manual:
            verdict = "CHECK_NO_PRICE"
            score = 45
            warnings.append("Prezzo non rilevato automaticamente: apri l'annuncio")
        else:
            return None
    elif price < scam_below and not listing.is_manual:
        if category in ("pc_5080", "gpu_5080", "pc_5070ti", "gpu_5070ti", "pc_4080super", "gpu_4080super"):
            verdict = "SUSPECT_SCAM"
            score = 15
            warnings.append(
                f"Prezzo anomalo ({price:.0f} € < soglia {scam_below} €): alto rischio truffa/esca — SOLO ritiro a mano, zero acconti"
            )
        else:
            verdict = "CHECK_NO_PRICE"
            score = 52
            warnings.append(f"Prezzo parziale/singolo pezzo ({price:.0f} €): verifica se riferito all'intero blocco")
    elif price > watch_max and not listing.is_manual:
        return None
    else:
        assert effective_price is not None
        if category in ("pc_5080", "pc_5070ti"):
            # Scala calibrata sul TCO rispetto al cap netto 2.415 €:
            # 90-100 riservati SOLO a veri affari gia pronti (TCO <= 2.415 €); trattabili in fascia 68-85!
            is_5080 = category == "pc_5080"
            if effective_price <= net_cap:
                verdict = "HOT_5080" if is_5080 else "HOT_5070TI"
                score = 88 + min(8, round((net_cap - effective_price) / 45)) + (4 if is_5080 else 0)
                reasons.append(f"TCO pronto sotto cap netto ({effective_price:.0f} € ≤ {net_cap} €)")
            else:
                verdict = "HOT_5080" if is_5080 else "WATCH_5070TI"
                score = max(62, round(84 - (effective_price - net_cap) / 28)) + (5 if is_5080 else 0)
                delta = int(effective_price - net_cap)
                if tco_parts:
                    reasons.append(f"TCO stimato {effective_price:.0f} € ({', '.join(tco_parts)}) — +{delta} € sul cap netto {net_cap} €")
                else:
                    reasons.append(f"PC completo 2TB trattabile — +{delta} € sul cap netto {net_cap} €")

            # Target di trattativa dinamico (coerente con CPU e storage!)
            t_high = 2450 if (any(x in cpu for x in ("9850X3D", "9800X3D", "9950X3D", "9900X3D")) or is_5080) else net_cap
            if "1TB" in storage:
                t_high -= 100
            if cpu and "Intel" in cpu:
                t_high -= 300
            elif cpu and "X3D" not in cpu:
                t_high -= 165
            t_low = max(1850, t_high - 100)
            if effective_price <= net_cap:
                target_hint = f"Già entro cap netto ({net_cap} €): chiudi subito se supera il test!"
            else:
                if cpu and "Intel" in cpu:
                    extra_note = " (piattaforma Intel, non aggiornabile a X3D)"
                elif cpu and "X3D" not in cpu:
                    extra_note = " (lascia margine upgrade X3D)"
                else:
                    extra_note = ""
                target_hint = f"Target trattativa: {t_low:,} – {t_high:,} €{extra_note}".replace(",", ".")

        elif category == "pc_4080super":
            verdict = "AFFARONE_4080S"
            if effective_price <= 2050:
                score = 88 + min(6, round((2050 - effective_price) / 40))
            else:
                score = max(68, round(84 - (effective_price - 2050) / 25))
            reasons.append(f"Eccezione 4080 Super AFFARONE (TCO {effective_price:.0f} € vs cap netto {net_cap} €)")
            target_hint = "Target chiusura affarone: ≤ 2.000 – 2.050 €"

        else:
            # Scala separata per GPU singole & componenti ibridi: basata sullo SCONTO % reale vs nuovo dic 2026!
            market_baselines = {
                "gpu_5080": 1800.0,
                "gpu_5070ti": 1596.0,
                "gpu_4080super": 1300.0,
                "am5_bundle": 970.0,
                "ram_ddr5_32gb": 523.0,
                "ssd_2tb_pcie4": 288.0,
            }
            base_mkt = market_baselines[category]
            discount_pct = max(0, min(75, round((1.0 - price / base_mkt) * 100)))
            # Calibrazione sulle soglie reali hot_max/watch_max (watch_max ~70, hot_max ~82, sotto hot_max fino a 95)
            span_watch = max(1.0, watch_max - hot_max)
            span_hot = max(1.0, hot_max - scam_below)
            if price <= hot_max:
                score = round(82 + min(13.0, ((hot_max - price) / span_hot) * 18.0))
            else:
                score = round(70 + max(0.0, ((watch_max - price) / span_watch) * 11.0))
            if category == "gpu_5080":
                score += 4
            score = max(65, min(98, score))

            if category == "gpu_5080":
                verdict = "HOT_5080"
                reasons.append(f"UNICORNO RTX 5080 singola (-{discount_pct}% vs ~1.800 €)")
                target_hint = f"Con blocco AM5 usato (~650 €) → totale ~{int(price + 1150)} €"
            elif category == "gpu_5070ti":
                verdict = "HOT_5070TI" if price <= hot_max else "WATCH_5070TI"
                reasons.append(f"RTX 5070 Ti singola (-{discount_pct}% vs nuovo 1.596 €)")
                target_hint = f"Con blocco AM5 usato (~650 €) → totale ~{int(price + 1150)} € (tutto nuovo ~{int(price + core_2tb)} €)"
            elif category == "gpu_4080super":
                verdict = "AFFARONE_4080S"
                reasons.append(f"RTX 4080 Super singola AFFARONE (-{discount_pct}% vs ~1.300 €)")
                target_hint = f"Con blocco AM5 usato (~650 €) → totale ~{int(price + 1150)} €"
            else:
                verdict = "HOT_HYBRID"
                label_map = {
                    "am5_bundle": f"Blocco AM5 usato (-{discount_pct}% vs ~970 € nuovi)",
                    "ram_ddr5_32gb": f"RAM 32GB DDR5-6000 (-{discount_pct}% vs 523 € su Idealo)",
                    "ssd_2tb_pcie4": f"SSD 2TB NVMe PCIe 4.0 (-{discount_pct}% vs 288 € su Idealo)",
                }
                reasons.append(f"{label_map[category]} ({price:.0f} €)")
                target_hint = f"Target ibrido: ≤ {hot_max} €"

    # --- Bonus/penalita calibrati (pesi contenuti: la provincia non sovrasta mai l'hardware!) ---
    if local_tier == 1:
        score += 5
        reasons.append(f"Ritiro comodo (Fascia 1 ≤45 min): {location}")
    elif local_tier == 2:
        score += 3
        reasons.append(f"Ritiro raggiungibile (Fascia 2 ~1h): {location}")

    if any(x in cpu for x in ("9850X3D", "9800X3D", "9950X3D", "9900X3D")):
        score += 6
        reasons.append(f"CPU top: {cpu}")
    elif "7800X3D" in cpu:
        score += 4
        reasons.append("CPU ideale VR/sim: Ryzen 7 7800X3D")
    elif is_pc_cat and cpu and "Intel" in cpu:
        score -= 6
        warnings.append("Piattaforma Intel (non aggiornabile a Ryzen X3D; +350 € inclusi nel TCO)")
    elif is_pc_cat and cpu and "X3D" not in cpu:
        warnings.append(f"CPU non-X3D ({cpu}): +200 € inclusi nel TCO per eventuale upgrade X3D")

    if RE_VISTO_PIACIUTO.search(full_text):
        score -= 10
        warnings.append("Clausola 'visto e piaciuto' (-10 pt): verifica fatture e prova dal vivo obbligatoria")

    if "2TB" in storage or "4TB" in storage:
        reasons.append(f"Storage pronto ({storage})")
    elif is_pc_cat and "1TB" in storage:
        warnings.append("Solo 1TB SSD: +150 € inclusi nel TCO per 2° NVMe")
    elif is_pc_cat and not storage:
        score -= 3
        warnings.append("Capacità SSD non specificata (-3 pt incertezza)")

    if is_pc_cat:
        if "16GB" in ram:
            score -= 6
            warnings.append("Solo 16GB RAM: +250 € inclusi nel TCO per upgrade a 32GB")
        elif not ram or "da confermare" in ram:
            score -= 5
            warnings.append("Capacità RAM da confermare (-5 pt incertezza)")

    if RE_FATTURA.search(full_text):
        score += 2
        reasons.append("Menziona fattura/garanzia")

    if category == "ssd_2tb_pcie4" and RE_PCIE5_SSD.search(full_text):
        reasons.append("PCIe 5.0 a prezzo da PCIe 4.0!")

    # Per PC trattabili (TCO > cap netto, o > hot_max per 5080), cap massimo a 87 così 90-100 resta riservato ai veri affari pronti!
    cap_for_score = hot_max if category == "pc_5080" else net_cap
    if is_pc_cat and effective_price is not None and effective_price > cap_for_score:
        score = min(87, score)

    score = max(0, min(100, score))

    return EvaluatedDeal(
        id=listing.id,
        title=listing.title.strip(),
        url=clean_url,
        source=listing.source,
        source_id=listing.source_id,
        category=category,
        verdict=verdict,
        score=score,
        price=price,
        effective_price=effective_price,
        discount_pct=discount_pct,
        location=location,
        is_local=is_local,
        gpu=gpu_target or ("—" if category in ("am5_bundle", "ram_ddr5_32gb", "ssd_2tb_pcie4") else ""),
        cpu=cpu,
        ram=ram,
        storage=storage,
        psu=psu,
        reasons=reasons,
        warnings=warnings,
        target_price_hint=target_hint,
        published_at=listing.published_at or now_iso,
        first_seen_at=now_iso,
        is_manual=listing.is_manual,
        status=listing.manual_status or "nuovo",
        notes=listing.manual_notes,
    )
