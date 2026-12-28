from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class RawListing:
    """Annuncio grezzo raccolto da un forum, feed RSS, email alert o comando Telegram."""

    id: str
    title: str
    url: str
    source: str
    source_id: str
    body: str = ""
    published_at: str = ""
    price_hint: float | None = None
    location_hint: str = ""
    is_manual: bool = False
    manual_status: str = ""
    manual_notes: str = ""


@dataclass
class EvaluatedDeal:
    """Annuncio valutato dal motore di scoring e pronto per Dashboard e Telegram."""

    id: str
    title: str
    url: str
    source: str
    source_id: str
    category: str          # pc_5070ti | gpu_5070ti | pc_4080super | gpu_4080super | am5_bundle | ram_ddr5_32gb | ssd_2tb_pcie4
    verdict: str           # HOT_5070TI | WATCH_5070TI | AFFARONE_4080S | HOT_HYBRID | SUSPECT_SCAM | CHECK_NO_PRICE | ARCHIVED
    score: int             # 0..100
    price: float | None
    location: str
    is_local: bool
    gpu: str
    cpu: str
    ram: str
    storage: str
    psu: str
    effective_price: float | None = None  # TCO per PC completi (prezzo + 150€ 1TB + 150€ non-X3D + 250€ 16GB)
    discount_pct: int | None = None       # Sconto % vs baseline nuovo (per componenti ibridi / GPU)
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    target_price_hint: str = ""
    published_at: str = ""
    first_seen_at: str = ""
    is_manual: bool = False
    status: str = "nuovo"  # nuovo | trattativa | contattato | archiviato
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SourceHealth:
    """Stato di salute di una sorgente nell'ultimo scan."""

    source_id: str
    name: str
    status: str            # ok | skipped | error
    fetched: int = 0
    matched: int = 0
    message: str = ""
    checked_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
