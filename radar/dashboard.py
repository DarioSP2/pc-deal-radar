from __future__ import annotations

import html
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
            and (d.source_id != "email_muse" or d.is_local)
        ]
        if not valid:
            return {"price": default_est, "is_live": False, "title": "Stima mercato dic 2026", "url": ""}
        best = min(valid, key=lambda x: x.price or 99999)
        return {"price": best.price, "is_live": True, "title": best.title, "url": best.url}

    best_5080 = _best_price("gpu_5080", 1800)
    best_5070ti = _best_price("gpu_5070ti", 1350)
    if best_5080["is_live"] and best_5080["price"] <= best_5070ti["price"]:
        best_5070ti = best_5080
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


def _fmt_eur(val: float | int | None) -> str:
    if val is None:
        return "N/D"
    if float(val).is_integer():
        return f"{int(val):,} €".replace(",", ".")
    return f"{val:,.2f} €".replace(",", "_").replace(".", ",").replace("_", ".")


def render_brief_markdown(payload: dict[str, Any]) -> str:
    """Genera un briefing Markdown compatto e completo, leggibile al volo da Antigravity Remote o app Gemini."""
    meta = payload.get("meta", {})
    budget = meta.get("budget", {})
    counts = meta.get("counts", {})
    deals = payload.get("deals", [])
    hybrid = payload.get("hybrid_tracker", {})
    health = payload.get("source_health", [])

    net_cap = budget.get("net_pc_cap", 2415)
    hard_cap = budget.get("hard_cap", 2500)
    adapter = budget.get("psvr2_adapter_cost", 85)
    gen_utc = meta.get("generated_at_utc", "")

    pc_cats = {"pc_5080", "pc_5070ti", "pc_4080super"}
    part_cats = {"gpu_5080", "gpu_5070ti", "gpu_4080super", "am5_bundle", "ram_ddr5_32gb", "ssd_2tb_pcie4"}

    active_pcs = [d for d in deals if d.get("verdict") != "ARCHIVED" and d.get("category") in pc_cats]
    active_parts = [d for d in deals if d.get("verdict") != "ARCHIVED" and d.get("category") in part_cats]
    archived = [d for d in deals if d.get("verdict") == "ARCHIVED"]

    active_pcs.sort(key=lambda d: (-int(d.get("score", 0)), d.get("effective_price") or d.get("price") or 99999))
    active_parts.sort(key=lambda d: (-int(d.get("score", 0)), d.get("price") or 99999))

    lines: list[str] = [
        "# PC Deal Radar — Live AI Brief",
        "",
        f"- **Aggiornato (UTC):** `{gen_utc}`",
        f"- **Budget:** target `{budget.get('target_min', 2200)} – {hard_cap} €` | **Cap netto solo PC:** `{net_cap} €` (riserva `{adapter} €` adattatore PSVR2 PC)",
        "- **Vincoli hardware:** solo NVIDIA (PSVR2 PC + DFR DX11); priorità **RTX 5080 / RTX 5070 Ti 16GB**; **RTX 4080 Super** solo se affarone (`≤ 2.450 €` trattabile / `≤ 2.050 €` affare PC / `≤ 1.050 €` GPU); AM5 X3D, 32GB DDR5, 2TB NVMe PCIe 4.0, 850W ATX 3.0/3.1.",
        "- **Zone ritiro:** Fascia 1 (`≤45 min`: Savona/Genova, Bologna/Modena/Ferrara) · Fascia 2 (`~1h`: Prato/Firenze Nord, Milano, Basso Piemonte).",
        f"- **Conteggi attivi:** `{len(active_pcs)}` PC completi · `{len(active_parts)}` GPU/componenti ibridi · `{counts.get('hot_5070ti', 0)}` HOT 5070 Ti/5080 · `{counts.get('watch_5070ti', 0)}` trattabili.",
        "",
        "## 1. PC Completi Attivi (ordinati per Score TCO)",
        "",
    ]

    if not active_pcs:
        lines.append("_Nessun PC completo attivo al momento._")
    else:
        lines.append("| # | Score | Verdetto | Prezzo | TCO | Delta vs Cap | Zona | Titolo |")
        lines.append("|---|---:|---|---:|---:|---:|---|---|")
        for idx, d in enumerate(active_pcs, 1):
            p = d.get("price")
            eff = d.get("effective_price") if d.get("effective_price") is not None else p
            delta = f"{int(eff - net_cap):+d} €" if eff is not None else "N/D"
            lines.append(
                f"| {idx} | {d.get('score', 0)}/100 | `{d.get('verdict')}` | {_fmt_eur(p)} | {_fmt_eur(eff)} | {delta} | {d.get('location', '')} | {d.get('title', '')} |"
            )
        lines.append("")
        for idx, d in enumerate(active_pcs, 1):
            specs = " · ".join(
                s for s in (d.get("gpu"), d.get("cpu"), d.get("ram"), d.get("storage"), d.get("psu")) if s and s != "—"
            )
            lines.append(f"### {idx}. {d.get('title', '')}")
            lines.append(
                f"- **Verdetto / Score:** `{d.get('verdict')}` · **{d.get('score', 0)}/100** · Stato: `{d.get('status', 'nuovo')}` · Fonte: {d.get('source', '')}"
            )
            lines.append(
                f"- **Prezzo:** {_fmt_eur(d.get('price'))} | **TCO stimato:** {_fmt_eur(d.get('effective_price'))} | **Zona:** {d.get('location', '')}"
            )
            if specs:
                lines.append(f"- **Specifiche:** {specs}")
            if d.get("target_price_hint"):
                lines.append(f"- **Target trattativa radar:** {d['target_price_hint']}")
            if d.get("warnings"):
                lines.append(f"- **Avvisi:** {'; '.join(d['warnings'])}")
            if d.get("notes"):
                lines.append(f"- **Note:** {d['notes']}")
            lines.append(f"- **Link:** {d.get('url', '')}")
            lines.append("")

    lines.extend(["## 2. GPU Singole & Componenti Ibridi Attivi", ""])
    if not active_parts:
        lines.append("_Nessuna GPU singola o componente ibrido attivo al momento._")
    else:
        lines.append("| Score | Verdetto | Categoria | Prezzo | Sconto | Fonte | Titolo | Link |")
        lines.append("|---:|---|---|---:|---:|---|---|---|")
        for d in active_parts:
            disc = f"-{d['discount_pct']}%" if d.get("discount_pct") is not None else "—"
            lines.append(
                f"| {d.get('score', 0)}/100 | `{d.get('verdict')}` | `{d.get('category')}` | {_fmt_eur(d.get('price'))} | {disc} | {d.get('source', '')} | {d.get('title', '')} | {d.get('url', '')} |"
            )
    lines.append("")

    lines.extend(["## 3. Calcolatore Ibrido Live (vs Cap netto 2.415 €)", ""])
    best_parts = hybrid.get("best_parts", {})
    if best_parts:
        parts_summary = []
        for key, lbl in (
            ("gpu_5070ti", "5070 Ti"),
            ("gpu_4080super", "4080S"),
            ("am5_bundle", "Blocco AM5"),
            ("ram_ddr5_32gb", "RAM 32GB"),
            ("ssd_2tb_pcie4", "SSD 2TB"),
        ):
            bp = best_parts.get(key, {})
            tag = "LIVE" if bp.get("is_live") else "stima"
            parts_summary.append(f"{lbl}: **{_fmt_eur(bp.get('price'))}** ({tag})")
        lines.append("- **Migliori componenti:** " + " · ".join(parts_summary))
    for sc in hybrid.get("scenarios", []):
        flag = "ENTRO CAP" if sc.get("under_cap") else "SOPRA CAP"
        lines.append(
            f"- **{sc.get('name', '')}:** **{_fmt_eur(sc.get('total'))}** (`{flag}`, risparmio `{_fmt_eur(sc.get('delta_vs_pcpp'))}` vs PCPartPicker)"
        )
    lines.append("")

    if archived:
        lines.extend(["## 4. Piste Archiviate / Scartate", ""])
        for d in archived:
            lines.append(f"- ~~{d.get('title', '')}~~ ({_fmt_eur(d.get('price'))}) — {d.get('notes') or 'Archiviato'}")
        lines.append("")

    lines.extend(["## 5. Stato Sorgenti", ""])
    for h in health:
        if h.get("status") == "skipped":
            continue
        lines.append(
            f"- **{h.get('name', '')}** (`{h.get('status', '')}`): {h.get('message', '')} (letti={h.get('fetched', 0)}, match={h.get('matched', 0)})"
        )
    lines.append("")
    return "\n".join(lines)


