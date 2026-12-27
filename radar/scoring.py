from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from radar.models import EvaluatedDeal, RawListing

# --- Pattern GPU ---
RE_5070TI = re.compile(r"\b(?:rtx\s*)?5070\s*ti\b", re.IGNORECASE)
RE_4080SUPER = re.compile(r"\b(?:rtx\s*)?4080\s*(?:super|s)\b", re.IGNORECASE)

# GPU escluse esplicitamente (ordine: prima i suffissi piu specifici)
EXCLUDED_GPU_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("RTX 4070 Ti Super", re.compile(r"\b(?:rtx\s*)?4070\s*ti\s*super\b", re.IGNORECASE)),
    ("RTX 4070 Ti", re.compile(r"\b(?:rtx\s*)?4070\s*ti\b", re.IGNORECASE)),
    ("RTX 4070 Super", re.compile(r"\b(?:rtx\s*)?4070\s*super\b", re.IGNORECASE)),
    ("RTX 4070", re.compile(r"\b(?:rtx\s*)?4070\b", re.IGNORECASE)),
    ("RTX 5070 12GB", re.compile(r"\b(?:rtx\s*)?5070\b(?!\s*ti\b)", re.IGNORECASE)),
    ("RTX 4080 liscia", re.compile(r"\b(?:rtx\s*)?4080\b(?!\s*(?:super|s)\b)", re.IGNORECASE)),
    ("RTX 5060", re.compile(r"\b(?:rtx\s*)?5060(?:\s*ti)?\b", re.IGNORECASE)),
    ("RTX 4060", re.compile(r"\b(?:rtx\s*)?4060(?:\s*ti)?\b", re.IGNORECASE)),
    ("RTX 30xx", re.compile(r"\b(?:rtx\s*)?30(?:60|70|80|90)(?:\s*ti)?\b", re.IGNORECASE)),
    ("AMD RX 9060/9070", re.compile(r"\b(?:rx\s*)?90(?:60|70)(?:\s*xt)?\b", re.IGNORECASE)),
    ("AMD RX 7xxx/6xxx", re.compile(r"\b(?:rx\s*)?[67](?:600|700|800|900|950)\s*(?:xt|xtx|gre)?\b", re.IGNORECASE)),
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
RE_RAM_SPEED = re.compile(r"\b(5600|6000|6200|6400)\s*(?:mhz|mt/s)?\b", re.IGNORECASE)
RE_RAM_CL = re.compile(r"\bcl\s*(28|30|32|34|36|38|40)\b", re.IGNORECASE)

