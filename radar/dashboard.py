from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from radar.models import EvaluatedDeal, SourceHealth

VERDICT_PRIORITY = {
    "HOT_5080": 0,
    "HOT_5070TI": 1,
    "AFFARONE_4080S": 2,
    "WATCH_5070TI": 3,
    "HOT_HYBRID": 4,
    "CHECK_NO_PRICE": 5,
    "SUSPECT_SCAM": 6,
    "ARCHIVED": 9,
}


def compute_hybrid_tracker(deals: list[EvaluatedDeal], rules: dict[str, Any]) -> dict[str, Any]:
    budget = rules["budget"]
    core_2tb = budget["reference_core_2tb"]
    core_1tb = budget["reference_core_1tb"]
    net_cap = budget["net_pc_cap"]  # 2.415 € (lascia 85 € per adattatore PSVR2 entro 2.500 €)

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
    # Core nuovo sfruttando l'eventuale miglior drop RAM live + SSD live (CPU 308 + Mobo 140 + Resto 216 = 664)
    core_with_live_ram = round(664 + best_ram["price"] + best_ssd["price"], 2)
    scenario_live_parts_5070ti = round(best_5070ti["price"] + core_with_live_ram, 2)
    scenario_core_new_4080s_2tb = round(best_4080s["price"] + min(core_2tb, core_with_live_ram), 2)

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
                "under_cap": scenario_hybrid_5070ti <= net_cap,
                "delta_vs_pcpp": round(budget["reference_pcpp_total"] - scenario_hybrid_5070ti, 2),
            },
            {
                "name": f"Core AM5 con miglior RAM ({best_ram['price']:.0f} €) + SSD 2TB + 5070 Ti",
                "total": scenario_live_parts_5070ti,
                "under_cap": scenario_live_parts_5070ti <= net_cap,
                "delta_vs_pcpp": round(budget["reference_pcpp_total"] - scenario_live_parts_5070ti, 2),
            },
            {
                "name": "Core AM5 ottimizzato (2TB) + RTX 4080 Super (solo se affarone)",
                "total": scenario_core_new_4080s_2tb,
                "under_cap": scenario_core_new_4080s_2tb <= net_cap,
                "delta_vs_pcpp": round(budget["reference_pcpp_total"] - scenario_core_new_4080s_2tb, 2),
            },
        ],
    }


def build_dashboard_payload(
    deals: list[EvaluatedDeal],
    health: list[SourceHealth],
    rules: dict[str, Any],
    generated_at_utc: str | None = None,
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
    return {
        "meta": {
            "generated_at_utc": generated_at_utc or datetime.now(timezone.utc).isoformat(),
            "budget": rules["budget"],
            "thresholds": rules["thresholds"],
            "counts": {
                "active_total": len(active),
                "hot_5070ti": sum(1 for d in active if d.verdict in ("HOT_5070TI", "HOT_5080")),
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


def export_dashboard_json(
    deals: list[EvaluatedDeal],
    health: list[SourceHealth],
    rules: dict[str, Any],
    output_path: Path,
) -> dict[str, Any]:
    payload = build_dashboard_payload(deals, health, rules)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload
