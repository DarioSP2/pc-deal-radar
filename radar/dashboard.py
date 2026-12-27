from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from radar.models import EvaluatedDeal, SourceHealth

VERDICT_PRIORITY = {
    "HOT_5070TI": 0,
    "AFFARONE_4080S": 1,
    "WATCH_5070TI": 2,
    "HOT_HYBRID": 3,
    "CHECK_NO_PRICE": 4,
    "SUSPECT_SCAM": 5,
    "ARCHIVED": 9,
}


def compute_hybrid_tracker(deals: list[EvaluatedDeal], rules: dict[str, Any]) -> dict[str, Any]:
    budget = rules["budget"]
    core_2tb = budget["reference_core_2tb"]
    core_1tb = budget["reference_core_1tb"]

    def _best_price(category: str, default_est: float) -> dict[str, Any]:
        valid = [
            d
            for d in deals
            if d.category == category
            and d.verdict not in ("SUSPECT_SCAM", "ARCHIVED", "CHECK_NO_PRICE")
            and d.price is not None
        ]
        if not valid:
            return {"price": default_est, "is_live": False, "title": "Stima mercato dic 2026", "url": ""}
        best = min(valid, key=lambda x: x.price or 99999)
        return {"price": best.price, "is_live": True, "title": best.title, "url": best.url}

    best_5070ti = _best_price("gpu_5070ti", 1350)
    best_4080s = _best_price("gpu_4080super", 1050)
    best_bundle = _best_price("am5_bundle", 650)
    best_ram = _best_price("ram_ddr5_32gb", 523)
    best_ssd = _best_price("ssd_2tb_pcie4", 288)

    # Resto fisso (PSU 110 + Cooler 41 + Case 65 = 216) + SSD 2TB
    rest_with_2tb = 216 + best_ssd["price"]
    scenario_hybrid_5070ti = round(best_5070ti["price"] + best_bundle["price"] + rest_with_2tb, 2)
    scenario_core_new_5070ti_1tb = round(best_5070ti["price"] + core_1tb, 2)
    scenario_core_new_4080s_2tb = round(best_4080s["price"] + core_2tb, 2)

    return {
        "best_parts": {
            "gpu_5070ti": best_5070ti,
            "gpu_4080super": best_4080s,
            "am5_bundle": best_bundle,
            "ram_ddr5_32gb": best_ram,
            "ssd_2tb_pcie4": best_ssd,
        },
        "scenarios": [
            {
                "name": "Ibrido Puro: Blocco AM5 usato + Resto nuovo 2TB + 5070 Ti",
                "total": scenario_hybrid_5070ti,
                "under_cap": scenario_hybrid_5070ti <= budget["hard_cap"],
                "delta_vs_pcpp": round(budget["reference_pcpp_total"] - scenario_hybrid_5070ti, 2),
            },
            {
                "name": "Core AM5 nuovo (1TB provvisorio) + RTX 5070 Ti",
                "total": scenario_core_new_5070ti_1tb,
                "under_cap": scenario_core_new_5070ti_1tb <= budget["hard_cap"],
                "delta_vs_pcpp": round(budget["reference_pcpp_total"] - scenario_core_new_5070ti_1tb, 2),
            },
            {
                "name": "Core AM5 nuovo (2TB) + RTX 4080 Super (solo se affarone)",
                "total": scenario_core_new_4080s_2tb,
                "under_cap": scenario_core_new_4080s_2tb <= budget["hard_cap"],
                "delta_vs_pcpp": round(budget["reference_pcpp_total"] - scenario_core_new_4080s_2tb, 2),
            },
        ],
    }


def export_dashboard_json(
    deals: list[EvaluatedDeal],
    health: list[SourceHealth],
    rules: dict[str, Any],
    output_path: Path,
) -> dict[str, Any]:
    sorted_deals = sorted(
        deals,
        key=lambda d: (
            VERDICT_PRIORITY.get(d.verdict, 8),
            0 if d.is_local else 1,
            -d.score,
            d.price if d.price is not None else 99999,
        ),
    )

    active = [d for d in sorted_deals if d.verdict != "ARCHIVED"]
    payload = {
        "meta": {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "budget": rules["budget"],
            "thresholds": rules["thresholds"],
            "counts": {
                "active_total": len(active),
                "hot_5070ti": sum(1 for d in active if d.verdict == "HOT_5070TI"),
                "watch_5070ti": sum(1 for d in active if d.verdict == "WATCH_5070TI"),
                "affarone_4080s": sum(1 for d in active if d.verdict == "AFFARONE_4080S"),
                "hybrid": sum(1 for d in active if d.verdict == "HOT_HYBRID"),
                "local": sum(1 for d in active if d.is_local),
                "manual": sum(1 for d in active if d.is_manual),
                "suspect": sum(1 for d in active if d.verdict == "SUSPECT_SCAM"),
                "archived": sum(1 for d in sorted_deals if d.verdict == "ARCHIVED"),
            },
        },
        "hybrid_tracker": compute_hybrid_tracker(active, rules),
        "source_health": [h.to_dict() for h in health],
        "deals": [d.to_dict() for d in sorted_deals],
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload
