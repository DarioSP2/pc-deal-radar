from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from radar.collectors.email_hub import _find_drafts_folder, parse_alert_email
from radar.collectors.hwupgrade import parse_hwupgrade_forum_html
from radar.collectors.rss_forum import parse_rss_xml
from radar.collectors.telegram_channel import parse_telegram_channel_html
from radar.dashboard import build_dashboard_payload, render_brief_html, render_brief_markdown
from radar.models import EvaluatedDeal, RawListing, SourceHealth
from radar.runner import _prune_old_deals, _semantic_snapshot, apply_dashboard_action, deduplicate_deals
from radar.scoring import canonicalize_url, evaluate_listing, extract_price
from radar.telegram_bot import parse_manual_entry_from_text, send_new_deal_alerts, split_pasted_entries

ROOT = Path(__file__).resolve().parent.parent
RULES = json.loads((ROOT / "config" / "rules.json").read_text(encoding="utf-8"))
SOURCES = json.loads((ROOT / "config" / "sources.json").read_text(encoding="utf-8"))


class TestPriceExtraction(unittest.TestCase):
    def test_italian_currency_formats(self) -> None:
        self.assertEqual(extract_price("Vendo PC 7800X3D + 5070 Ti a 2.450 €"), 2450.0)
        self.assertEqual(extract_price("Prezzo: 2'499€ trattabili"), 2499.0)
        self.assertEqual(extract_price("€ 1.299,90 spedizione inclusa"), 1299.9)
        self.assertEqual(extract_price("Sceso da 2.850 € a 2.650 €"), 2650.0)
        # Formato EN/Keepa (virgola migliaia + punto decimali)
        self.assertEqual(extract_price("✜ Avviso prezzo € 1,249.99: ZOTAC GAMING GeForce RTX 5070 Ti SOLID SFF"), 1249.99)
        self.assertEqual(extract_price("Prezzo sceso a 1,249.99 € su Amazon.it"), 1249.99)
        self.assertEqual(extract_price("EUR 1,249 spedizione inclusa"), 1249.0)
        self.assertEqual(extract_price("Prezzo: 1171.43€"), 1171.43)
        self.assertIsNone(extract_price("Ryzen 7 7800X3D 32GB DDR5-6000 850W"))

    def test_price_edge_cases_from_review(self) -> None:
        # "prima mano" NON deve far scegliere +300 € del monitor come prezzo del PC!
        self.assertEqual(
            extract_price("Prima mano, PC 7800X3D + 5070 Ti a 2.450 €, volendo monitor +300 €"),
            2450.0,
        )
        # "vendo a 100% funzionante" NON deve estrarre 100 €!
        self.assertIsNone(extract_price("Scheda perfetta, vendo a 100% funzionante"))
        # PC completo vs solo GPU -> tiene il prezzo principale (primo >= 50% del max)
        self.assertEqual(
            extract_price("PC completo 2.450 €, solo GPU 1.250 €"),
            2450.0,
        )
        # Bug #1 v2: "solo PC 7800X3D" / "solo PC: 5070 Ti" NON devono estrarre 7800 o 5070 come prezzo!
        self.assertEqual(extract_price("Vendo solo PC 7800X3D + RTX 5070 Ti a 2.380 €"), 2380.0)
        self.assertEqual(extract_price("Vendo solo PC: 5070 Ti + 7800X3D a 2.350 €"), 2350.0)
        self.assertEqual(extract_price("Con monitor 2.649 €, solo PC 2.299 €"), 2299.0)


class TestScoringRules(unittest.TestCase):
    def _make(self, title: str, body: str = "", price_hint: float | None = None) -> RawListing:
        return RawListing(
            id="test-1",
            title=title,
            url="https://example.com/item/1",
            source="Test",
            source_id="test",
            body=body,
            price_hint=price_hint,
        )

    def test_hot_5070ti_pc_local_two_tiers(self) -> None:
        item = self._make(
            "[BO] Vendo PC Gaming 9800X3D + RTX 5070 Ti 16GB + 32GB DDR5 + 2TB NVMe",
            "Fattura Amazon 2025, alimentatore 850W ATX 3.1, chiedo 2.380 € ritiro a mano Bologna",
        )
        res = evaluate_listing(item, RULES)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res.category, "pc_5070ti")
        self.assertEqual(res.verdict, "HOT_5070TI")
        self.assertTrue(res.is_local)
        self.assertGreaterEqual(res.score, 92)
        self.assertEqual(res.effective_price, 2380.0)

        # Fascia 1 (Genova/Savona/Bologna) accetta trattabile fino a 2.800 €
        ge_high = self._make("[GE] PC Gaming 7800X3D + RTX 5070 Ti 16GB", "2.700 € Genova")
        self.assertIsNotNone(evaluate_listing(ge_high, RULES))

        # Fascia 2 (Milano/Basso Piemonte) scarta annunci cari > 2.550 €, ma accetta grandi affari <= 2.550 €
        mi_high = self._make("[MI] PC Gaming 7800X3D + RTX 5070 Ti 16GB", "2.700 € Milano")
        self.assertIsNone(evaluate_listing(mi_high, RULES))
        mi_good = self._make("[MI] PC Gaming 7800X3D + RTX 5070 Ti 16GB", "2.450 € Milano")
        res_mi = evaluate_listing(mi_good, RULES)
        self.assertIsNotNone(res_mi)
        assert res_mi is not None
        self.assertTrue(res_mi.is_local)

    def test_rtx_5080_unicorn_supported(self) -> None:
        unicorn = self._make("PC Gaming 9800X3D + RTX 5080 16GB + 32GB DDR5", "Bologna 2.480 €")
        res = evaluate_listing(unicorn, RULES)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res.category, "pc_5080")
        self.assertEqual(res.verdict, "HOT_5080")

    def test_watch_5070ti_negotiable(self) -> None:
        item = self._make("PC Gaming 7800X3D + RTX 5070 Ti 16GB 32GB CL38", "Bologna 2.650 €")
        res = evaluate_listing(item, RULES)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res.verdict, "WATCH_5070TI")

    def test_5070ti_scam_flagged(self) -> None:
        item = self._make("PC completo 9800X3D RTX 5070 Ti 2TB", "Spedisco subito a 1.150 €")
        res = evaluate_listing(item, RULES)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res.verdict, "SUSPECT_SCAM")

    def test_4080_super_affarone_only(self) -> None:
        good = self._make("PC Gaming 7800X3D + RTX 4080 Super 16GB + 32GB DDR5", "Modena 2.050 €")
        res_good = evaluate_listing(good, RULES)
        self.assertIsNotNone(res_good)
        assert res_good is not None
        self.assertEqual(res_good.verdict, "AFFARONE_4080S")

        # 4080 Super trattabile entro watch_max (2.450 €) ora passa; oltre 2.450 € viene scartata
        negotiable = self._make("PC Gaming 7800X3D + RTX 4080 Super 16GB + 32GB DDR5", "Bologna 2.380 €")
        res_neg = evaluate_listing(negotiable, RULES)
        self.assertIsNotNone(res_neg)
        assert res_neg is not None
        self.assertEqual(res_neg.verdict, "AFFARONE_4080S")

        too_high = self._make("PC Gaming 7800X3D + RTX 4080 Super 16GB + 32GB DDR5", "Bologna 2.550 €")
        self.assertIsNone(evaluate_listing(too_high, RULES))

        gpu_ok = self._make("Vendo Gigabyte RTX 4080 Super 16GB", "990 € con fattura")
        res_g = evaluate_listing(gpu_ok, RULES)
        self.assertIsNotNone(res_g)
        assert res_g is not None
        self.assertEqual(res_g.verdict, "AFFARONE_4080S")
        self.assertIn("2140", res_g.target_price_hint)  # 990 + 1150 blocco AM5 usato

        gpu_high = self._make("Vendo Gigabyte RTX 4080 Super 16GB", "1.220 €")
        self.assertIsNone(evaluate_listing(gpu_high, RULES))

    def test_tco_ranking_pcie5_psu_fix_and_dynamic_targets(self) -> None:
        # Prato (2600€ TCO, 2TB, 32GB, 7800X3D + PSU PCIE5) deve stare davanti a Bologna (2800€ TCO) e Crevalcore (2950€ TCO + RAM N/D)!
        prato = evaluate_listing(
            self._make(
                "PC Prato 7800X3D + MSI RTX 5070 Ti Shadow 3X OC",
                "ASUS ROG STRIX B850-F, 32 GB DDR5 6000, MSI MPG A850G PCIE5 850W, Kingston FURY Renegade PCIe 4.0 NVMe 2 TB, Prato 2.600 €",
            ),
            RULES,
        )
        bologna = evaluate_listing(
            self._make(
                "PC Bologna 7800X3D + PNY RTX 5070 Ti 16GB",
                "32 GB DDR5 6000 CL38, 1 TB TeamGroup G50, Corsair RM850e, fattura 2025, Bologna 2.650 €",
            ),
            RULES,
        )
        crevalcore = evaluate_listing(
            self._make(
                "PC Crevalcore 9800X3D + Zotac RTX 5070 Ti 16GB",
                "RAM 6400 CL30, 1 TB Crucial, MSI 850W Gold, Crevalcore 2.800 €",
            ),
            RULES,
        )
        maranello = evaluate_listing(
            self._make(
                "PC Maranello Ryzen 7 7700 + RTX 5070 Ti 16GB",
                "2 TB SSD, fatture 2025, Maranello Modena 2.499 €",
            ),
            RULES,
        )
        unicorn = evaluate_listing(
            self._make(
                "PC Bologna 9800X3D + RTX 5070 Ti 16GB + 32GB DDR5 + 2TB NVMe",
                "Fattura 2026, Bologna 2.200 €",
            ),
            RULES,
        )
        assert prato and bologna and crevalcore and maranello and unicorn
        # Bug PCIe 5.0: MSI MPG A850G PCIE5 NON deve etichettare l'SSD come PCIe 5.0!
        self.assertEqual(prato.storage, "2TB NVMe")
        # TCO esatti
        self.assertEqual(prato.effective_price, 2600.0)
        self.assertEqual(bologna.effective_price, 2800.0)
        self.assertEqual(crevalcore.effective_price, 2950.0)
        self.assertEqual(maranello.effective_price, 2699.0)
        # Classifica coerente: Prato > Bologna > Maranello > Crevalcore (tutti trattabili <= 87, unicorno >= 95)
        self.assertGreater(prato.score, bologna.score)
        self.assertGreater(bologna.score, maranello.score)
        self.assertGreater(maranello.score, crevalcore.score)
        self.assertLessEqual(prato.score, 87)
        self.assertGreaterEqual(unicorn.score, 95)
        # Target dinamico su Maranello (non-X3D) deve stare <= 2.250 €
        self.assertIn("2.250", maranello.target_price_hint)

        # Sconto % e calibrazione sulle soglie hot_max/watch_max:
        # 5070 Ti sotto hot_max (1249.99 € <= 1280 €) deve battere nettamente una RAM CL36 sopra hot_max (313.78 € > 260 €)!
        crucial = evaluate_listing(
            self._make("Crucial Pro RAM DDR5 32GB (2x16GB) 6000MHz CL36", "313.78 €"),
            RULES,
        )
        zotac = evaluate_listing(
            self._make("ZOTAC GAMING GeForce RTX 5070 Ti SOLID SFF (Amazon Usato)", "1,249.99 €"),
            RULES,
        )
        assert crucial and zotac
        self.assertEqual(crucial.discount_pct, 40)
        self.assertGreaterEqual(zotac.score, 82)
        self.assertGreater(zotac.score, crucial.score + 8)

    def test_excluded_gpus_and_junk(self) -> None:
        rejected_cases = [
            self._make("PC 7800X3D + RTX 4070 Ti Super 16GB", "Bologna 1.950 €"),
            self._make("PC 7800X3D + RTX 5070 12GB", "Bologna 2.100 €"),
            self._make("PC 7800X3D + RTX 4080 16GB", "Bologna 2.100 €"),
            self._make("PC 7800X3D + RX 9070 XT 16GB", "Bologna 2.000 €"),
            self._make("PC 7800X3D + RX 7800 XT 16GB", "Bologna 1.900 €"),
            self._make("Notebook MSI RTX 5070 Ti 16GB", "2.200 €"),
            self._make("PC ITX Custom Loop 7800X3D RTX 5070 Ti", "2.300 €"),
            self._make("RTX 5070 Ti solo scatola originale", "1.200 €"),
            self._make("[Cerco] RTX 5070 Ti Bologna", "Budget 1.250 €"),
            self._make("Cerco PC RTX 5070 Ti", "Budget 2.200 €"),
            self._make("RTX 5070 Ti guasta per ricambi", "1.100 €"),
        ]
        for case in rejected_cases:
            self.assertIsNone(evaluate_listing(case, RULES), f"Doveva essere scartato: {case.title}")

    def test_no_false_rejections_from_review_bugs(self) -> None:
        # 1. "da testare", "non cerco scambi", "chiudere a mano", "nessun guasto", "Grottaferrata" NON devono scartare!
        good_seller = self._make(
            "PC Gaming 7800X3D + RTX 5070 Ti 16GB 32GB DDR5",
            "Disponibile da testare a casa mia a Bologna, nessun guasto, non cerco scambi, disponibile a chiudere a mano a 2.380 €",
        )
        res = evaluate_listing(good_seller, RULES)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res.verdict, "HOT_5070TI")

        # 2. Blocco AM5 con Ryzen 7 7800 X3D (con spazio) o Ryzen 7 7700 o DDR5 6800 NON deve scattare su AMD RX 7xxx/6xxx!
        am5_space = self._make(
            "Blocco AM5 Ryzen 7 7800 X3D + B650 + 32GB DDR5 6800",
            "620 € ritiro Savona",
        )
        res_am5 = evaluate_listing(am5_space, RULES)
        self.assertIsNotNone(res_am5)
        assert res_am5 is not None
        self.assertEqual(res_am5.category, "am5_bundle")

        am5_7700 = self._make(
            "Blocco AM5 Ryzen 7 7700 + MSI B650 + 32GB DDR5 6000",
            "540 €",
        )
        self.assertIsNotNone(evaluate_listing(am5_7700, RULES))

        # 3. Nome GPU lungo con 16GB a 34+ char da "5070 Ti" NON deve triggerare "Solo 16GB RAM"!
        long_gpu = self._make(
            "PC 9800X3D + PNY GeForce RTX 5070 Ti Epic-X RGB Triple Fan Plus OC 16GB",
            "RAM 6400 CL30, 2 TB NVMe, Bologna 2.420 €",
        )
        res_lg = evaluate_listing(long_gpu, RULES)
        self.assertIsNotNone(res_lg)
        assert res_lg is not None
        self.assertNotIn("16GB", res_lg.ram)
        self.assertFalse(any("16GB RAM" in w for w in res_lg.warnings))

    def test_hybrid_am5_components(self) -> None:
        bundle = self._make("[MO] Blocco AM5 Ryzen 7 7800X3D + MSI B650 + 32GB DDR5 6000", "570 €")
        res_b = evaluate_listing(bundle, RULES)
        self.assertIsNotNone(res_b)
        assert res_b is not None
        self.assertEqual(res_b.category, "am5_bundle")
        self.assertEqual(res_b.verdict, "HOT_HYBRID")

        ram = self._make("Corsair Vengeance 32GB (2x16GB) DDR5 6000 CL36 EXPO", "235 €")
        res_r = evaluate_listing(ram, RULES)
        self.assertIsNotNone(res_r)
        assert res_r is not None
        self.assertEqual(res_r.category, "ram_ddr5_32gb")

        ssd = self._make("Lexar NM790 2TB NVMe PCIe 4.0 M.2", "185 €")
        res_s = evaluate_listing(ssd, RULES)
        self.assertIsNotNone(res_s)
        assert res_s is not None
        self.assertEqual(res_s.category, "ssd_2tb_pcie4")

        ssd_over = self._make("Lexar NM1090 PRO 2TB NVMe PCIe 5.0", "479,99 €")
        self.assertIsNone(evaluate_listing(ssd_over, RULES))

        # SSD 512GB / 1TB suggeriti da eBay dentro un'email con oggetto "2tb nvme" NON devono passare come 2TB!
        ebay_512 = self._make("SSD Lexar NM790 512 GB M.2 NVMe", "2tb nvme (nm790,sn850x) 143.99 €")
        ebay_1tb = self._make("Lexar EQ790 1TB SSD M 2 2280", "2tb nvme (nm790,sn850x) 199.10 €")
        self.assertIsNone(evaluate_listing(ebay_512, RULES))
        self.assertIsNone(evaluate_listing(ebay_1tb, RULES))

        # eBay URL tracking strip
        self.assertEqual(
            canonicalize_url("https://www.ebay.it/itm/960356891880?mkevt=1&trkId=abc&recoPos=1"),
            "https://www.ebay.it/itm/960356891880",
        )

        am4_sig = self._make("Valutazione build AM4", "Vorrei passare a Ryzen 7 7800X3D + 64GB DDR5 6000")
        self.assertIsNone(evaluate_listing(am4_sig, RULES))


class TestCollectorsDedupAndBot(unittest.TestCase):
    def test_email_hub_subito_utm_tables_and_muse(self) -> None:
        known = SOURCES["email_hub"]["known_sender_domains"]
        # Subito con ?utm_source=... e prezzo nel <div> successivo (struttura a card/tabella reale!)
        html_mail = """
        <html><body><table>
          <tr><td>
            <div><a href="https://www.subito.it/informatica/pc-gaming-5070-ti-bologna-12345.htm?utm_source=alert">PC Gaming 7800X3D RTX 5070 Ti 16GB 32GB</a></div>
            <div>2.390 € - Bologna</div>
          </td></tr>
          <tr><td>
            <div><a href="https://www.subito.it/informatica/notebook-gaming-99999.htm?utm_source=alert">Notebook Gaming RTX 5070 Ti</a></div>
            <div>1.999 €</div>
          </td></tr>
        </table></body></html>
        """
        items = parse_alert_email("Nuovi annunci per 5070 ti", "alert@subito.it", "", html_mail, "2026-12-27", known)
        self.assertEqual(len(items), 2)
        evaluated = [e for e in (evaluate_listing(i, RULES) for i in items) if e is not None]
        self.assertEqual(len(evaluated), 1)
        self.assertEqual(evaluated[0].verdict, "HOT_5070TI")
        self.assertEqual(evaluated[0].price, 2390.0)

        # Bug #2 v2: card email con link immagine <a href=X><img/></a> prima del link titolo <a href=X>Titolo</a>
        thumb_html = """
        <html><body><table><tr>
          <td><a href="https://www.subito.it/informatica/pc-5070ti-bo-555.htm"><img src="thumb.jpg"/></a><div>Bologna (BO)</div></td>
          <td><div><a href="https://www.subito.it/informatica/pc-5070ti-bo-555.htm">PC Gaming 7800X3D + RTX 5070 Ti 16GB 32GB</a></div><div>2.380 €</div></td>
        </tr></table></body></html>
        """
        thumb_items = parse_alert_email("Nuovi annunci 5070 ti", "alert@subito.it", "", thumb_html, "2026-12-28", known)
        self.assertEqual(len(thumb_items), 1)
        ev_thumb = evaluate_listing(thumb_items[0], RULES)
        self.assertIsNotNone(ev_thumb)
        assert ev_thumb is not None
        self.assertEqual(ev_thumb.price, 2380.0)
        self.assertEqual(ev_thumb.verdict, "HOT_5070TI")

        # Muse single-item plain-text draft: titolo normalizzato in "PC Città — Specs"
        draft_txt = "- PC GAMING HIGH-END – Ryzen 7 7800X3D | RTX 5070 Ti | 2650 € | Bologna | https://www.facebook.com/marketplace/item/1156867690443405/?ref=search"
        draft_items = parse_alert_email("Muse Marketplace", "draft@muse.ai", draft_txt, "", "2026-12-28", known, from_drafts=True)
        self.assertEqual(len(draft_items), 1)
        self.assertEqual(draft_items[0].title, "PC Bologna — Ryzen 7 7800X3D + RTX 5070 Ti")
        self.assertEqual(draft_items[0].location_hint, "Bologna")
        self.assertEqual(draft_items[0].url, "https://www.facebook.com/marketplace/item/1156867690443405")

        # Rilevamento cartella Bozze Gmail IT/EN
        self.assertEqual(_find_drafts_folder([b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Bozze"']), "[Gmail]/Bozze")
        self.assertEqual(_find_drafts_folder([b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"']), "[Gmail]/Drafts")

    def test_keepa_single_clean_deal_no_token_leak_and_subito_utm_canonical(self) -> None:
        known = SOURCES["email_hub"]["known_sender_domains"]
        keepa_html = """
        <html><body>
          <p>Buone notizie! Il prezzo Usato per "ZOTAC GAMING GeForce RTX 5070 Ti SOLID SFF" su Amazon.it è sceso a € 1,249.99 (Nuovo: € 1,649.00).</p>
          <a href="https://dyn-2.keepa.com/r/?domain=8&amp;asin=B0F4359C6F&amp;source=mail&amp;path=USED">ZOTAC GAMING GeForce RTX 5070 Ti SOLID SFF</a>
          <a href="https://dyn-2.keepa.com/user/deleteTracking?asin=B0F4359C6F&amp;token=SECRET123&amp;l=it&amp;sig=SIG999">Interrompi Monitoraggio</a>
          <a href="https://keepa.com/product/8-B0F4359C6F">Grafico Keepa</a>
          <a href="https://keepa.com/product/8-B0F4359C6F/track">Aggiorna Monitoraggio</a>
          <a href="https://keepa.com/manage">I Tuoi Monitoraggi Prezzi</a>
          <a href="https://keepa.com/channels">Impostazioni Notifiche</a>
          <a href="https://keepa.com">Keepa</a>
        </body></html>
        """
        items = parse_alert_email(
            "✜ Avviso prezzo € 1,249.99: ZOTAC GAMING GeForce RTX 5070 Ti SOLID SFF",
            "alerts@keepa.com",
            "",
            keepa_html,
            "Mon, 28 Dec 2026 08:16:15 +0000",
            known,
        )
        # Deve generare ESATTAMENTE 1 annuncio pulito con link diretto Amazon (mai deleteTracking/token!)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://www.amazon.it/dp/B0F4359C6F?aod=1")
        self.assertNotIn("token=", items[0].url)
        self.assertNotIn("deleteTracking", items[0].url)
        self.assertIn("Amazon Usato", items[0].title)
        ev = evaluate_listing(items[0], RULES)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.category, "gpu_5070ti")
        self.assertEqual(ev.verdict, "HOT_5070TI")
        self.assertEqual(ev.price, 1249.99)
        self.assertEqual(ev.discount_pct, 22)

        # Subito URL con utm_content giornaliero deve canonicalizzarsi allo stesso URL pulito
        u1 = canonicalize_url("https://www.subito.it/annunci-italia/vendita/elettronica/?kxconfid=abc&order=datedesc&ps=1000&q=5070+ti&utm_content=20261228&utm_source=knocker")
        u2 = canonicalize_url("https://www.subito.it/annunci-italia/vendita/elettronica/?kxconfid=xyz&order=datedesc&ps=1000&q=5070+ti&utm_content=20261229&utm_source=knocker")
        self.assertEqual(u1, u2)
        self.assertIn("q=5070+ti", u1)

        # Promemoria vuoto Subito ("ha 3 nuovi annunci per te" senza link .htm) -> scartato (ora gestito da Muse)
        empty_subito = parse_alert_email(
            "5070 Ti in Tutta Italia ha 3 nuovi annunci per te",
            "noreply@subito.it",
            "Ciao, ci sono 3 nuovi risultati per la ricerca che hai salvato. https://www.subito.it/annunci-italia/vendita/elettronica/?q=5070+ti",
            "",
            "Mon, 28 Dec 2026 06:01:38 +0000",
            known,
        )
        self.assertEqual(empty_subito, [])

        # Bozza "PC-Radar Subito" creata da Meta Muse (anche con preambolo e 1 solo annuncio) -> etichetta Subito.it (via Muse) + titolo uniforme
        muse_subito = parse_alert_email(
            "PC-Radar Subito",
            "draft@muse.ai",
            "Trovato 1 annuncio:\n- PC GAMING 5070 Ti | 7800X3D / RTX 5070 Ti / 32GB / 2TB | 2380 € | Bologna (BO) | https://www.subito.it/informatica/pc-5070ti-bologna-12345.htm",
            "",
            "Mon, 28 Dec 2026 11:03:00 +0000",
            known,
            from_drafts=True,
        )
        self.assertEqual(len(muse_subito), 1)
        self.assertEqual(muse_subito[0].source, "Subito.it (via Muse)")
        self.assertEqual(muse_subito[0].source_id, "email_subito")
        self.assertEqual(muse_subito[0].title, "PC Bologna (BO) — 7800X3D + RTX 5070 Ti + 32GB + 2TB")
        self.assertEqual(muse_subito[0].location_hint, "Bologna (BO)")
        self.assertNotIn("Trovato 1 annuncio", muse_subito[0].title)

        # Notifica chat Subito con link assistenza.subito.it / Phishing -> ignorata
        chat_subito = parse_alert_email(
            "Hai ricevuto un nuovo messaggio per PC GAMING 5070 Ti",
            "noreply@subito.it",
            "",
            '<a href="https://www.subito.it/vi/659940202.htm">Vai all\'annuncio</a><a href="https://assistenza.subito.it/hc/it/articles/360001165525-Phishing">Scopri di più</a>',
            "Mon, 28 Dec 2026 12:33:40 +0000",
            known,
        )
        self.assertEqual(chat_subito, [])

    def test_static_ai_brief_markdown_and_zero_js_html(self) -> None:
        deal = evaluate_listing(
            RawListing(
                id="lead-prato",
                title="PC Prato 7800X3D + MSI RTX 5070 Ti",
                url="https://www.subito.it/informatica/pc-5070ti-prato-123.htm",
                source="Subito.it (Manuale)",
                source_id="manual",
                body="32GB DDR5 6000, 2TB NVMe, 850W, Prato 2.600 €",
                is_manual=True,
                manual_notes="Verificare fatture",
            ),
            RULES,
        )
        assert deal is not None
        payload = build_dashboard_payload(
            [deal],
            [SourceHealth("email_hub", "Hub Email IMAP", "ok", fetched=5, matched=2, message="OK")],
            RULES,
            generated_at_utc="2026-12-28T13:00:00+00:00",
        )
        md = render_brief_markdown(payload)
        html_out = render_brief_html(payload)
        self.assertIn("PC Prato 7800X3D + MSI RTX 5070 Ti", md)
        self.assertIn("2.415 €", md)
        self.assertIn("Verificare fatture", md)
        self.assertIn("PC Prato 7800X3D + MSI RTX 5070 Ti", html_out)
        self.assertNotIn("<script", html_out.lower())

    def test_dashboard_sync_actions_delete_archive_unarchive(self) -> None:
        state: dict = {"deleted_ids": [], "archived_ids": []}
        manual_leads = [
            {"id": "lead-a", "title": "PC A", "status": "nuovo"},
            {"id": "lead-b", "title": "PC B", "status": "nuovo"},
        ]
        auto_deal = EvaluatedDeal(
            id="email_ebay-1", title="SSD 2TB", url="https://www.ebay.it/itm/1",
            source="eBay", source_id="email_ebay", category="ssd_2tb_pcie4", verdict="HOT_HYBRID",
            score=85, price=150.0, location="UE", is_local=False, gpu="—", cpu="", ram="", storage="2TB", psu="",
        )
        existing = {"email_ebay-1": auto_deal}

        # Archive multi-ID (1 manuale + 1 automatico) -> fast sync senza full scan
        changed, needs_scan = apply_dashboard_action("archive", "lead-a,email_ebay-1", state, manual_leads, existing)
        self.assertGreaterEqual(changed, 2)
        self.assertFalse(needs_scan)
        self.assertEqual(manual_leads[0]["status"], "archiviato")
        self.assertIn("email_ebay-1", state["archived_ids"])
        self.assertEqual(existing["email_ebay-1"].verdict, "ARCHIVED")

        # Unarchive manuale -> fast sync; unarchive automatico -> richiede full scan per ripristinare score
        _, needs_scan_man = apply_dashboard_action("unarchive", "lead-a", state, manual_leads, existing)
        self.assertFalse(needs_scan_man)
        self.assertEqual(manual_leads[0]["status"], "nuovo")

        _, needs_scan_auto = apply_dashboard_action("unarchive", "email_ebay-1", state, manual_leads, existing)
        self.assertTrue(needs_scan_auto)
        self.assertNotIn("email_ebay-1", state["archived_ids"])

        # Delete multi-ID (1 manuale + 1 automatico)
        changed_del, needs_scan_del = apply_dashboard_action("delete", "lead-b,email_ebay-1", state, manual_leads, existing)
        self.assertGreaterEqual(changed_del, 2)
        self.assertFalse(needs_scan_del)
        self.assertEqual([m["id"] for m in manual_leads], ["lead-a"])
        self.assertNotIn("email_ebay-1", existing)
        self.assertIn("lead-b", state["deleted_ids"])
        self.assertIn("email_ebay-1", state["deleted_ids"])

        # Note + status update (manuale + automatico)
        existing["email_ebay-2"] = EvaluatedDeal(
            id="email_ebay-2", title="RAM 32GB", url="https://www.ebay.it/itm/2",
            source="eBay", source_id="email_ebay", category="ram_ddr5_32gb", verdict="HOT_HYBRID",
            score=80, price=250.0, location="UE", is_local=False, gpu="—", cpu="", ram="32GB", storage="", psu="",
        )
        ch_n1, scan_n1 = apply_dashboard_action(
            "note", "lead-a", state, manual_leads, existing, note_text="Attesa fattura", status_value="contattato"
        )
        self.assertEqual(ch_n1, 1)
        self.assertFalse(scan_n1)
        self.assertEqual(manual_leads[0]["notes"], "Attesa fattura")
        self.assertEqual(manual_leads[0]["status"], "contattato")

        ch_n2, scan_n2 = apply_dashboard_action(
            "note", "email_ebay-2", state, manual_leads, existing, note_text="Spedizione tracciata OK", status_value="trattativa"
        )
        self.assertEqual(ch_n2, 1)
        self.assertFalse(scan_n2)
        self.assertEqual(state["deal_notes"]["email_ebay-2"], "Spedizione tracciata OK")
        self.assertEqual(state["deal_statuses"]["email_ebay-2"], "trattativa")

        # Action=add (sia JSON sia plain-text come /add) + aggiornamento in place su stesso URL
        add_json = json.dumps({
            "title": "PC Genova (GE) — Ryzen 7 7800X3D + RTX 5070 Ti",
            "url": "https://www.facebook.com/marketplace/item/1345723434325687/?ref=search",
            "price": 2600,
            "location": "Genova (GE)",
            "status": "trattativa",
            "notes": "Titano V7 25/06/2025",
        })
        ch_add, scan_add = apply_dashboard_action("add", "", state, manual_leads, existing, payload_text=add_json)
        self.assertEqual(ch_add, 1)
        self.assertFalse(scan_add)
        ge = [m for m in manual_leads if "Genova" in m["title"]][0]
        self.assertEqual(ge["url"], "https://www.facebook.com/marketplace/item/1345723434325687")
        self.assertEqual(ge["status"], "trattativa")

        # Re-add stesso URL con prezzo aggiornato -> aggiorna in place senza duplicare!
        add_json2 = json.dumps({
            "title": "PC Genova (GE) — Ryzen 7 7800X3D + RTX 5070 Ti",
            "url": "https://www.facebook.com/marketplace/item/1345723434325687",
            "price": 2400,
            "location": "Genova (GE)",
            "status": "trattativa",
            "notes": "Ribassato a 2400 €",
        })
        before_cnt = len(manual_leads)
        apply_dashboard_action("add", "", state, manual_leads, existing, payload_text=add_json2)
        self.assertEqual(len(manual_leads), before_cnt)
        ge2 = [m for m in manual_leads if "Genova" in m["title"]][0]
        self.assertEqual(ge2["price"], 2400.0)

    def test_ebay_auction_filtering_and_hybrid_excludes_nonlocal_muse(self) -> None:
        known = SOURCES["email_hub"]["known_sender_domains"]
        ebay_html = """
        <html><body><table>
          <tr><td>
            <a href="https://www.ebay.it/itm/111111111?mkevt=1">Lexar NM790 2TB NVMe PCIe 4.0 SSD</a>
            <div>EUR 103,66 · 0 offerte</div>
          </td></tr>
          <tr><td>
            <a href="https://www.ebay.it/itm/222222222?mkevt=1">Lexar NM790 2TB NVMe M.2 PCIe 4.0</a>
            <div>EUR 103,66 · 0 offerte · Compralo Subito EUR 207,66</div>
          </td></tr>
        </table></body></html>
        """
        items = parse_alert_email("Nuovi oggetti per 2tb nvme", "ebay@ebay.it", "", ebay_html, "Mon, 28 Dec 2026", known)
        # L'asta pura (111111111) viene scartata; l'altra usa il prezzo Compralo Subito (207.66 €), NON 103.66 €!
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://www.ebay.it/itm/222222222")
        self.assertEqual(items[0].price_hint, 207.66)

        # Calcolatore ibrido: una 4080 Super Meta Muse fuori zona (Caserta 950 €) NON deve inquinare best_parts!
        caserta = EvaluatedDeal(
            id="email_muse-ce", title="RTX 4080 Super (Caserta)", url="https://www.facebook.com/marketplace/item/1",
            source="Meta Muse (Marketplace)", source_id="email_muse", category="gpu_4080super", verdict="AFFARONE_4080S",
            score=90, price=950.0, location="Caserta", is_local=False, gpu="RTX 4080 Super 16GB", cpu="", ram="", storage="", psu="",
        )
        payload = build_dashboard_payload([caserta], [], RULES)
        self.assertFalse(payload["hybrid_tracker"]["best_parts"]["gpu_4080super"]["is_live"])
        self.assertEqual(payload["hybrid_tracker"]["best_parts"]["gpu_4080super"]["price"], 1050)

    def test_v3_review_fixes_dedup_keepa_batch_ebay_slug_and_churn(self) -> None:
        known = SOURCES["email_hub"]["known_sender_domains"]

        # 1. Bug #1 v3: deduplicate_deals() NON deve collassare due PC diversi nella stessa citta (CPU diversa o FB item ID diverso!)
        bo_manual = EvaluatedDeal(
            id="lead-bologna", title="PC Bologna 7800X3D", url="https://www.facebook.com/marketplace/item/1156867690443405",
            source="Manuale", source_id="manual", category="pc_5070ti", verdict="WATCH_5070TI",
            score=81, price=2650.0, location="Bologna (BO)", is_local=True, gpu="RTX 5070 Ti 16GB",
            cpu="Ryzen 7 7800X3D", ram="32GB", storage="1TB", psu="850W", is_manual=True,
        )
        bo_new_cpu = EvaluatedDeal(
            id="muse-bo-9800", title="PC Bologna 9800X3D", url="https://www.facebook.com/marketplace/item/9999999999999999",
            source="Meta Muse", source_id="email_muse", category="pc_5070ti", verdict="WATCH_5070TI",
            score=85, price=2600.0, location="Bologna (BO)", is_local=True, gpu="RTX 5070 Ti 16GB",
            cpu="Ryzen 7 9800X3D", ram="32GB", storage="2TB", psu="850W", is_manual=False,
        )
        bo_same_cpu_diff_id = EvaluatedDeal(
            id="muse-bo-other", title="PC Bologna 7800X3D Altro", url="https://www.facebook.com/marketplace/item/8888888888888888",
            source="Meta Muse", source_id="email_muse", category="pc_5070ti", verdict="WATCH_5070TI",
            score=82, price=2620.0, location="Bologna (BO)", is_local=True, gpu="RTX 5070 Ti 16GB",
            cpu="Ryzen 7 7800X3D", ram="32GB", storage="2TB", psu="850W", is_manual=False,
        )
        deduped = deduplicate_deals([bo_manual, bo_new_cpu, bo_same_cpu_diff_id])
        self.assertEqual(len(deduped), 3)

        # 2. Bug #2 v3: Keepa body multi-prezzo senza prezzo nell'oggetto -> prende 1199.99 (Usato/min), NON 1599.0!
        keepa_multi = parse_alert_email(
            "Avviso prezzo: ZOTAC GAMING GeForce RTX 5070 Ti SOLID",
            "alerts@keepa.com",
            "Prezzo di listino: € 1,599.00\nNuovo: € 1,499.00\nUsato su Amazon.it: € 1,199.99\nhttps://dyn-2.keepa.com/r/?domain=8&asin=B0F4359C6F&path=USED",
            "",
            "Mon, 28 Dec 2026 12:00:00 +0000",
            known,
        )
        self.assertEqual(len(keepa_multi), 1)
        self.assertEqual(keepa_multi[0].price_hint, 1199.99)
        ev_k = evaluate_listing(keepa_multi[0], RULES)
        self.assertIsNotNone(ev_k)
        assert ev_k is not None
        self.assertEqual(ev_k.verdict, "HOT_5070TI")

        # 3. Bug #3 v3: flapping di drivingitalia_mercatino (matched=0) non cambia _semantic_snapshot!
        snap1 = _semantic_snapshot({}, {"deals": [], "source_health": [
            {"source_id": "email_hub", "status": "ok", "matched": 2},
            {"source_id": "drivingitalia_mercatino", "status": "ok", "matched": 0},
        ]})
        snap2 = _semantic_snapshot({}, {"deals": [], "source_health": [
            {"source_id": "email_hub", "status": "ok", "matched": 2},
            {"source_id": "drivingitalia_mercatino", "status": "error", "matched": 0},
        ]})
        self.assertEqual(snap1, snap2)

        # 4. Bug #4 v3: eBay URL con slug + guardia bn_price is not None su aste spurie
        self.assertEqual(
            canonicalize_url("https://www.ebay.it/itm/Lexar-NM790-2TB-NVMe/960356891880?hash=xyz&mkevt=1"),
            "https://www.ebay.it/itm/960356891880",
        )
        spurious_auction = """
        <html><body><table><tr><td>
          <a href="https://www.ebay.it/itm/DDR5-32GB/333333333">Corsair 32GB DDR5 6000 - Compralo Subito</a>
          <div>Asta · 2 offerte · EUR 150,00</div>
        </td></tr></table></body></html>
        """
        self.assertEqual(parse_alert_email("Nuovi oggetti", "ebay@ebay.it", "", spurious_auction, "2026-12-28", known), [])

        # 5. Blocco AM5 da Muse NON deve prendere prefisso "PC Savona —"
        am5_muse = parse_alert_email(
            "Muse Marketplace", "draft@muse.ai",
            "- Blocco AM5 | Ryzen 7 7800X3D / B650 / 32GB DDR5 | 620 € | Savona (SV) | https://www.facebook.com/marketplace/item/777777",
            "", "2026-12-28", known, from_drafts=True,
        )
        self.assertEqual(len(am5_muse), 1)
        self.assertFalse(am5_muse[0].title.startswith("PC "))
        self.assertIn("(Savona (SV))", am5_muse[0].title)

        # 6. Action=batch atomico (note + delete + add in un solo dispatch!)
        st: dict = {"deleted_ids": [], "archived_ids": []}
        leads = [{"id": "lead-1", "title": "PC 1", "status": "nuovo", "url": "https://www.facebook.com/marketplace/item/1"}]
        ex = {"auto-9": bo_new_cpu}
        batch_ops = json.dumps([
            {"action": "note", "deal_id": "lead-1", "status": "trattativa", "note": "Nota batch"},
            {"action": "delete", "deal_id": "auto-9"},
            {"action": "add", "payload": {"title": "PC Savona (SV) — 9800X3D + 5070 Ti", "url": "https://www.facebook.com/marketplace/item/2", "price": 2350}},
        ])
        ch, need_scan = apply_dashboard_action("batch", "", st, leads, ex, payload_text=batch_ops)
        self.assertGreaterEqual(ch, 3)
        self.assertFalse(need_scan)
        self.assertEqual(leads[0]["notes"], "Nota batch")
        self.assertNotIn("auto-9", ex)
        self.assertEqual(len(leads), 2)

        # 7. brief.html avvolge le tabelle in .table-wrap per mobile 390px
        html_brief = render_brief_html(build_dashboard_payload([bo_manual], [], RULES))
        self.assertIn('class="table-wrap"', html_brief)

    def test_v32_fixes_keepa_daily_id_promos_am5_intel_pepper_and_wallapop(self) -> None:
        known = SOURCES["email_hub"]["known_sender_domains"]

        # 1. Keepa ID giornaliero: stesso ASIN in due giorni diversi genera ID distinti (delete di oggi non muta domani!)
        k_day1 = parse_alert_email(
            "Avviso prezzo € 1,249.99: ZOTAC RTX 5070 Ti", "alerts@keepa.com",
            "https://dyn-2.keepa.com/r/?domain=8&asin=B0F4359C6F&path=USED", "",
            "Mon, 28 Dec 2026 08:16:15 +0000", known,
        )
        k_day2 = parse_alert_email(
            "Avviso prezzo € 1,099.00: ZOTAC RTX 5070 Ti", "alerts@keepa.com",
            "https://dyn-2.keepa.com/r/?domain=8&asin=B0F4359C6F&path=USED", "",
            "Wed, 30 Dec 2026 09:00:00 +0000", known,
        )
        self.assertNotEqual(k_day1[0].id, k_day2[0].id)

        # 2. Prezzi "Da X € a Y €", frecce promo "→ 299 €" e spazi francesi \u00a0
        self.assertEqual(extract_price("Da 1.599 € a 1.249 € spedito"), 1249.0)
        self.assertEqual(extract_price("Prezzo medio 520 € → Offerta 299 €"), 299.0)
        self.assertEqual(extract_price("1\u00a0249,99€"), 1249.99)

        # 3. gpu_5070ti a 990 € (scam_below=900) deve essere HOT_5070TI, non SUSPECT_SCAM!
        ev_990 = evaluate_listing(
            RawListing(id="t1", title="Zotac RTX 5070 Ti 16GB", url="https://amazon.it/dp/X", source="Test", source_id="t", body="990 €"),
            RULES,
        )
        assert ev_990 is not None
        self.assertEqual(ev_990.verdict, "HOT_5070TI")

        # 4. "visto e piaciuto" -> warning -10 pt, non scarto secco
        ev_vp = evaluate_listing(
            RawListing(
                id="t2", title="PC Bologna 7800X3D + RTX 5070 Ti 16GB 32GB 2TB",
                url="https://subito.it/1.htm", source="Subito", source_id="email_subito",
                body="2.400 € Bologna, formula visto e piaciuto ma prova dal vivo OK",
            ),
            RULES,
        )
        assert ev_vp is not None
        self.assertTrue(any("visto e piaciuto" in w for w in ev_vp.warnings))

        # 5. Blocco AM5 che cita una GPU esclusa "non inclusa" / "usavo con" NON deve essere scartato!
        ev_am5 = evaluate_listing(
            RawListing(
                id="t3", title="Blocco AM5 Ryzen 7 7800X3D + MSI B650 + 32GB DDR5",
                url="https://subito.it/2.htm", source="Subito", source_id="email_subito",
                body="Usavo con RTX 4070 non inclusa, chiedo 600 €",
            ),
            RULES,
        )
        assert ev_am5 is not None
        self.assertEqual(ev_am5.category, "am5_bundle")

        # 6. RAM 64GB DDR5 e SSD 4TB NVMe standalone accettati se sotto watch_max
        ev_64 = evaluate_listing(
            RawListing(id="t4", title="Corsair 64GB DDR5 6000 CL30", url="https://amazon.it/dp/R", source="T", source_id="t", body="310 €"),
            RULES,
        )
        ev_4tb = evaluate_listing(
            RawListing(id="t5", title="Lexar NM790 4TB NVMe PCIe 4.0", url="https://amazon.it/dp/S", source="T", source_id="t", body="220 €"),
            RULES,
        )
        assert ev_64 is not None and ev_4tb is not None
        self.assertEqual(ev_64.category, "ram_ddr5_32gb")
        self.assertEqual(ev_4tb.category, "ssd_2tb_pcie4")

        # 7. PC Intel Core: +350 € TCO e warning piattaforma Intel (non "upgrade X3D")
        ev_intel = evaluate_listing(
            RawListing(
                id="t6", title="PC i7-14700K + RTX 5070 Ti 16GB + 32GB + 2TB",
                url="https://subito.it/3.htm", source="Subito", source_id="email_subito",
                body="2.300 € Bologna",
            ),
            RULES,
        )
        assert ev_intel is not None
        self.assertEqual(ev_intel.effective_price, 2650.0)
        self.assertTrue(any("Intel" in w for w in ev_intel.warnings))

        # 8. Wallapop link + eBay Compralo Subito con testo lungo (finestra 60 char)
        walla_html = '<a href="https://it.wallapop.com/item/rtx-5070-ti-16gb-12345">RTX 5070 Ti 16GB PNY</a><div>1.220 €</div>'
        w_items = parse_alert_email("Nuovo annuncio", "alerts@wallapop.com", "", walla_html, "2026-12-28", known)
        self.assertEqual(len(w_items), 1)
        self.assertIn("wallapop.com/item/", w_items[0].url)

        ebay_wide = """
        <html><body><table><tr><td>
          <a href="https://www.ebay.it/itm/5070ti/444444444">PNY GeForce RTX 5070 Ti 16GB</a>
          <div>0 offerte · Compralo Subito o Proposta d'acquisto — spedizione gratis — EUR 1.250,00</div>
        </td></tr></table></body></html>
        """
        ew = parse_alert_email("Nuovi oggetti", "ebay@ebay.it", "", ebay_wide, "2026-12-28", known)
        self.assertEqual(len(ew), 1)
        self.assertEqual(ew[0].price_hint, 1250.0)

        # 9. Pepper RSS (MyDealz/Dealabs) con <pepper:merchant price="1 249,99€"/> + gpu_5080 nell'ibrido
        pepper_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:pepper="http://www.pepper.com/rss"><channel><item>
          <title>PNY GeForce RTX 5080 OC 16 Go GDDR7</title>
          <link>https://www.dealabs.com/bons-plans/pny-5080-9999</link>
          <pepper:merchant name="Amazon.fr" price="1 249,99&#8364;"/>
          <description><![CDATA[Statt 1.699 EUR]]></description>
          <pubDate>Mon, 28 Dec 2026 15:00:00 +0100</pubDate>
          <guid>https://www.dealabs.com/bons-plans/pny-5080-9999</guid>
        </item></channel></rss>"""
        p_items = parse_rss_xml(pepper_xml, "dealabs_gpu", "Dealabs GPU")
        self.assertEqual(len(p_items), 1)
        self.assertEqual(p_items[0].price_hint, 1249.99)
        ev_5080 = evaluate_listing(p_items[0], RULES)
        assert ev_5080 is not None
        self.assertEqual(ev_5080.category, "gpu_5080")
        dash = build_dashboard_payload([ev_5080], [], RULES)
        self.assertTrue(dash["hybrid_tracker"]["best_parts"]["gpu_5070ti"]["is_live"])
        self.assertEqual(dash["hybrid_tracker"]["best_parts"]["gpu_5070ti"]["price"], 1249.99)

        # 10. Bozza Muse HTML mista (Subito + HWUpgrade + Tom's): estrae tutti e 3 con la fonte esatta per dominio!
        mixed_draft_html = """
        <div>- PC Gaming 5070 Ti | 7800X3D / RTX 5070 Ti / 32GB / 2TB | 2380 € | Bologna (BO) | <a href="https://www.subito.it/informatica/pc-5070ti-bo-999999.htm">link</a></div>
        <div>- Blocco AM5 | Ryzen 7 7800X3D / B650 / 32GB DDR5 | 590 € | Modena (MO) | <a href="https://www.hwupgrade.it/forum/showthread.php?t=3060123">link</a></div>
        <div>- PNY RTX 5070 Ti 16GB | 16GB GDDR7 | 1220 € | Milano (MI) | <a href="https://forum.tomshw.it/threads/vendo-rtx-5070-ti.123456/">link</a></div>
        """
        mixed = parse_alert_email("PC-Radar Subito", "draft@muse.ai", "", mixed_draft_html, "2026-12-28", known, from_drafts=True)
        self.assertEqual(len(mixed), 3)
        self.assertEqual([m.source for m in mixed], ["Subito.it (via Muse)", "HWUpgrade (via Muse)", "Tom's Hardware (via Muse)"])

    def test_v33_final_audit_fixes_sub10_ebay_trunc_fr_units_and_intel(self) -> None:
        # 1. Prezzi sotto i 10 € (8,99 € / 9,90 €) NON devono mai essere letti come 99 € / 90 €!
        self.assertIsNone(extract_price("Prepaid 8,99 €/30 Tage vServer"))
        self.assertIsNone(extract_price("Spedizione 9,90 € in tutta Italia"))
        self.assertEqual(extract_price("Crucial 32GB DDR5 299,90 € + spedizione 9,90 €"), 299.9)

        # 2. eBay titolo troncato senza capacità esplicita ("WD BLACK SN7...") NON eredita "2tb" dall'oggetto email!
        ebay_trunc_ssd = RawListing(
            id="email_ebay-trunc",
            title="Western Digital WD BLACK SN7...",
            url="https://www.ebay.it/itm/123456789",
            source="eBay UE",
            source_id="email_ebay",
            body="2tb nvme (nm790,sn850x) EUR 101,00 Compralo Subito",
            price_hint=101.0,
        )
        self.assertIsNone(evaluate_listing(ebay_trunc_ssd, RULES))

        # HDD meccanico 3,5 Zoll (tedesco) o 3.5" scartato anche se dice 2TB
        ebay_hdd_de = RawListing(
            id="email_ebay-hdd",
            title="Western Digital Gold 3,5 Zoll 2TB SATA",
            url="https://www.ebay.it/itm/987654321",
            source="eBay UE",
            source_id="email_ebay",
            body="2tb nvme 120 €",
            price_hint=120.0,
        )
        self.assertIsNone(evaluate_listing(ebay_hdd_de, RULES))

        # 3. Dealabs francese: PC Fixe + Go/To (32 Go DDR5, SSD 1 To, RTX 5080 16 Go) -> zero penalità false!
        dealabs_omen = RawListing(
            id="dealabs_pc-omen",
            title="PC Fixe HP Omen GT19-0027nf - Ryzen 9 9900X3D, RTX 5080 16 Go, RAM 32 Go DDR5, SSD 1 To",
            url="https://www.dealabs.com/bons-plans/pc-fixe-hp-omen-12345",
            source="Dealabs.com PC Fissi",
            source_id="dealabs_pc",
            body="Offre Amazon.fr 2 253,57 €",
            price_hint=2253.57,
        )
        ev_fr = evaluate_listing(dealabs_omen, RULES)
        self.assertIsNotNone(ev_fr)
        assert ev_fr is not None
        self.assertEqual(ev_fr.category, "pc_5080")
        self.assertEqual(ev_fr.ram, "32GB DDR5")
        self.assertEqual(ev_fr.storage, "1TB NVMe")
        self.assertEqual(ev_fr.effective_price, 2403.57)
        self.assertFalse(any("RAM da confermare" in w or "SSD non specificata" in w for w in ev_fr.warnings))

        # 4. Intel target_price_hint: non deve mai suggerire "upgrade X3D" su piattaforma Intel!
        ev_intel = evaluate_listing(
            RawListing(
                id="sub-intel",
                title="PC Gaming i7-14700K + RTX 5070 Ti 16GB + 32GB + 2TB",
                url="https://www.subito.it/informatica/pc-intel-5070ti-1.htm",
                source="Subito.it",
                source_id="email_subito",
                body="2.300 € Bologna",
            ),
            RULES,
        )
        assert ev_intel is not None
        self.assertIn("piattaforma Intel", ev_intel.target_price_hint)
        self.assertNotIn("upgrade X3D", ev_intel.target_price_hint)

        # 5. pc_5080 trattabile caro (> hot_max 2500) rispetta comunque il cap 87
        ev_5080_high = evaluate_listing(
            RawListing(
                id="sub-5080-high",
                title="PC Bologna 9800X3D + RTX 5080 16GB + 32GB + 2TB",
                url="https://www.subito.it/informatica/pc-5080-2.htm",
                source="Subito.it",
                source_id="email_subito",
                body="Fattura Amazon, Bologna 2.650 €",
            ),
            RULES,
        )
        assert ev_5080_high is not None
        self.assertLessEqual(ev_5080_high.score, 87)

        # 6. CPU X3D standalone con "AM5" (e DDR5 spec) NON è un blocco am5_bundle; RAM 32GB DDR5 con "AM5" invece passa!
        cpu_tray = RawListing(
            id="mydealz-cpu",
            title="AMD Ryzen 9 9900X3D Tray Prozessor | Sockel AM5 | unterstützt DDR5",
            url="https://www.mydealz.de/deals/ryzen-9900x3d-123",
            source="MyDealz",
            source_id="mydealz_ram",
            body="389 €",
            price_hint=389.0,
        )
        self.assertIsNone(evaluate_listing(cpu_tray, RULES))

        ram_am5 = RawListing(
            id="mydealz-ram-am5",
            title="Crucial Pro 32GB DDR5-6000 EXPO AM5",
            url="https://www.mydealz.de/deals/crucial-am5-456",
            source="MyDealz",
            source_id="mydealz_ram",
            body="289 €",
            price_hint=289.0,
        )
        ev_ram_am5 = evaluate_listing(ram_am5, RULES)
        self.assertIsNotNone(ev_ram_am5)
        assert ev_ram_am5 is not None
        self.assertEqual(ev_ram_am5.category, "ram_ddr5_32gb")

        # 7. Intel "Ultra 7 270K" senza prefisso "Core" viene comunque riconosciuto come Intel (+350 € TCO)
        ev_ultra = evaluate_listing(
            RawListing(
                id="mydealz-ultra",
                title="Gaming-PC Ultra 7 270K + RTX 5070 Ti 16GB + 32GB DDR5 + 2TB NVMe",
                url="https://www.mydealz.de/deals/ultra-7-pc",
                source="MyDealz PC",
                source_id="mydealz_pc",
                body="2.350 €",
                price_hint=2350.0,
            ),
            RULES,
        )
        assert ev_ultra is not None
        self.assertEqual(ev_ultra.cpu, "Intel Core")
        self.assertEqual(ev_ultra.effective_price, 2700.0)

    def test_fb_url_canonicalization_and_dedup(self) -> None:
        self.assertEqual(
            canonicalize_url("https://www.facebook.com/marketplace/item/1156867690443405/?ref=browse"),
            "https://www.facebook.com/marketplace/item/1156867690443405",
        )
        # Due shortlink @JustTrackIt identici per stessa RAM + prezzo devono collassare in 1 sola card
        d1 = EvaluatedDeal(
            id="tg_justtrackit-1", title="Crucial Pro RAM DDR5 32GB Kit 6000MHz CL36", url="https://amzlink.to/aaa",
            source="@JustTrackIt", source_id="tg_justtrackit", category="ram_ddr5_32gb", verdict="HOT_HYBRID",
            score=69, price=313.78, location="Amazon / UE", is_local=False, gpu="—", cpu="", ram="32GB DDR5 6000 CL36",
            storage="", psu="",
        )
        d2 = EvaluatedDeal(
            id="tg_justtrackit-2", title="Crucial Pro RAM DDR5 32GB Kit 6000MHz CL36", url="https://amzlink.to/bbb",
            source="@JustTrackIt", source_id="tg_justtrackit", category="ram_ddr5_32gb", verdict="HOT_HYBRID",
            score=69, price=313.78, location="Amazon / UE", is_local=False, gpu="—", cpu="", ram="32GB DDR5 6000 CL36",
            storage="", psu="",
        )
        deduped = deduplicate_deals([d1, d2])
        self.assertEqual(len(deduped), 1)

        # Deduplicazione cross-source PC: Bologna manuale (URL generico) + Bologna Meta Muse (URL FB reale, stesso prezzo)
        pc_man = EvaluatedDeal(
            id="lead-bo", title="PC Bologna manuale", url="https://www.facebook.com/marketplace/",
            source="Manuale", source_id="manual", category="pc_5070ti", verdict="WATCH_5070TI",
            score=79, price=2650.0, location="Bologna (BO)", is_local=True, gpu="RTX 5070 Ti 16GB",
            cpu="Ryzen 7 7800X3D", ram="32GB", storage="1TB", psu="850W", is_manual=True,
        )
        pc_muse = EvaluatedDeal(
            id="muse-bo", title="PC Bologna Muse", url="https://www.facebook.com/marketplace/item/1156867690443405",
            source="Meta Muse", source_id="email_muse", category="pc_5070ti", verdict="WATCH_5070TI",
            score=77, price=2650.0, location="Bologna", is_local=True, gpu="RTX 5070 Ti 16GB",
            cpu="Ryzen 7 7800X3D", ram="32GB", storage="", psu="", is_manual=False,
        )
        deduped_pc = deduplicate_deals([pc_man, pc_muse])
        self.assertEqual(len(deduped_pc), 1)
        self.assertEqual(deduped_pc[0].id, "lead-bo")
        self.assertIn("1156867690443405", deduped_pc[0].url)

        # TTL 24h sui drop Amazon lampo (@JustTrackIt / Keepa): un drop di 3 giorni fa viene rimosso automaticamente!
        old_amz = EvaluatedDeal(
            id="tg_justtrackit-old", title="Crucial RAM 32GB", url="https://amzlink.to/old",
            source="@JustTrackIt", source_id="tg_justtrackit", category="ram_ddr5_32gb", verdict="HOT_HYBRID",
            score=73, price=313.78, location="Amazon / UE", is_local=False, gpu="—", cpu="", ram="32GB DDR5",
            storage="", psu="", published_at="2020-01-01T10:00:00+00:00", first_seen_at="2026-12-28T10:00:00+00:00",
        )
        kept = _prune_old_deals({"tg_justtrackit-old": old_amz, "lead-bo": pc_man})
        self.assertEqual([d.id for d in kept], ["lead-bo"])

    def test_price_drop_renotification(self) -> None:
        deal = EvaluatedDeal(
            id="subito-abc", title="PC 7800X3D + RTX 5070 Ti", url="https://subito.it/1.htm",
            source="Subito", source_id="email_subito", category="pc_5070ti", verdict="HOT_5070TI",
            score=95, price=2350.0, location="Bologna", is_local=True, gpu="RTX 5070 Ti 16GB",
            cpu="Ryzen 7 7800X3D", ram="32GB", storage="2TB", psu="850W",
        )
        state = {
            "notified_ids": ["subito-abc"],
            "notified_prices": {"subito-abc": 2650.0},
            "notified_verdicts": {"subito-abc": "WATCH_5070TI"},
            "notified_signatures": [],
        }
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "123"}):
            with patch("radar.telegram_bot.send_message", return_value=True) as mock_send:
                sent = send_new_deal_alerts([deal], state, RULES, dry_run=False)
                self.assertEqual(sent, 1)
                self.assertIn("RIBASSO", mock_send.call_args[0][2])
                self.assertEqual(state["notified_prices"]["subito-abc"], 2350.0)

        # Bug #3 v2: backfill per annunci legacy in notified_ids senza notified_prices -> successivo ribasso notifica!
        legacy_deal = EvaluatedDeal(
            id="email_muse-legacy", title="PC Bologna 7800X3D + 5070 Ti", url="https://www.facebook.com/marketplace/item/111",
            source="Meta Muse", source_id="email_muse", category="pc_5070ti", verdict="WATCH_5070TI",
            score=91, price=2650.0, location="Bologna", is_local=True, gpu="RTX 5070 Ti 16GB",
            cpu="Ryzen 7 7800X3D", ram="32GB", storage="1TB", psu="850W",
        )
        legacy_state = {"notified_ids": ["email_muse-legacy"], "notified_signatures": []}
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "123"}):
            with patch("radar.telegram_bot.send_message", return_value=True) as mock_send:
                # Giro 1: nessuna notifica duplicata, ma backfill automatico del prezzo 2650.0 e verdetto
                self.assertEqual(send_new_deal_alerts([legacy_deal], legacy_state, RULES, dry_run=False), 0)
                self.assertEqual(legacy_state["notified_prices"]["email_muse-legacy"], 2650.0)
                self.assertEqual(legacy_state["notified_verdicts"]["email_muse-legacy"], "WATCH_5070TI")
                # Giro 2: il prezzo scende a 2350.0 -> deve scattare la ri-notifica di ribasso!
                legacy_deal.price = 2350.0
                legacy_deal.verdict = "HOT_5070TI"
                self.assertEqual(send_new_deal_alerts([legacy_deal], legacy_state, RULES, dry_run=False), 1)
                self.assertIn("RIBASSO", mock_send.call_args[0][2])

    def test_telegram_muse_multiline_paste(self) -> None:
        paste = (
            "1. PC 9800X3D + RTX 5070 Ti 16GB | 2.400 € | Bologna | https://www.facebook.com/marketplace/item/777\n"
            "2. PC 7800X3D + RTX 4080 Super | 1.990 € | Savona | https://www.facebook.com/marketplace/item/888"
        )
        blocks = split_pasted_entries(paste)
        self.assertEqual(len(blocks), 2)
        lead1 = parse_manual_entry_from_text(blocks[0])
        self.assertEqual(lead1["price"], 2400.0)
        self.assertIn("Facebook Marketplace", lead1["source"])

        # Singolo PC incollato da Subito con pallini • per i componenti -> NON deve essere spezzato!
        single_pc_paste = (
            "https://www.subito.it/informatica/pc-gaming-high-end-5070-ti-prato-659940202.htm\n"
            "PC GAMING HIGH-END 2.600 €\n"
            "• CPU: AMD Ryzen 7 7800X3D\n"
            "• GPU: MSI GeForce RTX 5070 Ti Shadow 3X OC\n"
            "• RAM: 32 GB DDR5 6000\n"
            "• SSD: Kingston FURY Renegade 2 TB"
        )
        single_blocks = split_pasted_entries(single_pc_paste)
        self.assertEqual(len(single_blocks), 1)
        lead_s = parse_manual_entry_from_text(single_blocks[0])
        self.assertEqual(lead_s["price"], 2600.0)
        self.assertIn("Subito.it", lead_s["source"])

    def test_hwupgrade_parser_skips_sticky(self) -> None:
        sample = """
        <tbody id="threadbits_forum_44">
          <tr class="sticky"><td>In rilievo: <a id="thread_title_1" href="x">Regolamento</a></td></tr>
          <tr><td><a id="thread_title_3057074" href="x">[BO+ss] PC 7800X3D &amp; RTX 5070 Ti 2350 euro</a></td></tr>
        </tbody>
        """
        threads = parse_hwupgrade_forum_html(sample)
        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0][0], "3057074")

    def test_rss_and_justtrackit_parsers(self) -> None:
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>[BO] Vendo RTX 5070 Ti Palit 1.250 euro</title>
            <link>https://forum.tomshw.it/threads/test.123/</link>
            <description><![CDATA[<p>Scheda perfetta con fattura Amazon.</p>]]></description>
            <guid>123</guid>
          </item>
        </channel></rss>
        """
        items = parse_rss_xml(xml, "toms_hw_vendo", "Tom's Hardware")
        self.assertEqual(evaluate_listing(items[0], RULES).verdict, "HOT_5070TI")  # type: ignore[union-attr]

        sample_html = """
        <div class="tgme_widget_message" data-post="JustTrackIt/24820">
          <div class="tgme_widget_message_text">Gigabyte GeForce RTX 5070 Ti WINDFORCE OC SFF 16G Scheda Grafica<br/>
          Usato <a href="https://amzlink.to/az0b6YfweSBmQ">link</a><br/>
          Prezzo: 1171.43€ + Spedizione Gratuita Prime<br/>
          Venduto e spedito da Amazon Seconda Mano</div>
          <div class="tgme_widget_message_footer"><time datetime="2026-12-26T16:28:00+00:00"></time></div>
        </div>
        <div class="tgme_widget_message" data-post="JustTrackIt/24831">
          <div class="tgme_widget_message_text">Gigabyte Radeon RX 9070 GAMING OC 16G<br/>Prezzo: 699.0€</div>
          <div class="tgme_widget_message_footer"><time datetime="2026-12-27T14:38:00+00:00"></time></div>
        </div>
        """
        tg_items = parse_telegram_channel_html(sample_html, "JustTrackIt", "tg_justtrackit", "Telegram @JustTrackIt")
        ev0 = evaluate_listing(tg_items[0], RULES)
        self.assertIsNotNone(ev0)
        assert ev0 is not None
        self.assertEqual(ev0.price, 1171.43)
        self.assertIsNone(evaluate_listing(tg_items[1], RULES))


if __name__ == "__main__":
    unittest.main()
