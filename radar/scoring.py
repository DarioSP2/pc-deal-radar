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
    ("Ryzen 7 9800X3D", re.compile(r"\b9800\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 7 7800X3D", re.compile(r"\b7800\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 9 9950X3D", re.compile(r"\b9950\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 9 7950X3D", re.compile(r"\b7950\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 9 7900X3D", re.compile(r"\b7900\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 5 7600X3D", re.compile(r"\b7600\s*x3d\b", re.IGNORECASE)),
    ("Ryzen 7 9700X", re.compile(r"\b9700\s*x\b", re.IGNORECASE)),
    ("Ryzen 7 7700X", re.compile(r"\b7700\s*x\b", re.IGNORECASE)),
    ("Ryzen 7 7700", re.compile(r"\bryzen\s*(?:7\s*)?7700\b", re.IGNORECASE)),
    ("Ryzen 5 9600X", re.compile(r"\b9600\s*x\b", re.IGNORECASE)),
    ("Ryzen 5 7600X", re.compile(r"\b7600\s*x\b", re.IGNORECASE)),
    ("Ryzen 5 7600", re.compile(r"\bryzen\s*(?:5\s*)?7600\b", re.IGNORECASE)),
    ("Intel Core", re.compile(r"\b(?:i[579][-\s]?(?:12|13|14)\d{3}[kf]*|core\s+ultra\s+[579]\s+\d{3}[kf]*)\b", re.IGNORECASE)),
]

RE_AM5_MOBO = re.compile(r"\b(?:am5|b650e?|b850|b840|x670e?|x870e?)\b", re.IGNORECASE)
RE_DDR5 = re.compile(r"\bddr5\b", re.IGNORECASE)
RE_DDR4 = re.compile(r"\bddr4\b|\bam4\b", re.IGNORECASE)
RE_RAM_32 = re.compile(r"\b(?:32\s*gb|2\s*[x×]\s*16\s*(?:gb)?)\b", re.IGNORECASE)
RE_RAM_64 = re.compile(r"\b(?:64\s*gb|2\s*[x×]\s*32\s*(?:gb)?)\b", re.IGNORECASE)
RE_RAM_16 = re.compile(r"\b(?:16\s*gb|2\s*[x×]\s*8\s*(?:gb)?)\b", re.IGNORECASE)
RE_RAM_SPEED = re.compile(r"\b(5600|6000|6200|6400|6800)\s*(?:mhz|mt/s)?\b", re.IGNORECASE)
RE_RAM_CL = re.compile(r"\bcl\s*(28|30|32|34|36|38|40)\b", re.IGNORECASE)

RE_SSD_2TB = re.compile(r"\b(?:2\s*tb|2000\s*gb)\b", re.IGNORECASE)
RE_SSD_4TB = re.compile(r"\b(?:4\s*tb|4000\s*gb)\b", re.IGNORECASE)
RE_SSD_1TB = re.compile(r"\b(?:1\s*tb|1000\s*gb)\b", re.IGNORECASE)
RE_NVME = re.compile(
    r"\b(?:nvme|m\.?2|pcie\s*[45](?:\.0)?|gen\s*[45]|nm790|sn850x|sn770|sn580|kc3000|990\s*pro|980\s*pro|p3\s*plus|p310|nv3|exceria|t500|fury\s*renegade)\b",
    re.IGNORECASE,
)
RE_PCIE5_SSD = re.compile(r"\b(?:pcie\s*5(?:\.0)?|gen\s*5|nm1090|t700|t705|mp700)\b", re.IGNORECASE)
RE_SATA_HDD = re.compile(r"\b(?:hdd|hard\s*disk|sata|2\.5\"|esterno|external|usb\s*3)\b", re.IGNORECASE)

RE_PSU = re.compile(r"\b(750|850|1000|1200)\s*w\b|rm850|a850gl|atx\s*3\.[01]|12v-?2x6", re.IGNORECASE)
RE_PC_HINT = re.compile(
    r"\b(?:pc\s+(?:completo|gaming|fisso|desktop|assemblato|vr)|computer\s+(?:fisso|gaming|completo)|build\s+(?:completa|gaming|am5)|workstation)\b",
    re.IGNORECASE,
)
RE_BUNDLE_HINT = re.compile(r"\b(?:blocco|combo|kit\s+upgrade|bundle)\b", re.IGNORECASE)
RE_CASE_COOLER = re.compile(r"\b(?:case|cabinet|aio|dissipatore|phantom\s*spirit|peerless|360\s*mm|240\s*mm|scheda\s*madre|mobo)\b", re.IGNORECASE)
RE_FATTURA = re.compile(r"\b(?:fattura|fatture|scontrino|garanzia|ricevuta)\b", re.IGNORECASE)

# --- Pattern Prezzi ---
# Separatore migliaia solo punto/apostrofo/spazio (mai newline!) e lookbehind/lookahead per evitare % o MHz
RE_PRICE_AFTER_CUR = re.compile(
    r"(?:€|\beur\b|\beuro\b)[ \t]*([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{2,4}(?:[.,][0-9]{1,2})?)(?![0-9%])",
    re.IGNORECASE,
)
RE_PRICE_BEFORE_CUR = re.compile(
    r"(?<![0-9])([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{2,4}(?:[.,][0-9]{1,2})?)[ \t]*(?:€|\beur\b|\beuro\b)",
    re.IGNORECASE,
)
RE_PRICE_LABELED = re.compile(
    r"\b(?:prezzo|chiedo|richiesta|vendo\s+a|sceso\s+a|ribassato\s+a|a\s+soli|solo\s+pc\s+a)[ \t]*[:=]?[ \t]*([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{3,4}(?:[.,][0-9]{1,2})?)(?![0-9%])",
    re.IGNORECASE,
)
# Rileva esplicitamente ribassi o "solo pc" CON valuta esplicita (evita falsi match su "solo PC 7800X3D" / "solo PC 5070 Ti")
RE_PRICE_DROP_EXPLICIT = re.compile(
    r"(?:sceso\s+(?:da[^\n]{0,25})?\ba|ribassato\s+(?:da[^\n]{0,25})?\ba|solo\s+pc\s*(?:a\b|:)?)[ \t]*"
    r"(?:(?:€|\beur\b|\beuro\b)[ \t]*([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{3,4}(?:[.,][0-9]{1,2})?)(?![0-9a-zA-Z%])"
    r"|([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{3,4}(?:[.,][0-9]{1,2})?)[ \t]*(?:€|\beur\b|\beuro\b))",
    re.IGNORECASE,
)

# Finestra ampia (fino a 65 char) per evitare di confondere 16GB VRAM di modelli lunghi (es. PNY Epic-X RGB Triple Fan Plus OC 16GB) con 16GB RAM
RE_GPU_VRAM = re.compile(
    r"(?:(?:rtx\s*)?(?:5080|5070\s*ti|4080\s*(?:super|s)?|4070\s*ti\s*super)[^,\n]{0,65}?\b16\s*g(?:b)?\b|\b16\s*gb\s*(?:vram|gddr[67]|oc)\b)",
    re.IGNORECASE,
)

RE_FB_ITEM_ID = re.compile(r"facebook\.com/marketplace/item/(\d+)", re.IGNORECASE)


def canonicalize_url(url: str) -> str:
    """Normalizza URL Facebook Marketplace per evitare duplicati dovuti a slash o query ?ref=search."""
    clean = url.strip()
    m = RE_FB_ITEM_ID.search(clean)
    if m:
        return f"https://www.facebook.com/marketplace/item/{m.group(1)}"
    return clean


def make_stable_id(source_id: str, url_or_key: str) -> str:
    norm = canonicalize_url(url_or_key)
    digest = hashlib.sha1(f"{source_id}:{norm}".encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"{source_id}-{digest}"


def _parse_italian_number(raw: str) -> float | None:
    cleaned = raw.strip().replace("'", "").replace(" ", "")
    if "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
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


def extract_price(text: str, price_hint: float | None = None) -> float | None:
    if price_hint is not None and 70 <= price_hint <= 9500:
        return round(float(price_hint), 2)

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
        "sv": "Savona/Liguria",
        "ge": "Genova/Liguria",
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
    if gpu_excluded and not listing.is_manual:
        return None

    cpu = detect_cpu(full_text)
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
        has_32gb_ddr5 = bool(RE_DDR5.search(full_text) and RE_RAM_32.search(full_text))

        if (has_x3d and (has_mobo or has_bundle_words or RE_DDR5.search(full_text))) or (
            has_bundle_words and has_mobo and has_32gb_ddr5
        ):
            if listing.source_id == "toms_hw_valutazione" and price is None:
                return None
            category = "am5_bundle"
        elif (
            RE_DDR5.search(full_text)
            and RE_RAM_32.search(full_text)
            and not is_pc
            and not has_mobo
            and not cpu
        ):
            category = "ram_ddr5_32gb"
        elif (
            RE_SSD_2TB.search(full_text)
            and RE_NVME.search(full_text)
            and not RE_SATA_HDD.search(full_text)
            and not is_pc
            and not cpu
            and not has_mobo
        ):
            category = "ssd_2tb_pcie4"
        else:
            return None

    budget = rules["budget"]
    core_2tb = int(budget["reference_core_2tb"])
    thresholds = rules["thresholds"][category]
    scam_below = thresholds["scam_below"]
    hot_max = thresholds["hot_max"]
    watch_max = thresholds["watch_max"]

    # Fascia 2 (Milano / Basso Piemonte): soglie leggermente piu strette per PC completi non manuali
    if local_tier == 2 and not listing.is_manual:
        if category in ("pc_5070ti", "pc_5080"):
            watch_max = min(watch_max, 2550)
        elif category == "pc_4080super":
            watch_max = min(watch_max, 2050)

    reasons: list[str] = []
    warnings: list[str] = []
    verdict = ""
    score = 50
    target_hint = ""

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
        if category == "pc_5080":
            verdict = "HOT_5080"
            score = 94 if price <= hot_max else 84
            reasons.append(f"UNICORNO PC completo RTX 5080 ({price:.0f} € ≤ {watch_max} €)")
            target_hint = "Verifica subito: 5080 entro budget è un'occasione rarissima!"
        elif category == "gpu_5080":
            verdict = "HOT_5080"
            score = 90 if price <= hot_max else 80
            reasons.append(f"UNICORNO RTX 5080 singola ({price:.0f} € ≤ {watch_max} €)")
            target_hint = f"Con blocco AM5 usato (~650 €) → totale ~{int(price + 1150)} €"
        elif category == "pc_5070ti":
            if price <= hot_max:
                verdict = "HOT_5070TI"
                score = 88
                reasons.append(f"PC completo RTX 5070 Ti entro budget ({price:.0f} € ≤ {hot_max} €)")
                target_hint = f"Chiudi subito se ok al test (max {min(int(price), budget['net_pc_cap'])} €)"
            else:
                verdict = "WATCH_5070TI"
                score = 72
                reasons.append(f"PC RTX 5070 Ti trattabile ({price:.0f} €, margine -{int(price - 2400)} €)")
                target_hint = "Trattativa target: 2.300 – 2.415 €"
        elif category == "gpu_5070ti":
            if price <= hot_max:
                verdict = "HOT_5070TI"
                score = 86
                reasons.append(f"RTX 5070 Ti singola a prezzo ottimo ({price:.0f} € ≤ {hot_max} €)")
                target_hint = f"Con blocco AM5 usato (~650 €) → totale ~{int(price + 1150)} € (tutto nuovo ~{int(price + core_2tb)} €)"
            else:
                verdict = "WATCH_5070TI"
                score = 70
                reasons.append(f"RTX 5070 Ti singola in fascia utile per build ibrida ({price:.0f} €)")
                target_hint = "Conviene SOLO con blocco AM5 usato (target GPU ≤ 1.320 €)"
        elif category == "pc_4080super":
            verdict = "AFFARONE_4080S"
            score = 84 if price <= hot_max else 76
            reasons.append(f"Eccezione 4080 Super AFFARONE ({price:.0f} € ≤ {watch_max} €)")
            target_hint = "Target chiusura affarone: ≤ 2.050 €"
        elif category == "gpu_4080super":
            verdict = "AFFARONE_4080S"
            score = 82 if price <= hot_max else 74
            reasons.append(f"RTX 4080 Super singola AFFARONE ({price:.0f} € ≤ {watch_max} €)")
            target_hint = f"Con blocco AM5 usato (~650 €) → totale ~{int(price + 1150)} € (tutto nuovo ~{int(price + core_2tb)} €)"
        else:
            verdict = "HOT_HYBRID"
            score = 78 if price <= hot_max else 66
            label_map = {
                "am5_bundle": "Blocco AM5 per build ibrida",
                "ram_ddr5_32gb": "RAM 32GB DDR5-6000 sotto picco mercato (nuovo 523 €)",
                "ssd_2tb_pcie4": "SSD 2TB NVMe PCIe 4.0 a prezzo conveniente (nuovo 288 €)",
            }
            reasons.append(f"{label_map[category]} ({price:.0f} €)")
            target_hint = f"Target ibrido: ≤ {hot_max} €"

    # --- Bonus e penalita tecniche specifiche per VR sim-racing ---
    if local_tier == 1:
        score += 10
        reasons.append(f"Ritiro comodo (Fascia 1 SV/GE · BO): {location}")
    elif local_tier == 2:
        score += 6
        reasons.append(f"Ritiro possibile (Fascia 2 MI/Piemonte): {location}")

    if "9800X3D" in cpu:
        score += 8
        reasons.append("CPU top: Ryzen 7 9800X3D")
    elif "7800X3D" in cpu:
        score += 6
        reasons.append("CPU ideale VR/sim: Ryzen 7 7800X3D")
    elif category in ("pc_5080", "pc_5070ti", "pc_4080super") and cpu and "X3D" not in cpu:
        score -= 8
        warnings.append(f"CPU non-X3D ({cpu}): lasciare margine per eventuale upgrade X3D")

    if "2TB" in storage or "4TB" in storage:
        score += 4
        reasons.append(f"Storage adeguato ({storage})")
    elif category in ("pc_5080", "pc_5070ti", "pc_4080super") and "1TB" in storage:
        warnings.append("Solo 1TB SSD: calcolare 100–200 € per futura espansione")

    if "32GB" in ram or "64GB" in ram:
        score += 3
    elif category in ("pc_5080", "pc_5070ti", "pc_4080super") and "16GB" in ram:
        score -= 10
        warnings.append("Solo 16GB RAM: insufficiente per BeamNG/VR, serve upgrade")

    if RE_FATTURA.search(full_text):
        score += 4
        reasons.append("Menziona fattura/garanzia")

    if category == "ssd_2tb_pcie4" and RE_PCIE5_SSD.search(full_text):
        reasons.append("PCIe 5.0 a prezzo da PCIe 4.0!")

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