def render_brief_html(payload: dict[str, Any]) -> str:
    """Genera una pagina HTML 100% statica (ZERO JavaScript) leggibile da app Gemini, Antigravity Remote e browser."""
    md_text = render_brief_markdown(payload)
    meta = payload.get("meta", {})
    gen_utc = meta.get("generated_at_utc", "")
    deals = payload.get("deals", [])
    hybrid = payload.get("hybrid_tracker", {})
    budget = meta.get("budget", {})
    net_cap = budget.get("net_pc_cap", 2415)

    pc_cats = {"pc_5080", "pc_5070ti", "pc_4080super"}
    part_cats = {"gpu_5080", "gpu_5070ti", "gpu_4080super", "am5_bundle", "ram_ddr5_32gb", "ssd_2tb_pcie4"}
    active_pcs = sorted(
        [d for d in deals if d.get("verdict") != "ARCHIVED" and d.get("category") in pc_cats],
        key=lambda d: (-int(d.get("score", 0)), d.get("effective_price") or d.get("price") or 99999),
    )
    active_parts = sorted(
        [d for d in deals if d.get("verdict") != "ARCHIVED" and d.get("category") in part_cats],
        key=lambda d: (-int(d.get("score", 0)), d.get("price") or 99999),
    )

    def _safe_href(u: str) -> str:
        s = (u or "").strip()
        return html.escape(s, quote=True) if s.lower().startswith(("http://", "https://")) else "#"

    pc_rows = []
    for d in active_pcs:
        specs = " · ".join(
            s for s in (d.get("gpu"), d.get("cpu"), d.get("ram"), d.get("storage"), d.get("psu")) if s and s != "—"
        )
        eff = d.get("effective_price") if d.get("effective_price") is not None else d.get("price")
        delta = f"{int(eff - net_cap):+d} €" if eff is not None else "N/D"
        extra = " | ".join(
            p for p in [d.get("target_price_hint", ""), "; ".join(d.get("warnings", [])), d.get("notes", "")] if p
        )
        pc_rows.append(
            f"<tr>"
            f"<td><strong>{int(d.get('score', 0))}/100</strong><br><small>{html.escape(str(d.get('verdict', '')))}</small></td>"
            f"<td><strong>{html.escape(_fmt_eur(d.get('price')))}</strong><br><small>TCO {html.escape(_fmt_eur(eff))} ({html.escape(delta)})</small></td>"
            f"<td>{html.escape(str(d.get('location', '')))}<br><small>{html.escape(str(d.get('status', '')))}</small></td>"
            f"<td><a href=\"{_safe_href(str(d.get('url', '')))}\"><strong>{html.escape(str(d.get('title', '')))}</strong></a>"
            f"<br><small>{html.escape(specs)}</small>"
            f"{('<br><small>' + html.escape(extra) + '</small>') if extra else ''}</td>"
            f"</tr>"
        )

    part_rows = []
    for d in active_parts:
        disc = f"-{d['discount_pct']}%" if d.get("discount_pct") is not None else "—"
        part_rows.append(
            f"<tr>"
            f"<td><strong>{int(d.get('score', 0))}/100</strong><br><small>{html.escape(str(d.get('verdict', '')))}</small></td>"
            f"<td><strong>{html.escape(_fmt_eur(d.get('price')))}</strong><br><small>{html.escape(disc)}</small></td>"
            f"<td>{html.escape(str(d.get('source', '')))}</td>"
            f"<td><a href=\"{_safe_href(str(d.get('url', '')))}\">{html.escape(str(d.get('title', '')))}</a></td>"
            f"</tr>"
        )

    sc_items = "".join(
        f"<li><strong>{html.escape(str(sc.get('name', '')))}</strong>: "
        f"{html.escape(_fmt_eur(sc.get('total')))} "
        f"({'ENTRO CAP' if sc.get('under_cap') else 'SOPRA CAP'}, -{html.escape(_fmt_eur(sc.get('delta_vs_pcpp')))} vs PCPartPicker)</li>"
        for sc in hybrid.get("scenarios", [])
    )

    return f"""<!DOCTYPE html>
<html lang="it">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="robots" content="noindex, nofollow" />
  <title>PC Deal Radar — Brief AI Statico</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 20px; line-height: 1.5; }}
    .wrap {{ max-width: 1000px; margin: 0 auto; }}
    a {{ color: #38bdf8; }}
    .table-wrap {{ overflow-x: auto; -webkit-overflow-scrolling: touch; margin: 12px 0 24px; border-radius: 8px; }}
    table {{ width: 100%; border-collapse: collapse; margin: 0; background: #1e293b; border-radius: 8px; overflow: hidden; }}
    th, td {{ border-bottom: 1px solid #334155; padding: 10px; text-align: left; vertical-align: top; font-size: 0.9rem; }}
    th {{ background: #0b1220; color: #94a3b8; font-size: 0.8rem; text-transform: uppercase; }}
    small {{ color: #94a3b8; }}
    pre {{ background: #0b1220; border: 1px solid #334155; padding: 12px; border-radius: 8px; overflow-x: auto; white-space: pre-wrap; font-size: 0.82rem; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>PC Deal Radar — Brief AI Statico (Zero-JS)</h1>
    <p>Aggiornato (UTC): <strong>{html.escape(str(gen_utc))}</strong> · Cap netto solo PC: <strong>{html.escape(_fmt_eur(net_cap))}</strong> (tetto 2.500 € inclusi 85 € adattatore PSVR2) ·
      <a href="./">Dashboard interattiva</a> · <a href="./brief.md">Versione Markdown (.md)</a> · <a href="./data/deals.json">JSON grezzo</a>
    </p>

    <h2>1. PC Completi Attivi ({len(active_pcs)})</h2>
    <div class="table-wrap"><table>
      <thead><tr><th>Score</th><th>Prezzo / TCO</th><th>Zona</th><th>Annuncio, Specifiche &amp; Note</th></tr></thead>
      <tbody>{''.join(pc_rows) or '<tr><td colspan="4">Nessun PC attivo</td></tr>'}</tbody>
    </table></div>

    <h2>2. GPU Singole &amp; Componenti Ibridi ({len(active_parts)})</h2>
    <div class="table-wrap"><table>
      <thead><tr><th>Score</th><th>Prezzo</th><th>Fonte</th><th>Offerta</th></tr></thead>
      <tbody>{''.join(part_rows) or '<tr><td colspan="4">Nessun componente attivo</td></tr>'}</tbody>
    </table></div>

    <h2>3. Calcolatore Ibrido Live</h2>
    <ul>{sc_items}</ul>

    <h2>4. Testo Completo Markdown (per LLM)</h2>
    <pre>{html.escape(md_text)}</pre>
  </div>
</body>
</html>
"""


def export_dashboard_json(
    deals: list[EvaluatedDeal],
    health: list[SourceHealth],
    rules: dict[str, Any],
    output_path: Path,
    brief_dir: Path | None = None,
) -> dict[str, Any]:
    payload = build_dashboard_payload(deals, health, rules)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    target_brief_dir = brief_dir or (output_path.parent.parent if output_path.parent.name == "data" else output_path.parent)
    target_brief_dir.mkdir(parents=True, exist_ok=True)
    (target_brief_dir / "brief.md").write_text(render_brief_markdown(payload), encoding="utf-8")
    (target_brief_dir / "brief.html").write_text(render_brief_html(payload), encoding="utf-8")
    return payload