RE_SSD_2TB = re.compile(r"\b(?:2\s*tb|2000\s*gb)\b", re.IGNORECASE)
RE_SSD_4TB = re.compile(r"\b(?:4\s*tb|4000\s*gb)\b", re.IGNORECASE)
RE_SSD_1TB = re.compile(r"\b(?:1\s*tb|1000\s*gb)\b", re.IGNORECASE)
RE_NVME = re.compile(
    r"\b(?:nvme|m\.?2|pcie\s*[45](?:\.0)?|gen\s*[45]|nm790|sn850x|sn770|sn580|kc3000|990\s*pro|980\s*pro|p3\s*plus|nv3|exceria|t500|fury\s*renegade)\b",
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

# --- Pattern Prezzi (gestisce 2.450 €, 2'450€, € 2.499,00, 1171.43€, 1350 euro, ecc.) ---
# Nota: separatore migliaia solo punto/apostrofo/spazio (mai newline!) e lookbehind per non spezzare sigle/MHz
RE_PRICE_AFTER_CUR = re.compile(
    r"(?:€|\beur\b|\beuro\b)[ \t]*([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{2,4}(?:[.,][0-9]{1,2})?)(?![0-9])",
    re.IGNORECASE,
)
RE_PRICE_BEFORE_CUR = re.compile(
    r"(?<![0-9])([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{2,4}(?:[.,][0-9]{1,2})?)[ \t]*(?:€|\beur\b|\beuro\b)",
    re.IGNORECASE,
)
RE_PRICE_LABELED = re.compile(
    r"\b(?:prezzo|chiedo|richiesta|vendo\s+a|sceso\s+a|a\s+soli|solo\s+pc\s+a)[ \t]*[:=]?[ \t]*([0-9]{1,2}[.' ][0-9]{3}(?:[.,][0-9]{1,2})?|[0-9]{3,4}(?:[.,][0-9]{1,2})?)(?![0-9])",
    re.IGNORECASE,
)


def make_stable_id(source_id: str, url_or_key: str) -> str:
    digest = hashlib.sha1(f"{source_id}:{url_or_key}".encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"{source_id}-{digest}"


def _parse_italian_number(raw: str) -> float | None:
    cleaned = raw.strip().replace("'", "").replace(" ", "")
    # Gestisce migliaia con punto (es. 2.450 o 2.450,90) vs decimali con punto (es. 2450.90)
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

    candidates: list[tuple[int, float]] = []
    for regex in (RE_PRICE_AFTER_CUR, RE_PRICE_BEFORE_CUR, RE_PRICE_LABELED):
        for match in regex.finditer(text):
            val = _parse_italian_number(match.group(1))
            if val is not None:
                candidates.append((match.start(), val))

    if not candidates:
        return None

    # Se il testo dice "sceso da 2.850 € a 2.650 €", prendiamo il prezzo piu basso ragionevole o l'ultimo aggiornato
    lowered = text.lower()
    if any(k in lowered for k in ("sceso da", "ribassato da", "prima ", "invece di", "solo pc")):
        return min(v for _, v in candidates)

    # Altrimenti filtra eventuali spedizioni piccole se esistono importi molto piu grandi
    max_val = max(v for _, v in candidates)
    main_vals = [v for _, v in candidates if v >= max_val * 0.35]
    if len(main_vals) == 1:
        return main_vals[0]
    # Se ci sono piu prezzi principali (es. ribasso nel testo), il minimo realistico e il migliore da valutare
    return min(main_vals)


def detect_gpu(text: str) -> tuple[str, str]:
    """Restituisce (target_gpu, excluded_gpu)."""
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


RE_GPU_VRAM = re.compile(
    r"(?:(?:rtx\s*)?(?:5070\s*ti|4080\s*(?:super|s)?|4070\s*ti\s*super)[^,\n]{0,25}?\b16\s*gb\b|\b16\s*gb\s*(?:vram|gddr[67]|oc)\b)",
    re.IGNORECASE,
)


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
        or re.search(r"\b(?:crucial|teamgroup|samsung|kingston|lexar|kioxia|sabrent|wd\s*black|wd\s*blue|g50)\b", text, re.IGNORECASE)
    ):
        return f"{cap} NVMe"
    return ""


def detect_psu(text: str) -> str:
    m = RE_PSU.search(text)
    if not m:
        return ""
    return m.group(0).upper()


def detect_location(text: str, location_hint: str, rules: dict[str, Any]) -> tuple[str, bool]:
    combined = f"{location_hint} {text}".lower()
    for city in rules.get("local_regions", []):
        if re.search(rf"\b{re.escape(city.lower())}\b", combined):
            display = location_hint or city.title()
            return display, True

    # Tag provincia tipico dei forum italiani: [BO], [BO+sped], [MI+ss], [GE]
    bracket_tags = re.findall(r"\[([^\]]{2,25})\]", text)
    local_tags = {t.lower() for t in rules.get("local_province_tags", [])}
    region_by_tag = {
        "bo": "Emilia-Romagna", "mo": "Emilia-Romagna", "fe": "Emilia-Romagna",
        "ra": "Emilia-Romagna", "re": "Emilia-Romagna", "pr": "Emilia-Romagna",
        "pc": "Emilia-Romagna", "fc": "Emilia-Romagna", "rn": "Emilia-Romagna",
        "mi": "Lombardia", "mb": "Lombardia", "pv": "Lombardia", "lo": "Lombardia",
        "bg": "Lombardia", "bs": "Lombardia",
        "sv": "Liguria", "ge": "Liguria", "im": "Liguria", "sp": "Liguria",
        "al": "Piemonte", "at": "Piemonte", "cn": "Piemonte", "to": "Piemonte",
    }
    for tag in bracket_tags:
        tokens = re.findall(r"[a-z]{2,}", tag.lower())
        for tok in tokens:
            if tok in local_tags:
                reg = region_by_tag.get(tok, "Zona ritiro")
                return f"{tok.upper()} ({reg})", True

    if location_hint:
        return location_hint, False
    if bracket_tags:
        return bracket_tags[0].strip(), False
    return "Italia / UE", False


def _is_excluded_text(text: str, rules: dict[str, Any]) -> str | None:
    lowered = f" {text.lower()} "
    for term in rules.get("exclude_terms", []):
        if term.lower() in lowered:
            return term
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
    """Applica i filtri rigidi (5070 Ti + 4080 Super affarone + ibrido AM5) e calcola score/verdetto."""
    full_text = f"{listing.title}\n{listing.body}".strip()
    now_iso = datetime.now(timezone.utc).isoformat()

    # Se e una pista manuale archiviata, la preserviamo nel tab archivio senza notificarla
    if listing.is_manual and listing.manual_status == "archiviato":
        gpu_ok, gpu_ex = detect_gpu(full_text)
        return EvaluatedDeal(
            id=listing.id,
            title=listing.title,
            url=listing.url,
            source=listing.source,
            source_id=listing.source_id,
            category="archived",
            verdict="ARCHIVED",
            score=0,
            price=extract_price(full_text, listing.price_hint),
            location=listing.location_hint or "Emilia-Romagna",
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

    # Controllo esclusioni rigide (salvo piste manuali attive)
    if not listing.is_manual:
        excluded_hit = _is_excluded_text(full_text, rules)
        if excluded_hit:
            return None

    gpu_target, gpu_excluded = detect_gpu(full_text)
    if gpu_excluded and not listing.is_manual:
        return None

    cpu = detect_cpu(full_text)
    ram = detect_ram(full_text)
    storage = detect_storage(full_text)
    psu = detect_psu(full_text)
    price = extract_price(full_text, listing.price_hint)
    location, is_local = detect_location(full_text, listing.location_hint, rules)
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
    if gpu_target == "RTX 5070 Ti 16GB":
        category = "pc_5070ti" if is_pc else "gpu_5070ti"
    elif gpu_target == "RTX 4080 Super 16GB":
        category = "pc_4080super" if is_pc else "gpu_4080super"
    else:
        # Nessuna GPU target -> controlla componenti utili per build ibrida AM5
        # Scarta subito se il titolo menziona esplicitamente AM4/DDR4 senza AM5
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
            # Nelle sezioni di valutazione usato (non vendita diretta) richiedi almeno un prezzo o una GPU target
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

    thresholds = rules["thresholds"][category]
    scam_below = thresholds["scam_below"]
    hot_max = thresholds["hot_max"]
    watch_max = thresholds["watch_max"]

    reasons: list[str] = []
    warnings: list[str] = []
    verdict = ""
    score = 50
    target_hint = ""

    # --- Valutazione prezzo vs soglie ---
    if price is None:
        if category in ("pc_5070ti", "gpu_5070ti", "am5_bundle") or listing.is_manual:
            verdict = "CHECK_NO_PRICE"
            score = 45
            warnings.append("Prezzo non rilevato automaticamente: apri l'annuncio")
        else:
            return None
    elif price < scam_below and not listing.is_manual:
        if category in ("pc_5070ti", "gpu_5070ti", "pc_4080super", "gpu_4080super"):
            verdict = "SUSPECT_SCAM"
            score = 15
            warnings.append(
                f"Prezzo anomalo ({price:.0f} € < soglia {scam_below} €): alto rischio truffa/esca — SOLO ritiro a mano, zero acconti"
            )
        else:
            # Nei thread componenti multi-oggetto un singolo pezzo puo costare sotto scam_below del blocco: evita falsi allarmi
            verdict = "CHECK_NO_PRICE"
            score = 52
            warnings.append(f"Prezzo parziale/singolo pezzo ({price:.0f} €): verifica se riferito all'intero blocco")
    elif price > watch_max and not listing.is_manual:
        # Fuori soglia -> scarta (per 4080 Super taglia tutto cio che non e affarone!)
        return None
    else:
        if category == "pc_5070ti":
            if price <= hot_max:
                verdict = "HOT_5070TI"
                score = 88
                reasons.append(f"PC completo RTX 5070 Ti entro budget ({price:.0f} € ≤ {hot_max} €)")
                target_hint = f"Chiudi subito se ok al test (max {min(int(price), 2415)} €)"
            else:
                verdict = "WATCH_5070TI"
                score = 72
                reasons.append(f"PC RTX 5070 Ti trattabile ({price:.0f} €, margine -{int(price - 2400)} €)")
                target_hint = "Trattativa target: 2.300 – 2.450 €"
        elif category == "gpu_5070ti":
            if price <= hot_max:
                verdict = "HOT_5070TI"
                score = 86
                reasons.append(f"RTX 5070 Ti singola a prezzo ottimo ({price:.0f} € ≤ {hot_max} €)")
                target_hint = f"Con Core AM5 ottimizzato → totale ~{int(price + 1109)}–{int(price + 1219)} €"
            else:
                verdict = "WATCH_5070TI"
                score = 70
                reasons.append(f"RTX 5070 Ti singola in fascia utile per build ibrida ({price:.0f} €)")
                target_hint = "Conviene con blocco AM5 usato (target GPU ≤ 1.320 €)"
        elif category == "pc_4080super":
            verdict = "AFFARONE_4080S"
            score = 84 if price <= hot_max else 76
            reasons.append(f"Eccezione 4080 Super AFFARONE ({price:.0f} € ≤ {watch_max} €)")
            target_hint = "Target chiusura affarone: ≤ 2.050 €"
        elif category == "gpu_4080super":
            verdict = "AFFARONE_4080S"
            score = 82 if price <= hot_max else 74
            reasons.append(f"RTX 4080 Super singola AFFARONE ({price:.0f} € ≤ {watch_max} €)")
            target_hint = f"Con Core AM5 nuovo 2TB → totale ~{int(price + 1219)} €"
        else:
            verdict = "HOT_HYBRID"
            score = 78 if price <= hot_max else 66
            label_map = {
                "am5_bundle": "Blocco AM5 per build ibrida",
                "ram_ddr5_32gb": "RAM 32GB DDR5-6000 sotto picco mercato",
                "ssd_2tb_pcie4": "SSD 2TB NVMe PCIe 4.0 a prezzo conveniente",
            }
            reasons.append(f"{label_map[category]} ({price:.0f} €)")
            target_hint = f"Target ibrido: ≤ {hot_max} €"

    # --- Bonus e penalita tecniche specifiche per VR sim-racing ---
    if is_local:
        score += 10
        reasons.append(f"Ritiro a mano fattibile: {location}")
    if "9800X3D" in cpu:
        score += 8
        reasons.append("CPU top: Ryzen 7 9800X3D")
    elif "7800X3D" in cpu:
        score += 6
        reasons.append("CPU ideale VR/sim: Ryzen 7 7800X3D")
    elif category in ("pc_5070ti", "pc_4080super") and cpu and "X3D" not in cpu:
        score -= 8
        warnings.append(f"CPU non-X3D ({cpu}): lasciare margine per eventuale upgrade X3D")

    if "2TB" in storage or "4TB" in storage:
        score += 4
        reasons.append(f"Storage adeguato ({storage})")
    elif category in ("pc_5070ti", "pc_4080super") and "1TB" in storage:
        warnings.append("Solo 1TB SSD: calcolare 100–200 € per futura espansione")

    if "32GB" in ram or "64GB" in ram:
        score += 3
    elif category in ("pc_5070ti", "pc_4080super") and "16GB" in ram:
        score -= 10
        warnings.append("Solo 16GB RAM: insufficiente per BeamNG/VR, serve upgrade")

    if RE_FATTURA.search(full_text):
        score += 4
        reasons.append("Menziona fattura/garanzia")

    if category == "ssd_2tb_pcie4" and RE_PCIE5_SSD.search(full_text):
        reasons.append("PCIe 5.0 a prezzo da PCIe 4.0!")

    # Limita score tra 0 e 100
    score = max(0, min(100, score))

    return EvaluatedDeal(
        id=listing.id,
        title=listing.title.strip(),
        url=listing.url.strip(),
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
