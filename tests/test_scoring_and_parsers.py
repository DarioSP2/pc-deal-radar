from __future__ import annotations

import json
import unittest
from pathlib import Path

from radar.collectors.email_hub import _find_drafts_folder, parse_alert_email
from radar.collectors.hwupgrade import parse_hwupgrade_forum_html
from radar.collectors.rss_forum import parse_rss_xml
from radar.collectors.telegram_channel import parse_telegram_channel_html
from radar.models import RawListing
from radar.scoring import evaluate_listing, extract_price
from radar.telegram_bot import parse_manual_entry_from_text, split_pasted_entries

ROOT = Path(__file__).resolve().parent.parent
RULES = json.loads((ROOT / "config" / "rules.json").read_text(encoding="utf-8"))
SOURCES = json.loads((ROOT / "config" / "sources.json").read_text(encoding="utf-8"))


class TestPriceExtraction(unittest.TestCase):
    def test_italian_currency_formats(self) -> None:
        self.assertEqual(extract_price("Vendo PC 7800X3D + 5070 Ti a 2.450 €"), 2450.0)
        self.assertEqual(extract_price("Prezzo: 2'499€ trattabili"), 2499.0)
        self.assertEqual(extract_price("€ 1.299,90 spedizione inclusa"), 1299.9)
        self.assertEqual(extract_price("Sceso da 2.850 € a 2.650 €"), 2650.0)
        self.assertIsNone(extract_price("Ryzen 7 7800X3D 32GB DDR5-6000 850W"))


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

    def test_hot_5070ti_pc_local(self) -> None:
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
        self.assertGreaterEqual(res.score, 95)

        mi_item = self._make("[MI] PC Gaming 7800X3D + RTX 5070 Ti 16GB", "2.400 € Milano")
        ge_item = self._make("[GE] PC Gaming 7800X3D + RTX 5070 Ti 16GB", "2.350 € Genova")
        self.assertTrue(evaluate_listing(mi_item, RULES).is_local)  # type: ignore[union-attr]
        self.assertTrue(evaluate_listing(ge_item, RULES).is_local)  # type: ignore[union-attr]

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

        # 4080 Super troppo cara -> SCARTATA (solo affarone!)
        too_high = self._make("PC Gaming 7800X3D + RTX 4080 Super 16GB + 32GB DDR5", "Bologna 2.450 €")
        self.assertIsNone(evaluate_listing(too_high, RULES))

        # Solo GPU 4080 Super affarone vs troppo cara
        gpu_ok = self._make("Vendo Gigabyte RTX 4080 Super 16GB", "990 € con fattura")
        self.assertEqual(evaluate_listing(gpu_ok, RULES).verdict, "AFFARONE_4080S")  # type: ignore[union-attr]
        gpu_high = self._make("Vendo Gigabyte RTX 4080 Super 16GB", "1.220 €")
        self.assertIsNone(evaluate_listing(gpu_high, RULES))

    def test_excluded_gpus_and_junk(self) -> None:
        rejected_cases = [
            self._make("PC 7800X3D + RTX 4070 Ti Super 16GB", "Bologna 1.950 €"),
            self._make("PC 7800X3D + RTX 5070 12GB", "Bologna 2.100 €"),
            self._make("PC 7800X3D + RTX 4080 16GB", "Bologna 2.100 €"),
            self._make("PC 7800X3D + RX 9070 XT 16GB", "Bologna 2.000 €"),
            self._make("Notebook MSI RTX 5070 Ti 16GB", "2.200 €"),
            self._make("PC ITX Custom Loop 7800X3D RTX 5070 Ti", "2.300 €"),
            self._make("RTX 5070 Ti solo scatola originale", "1.200 €"),
            self._make("[Cerco] RTX 5070 Ti Bologna", "Budget 1.250 €"),
        ]
        for case in rejected_cases:
            self.assertIsNone(evaluate_listing(case, RULES), f"Doveva essere scartato: {case.title}")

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

        # Thread con titolo AM4 ma firma utente 7800X3D nel corpo -> deve essere scartato
        am4_sig = self._make("Valutazione build AM4", "Vorrei passare a Ryzen 7 7800X3D + 64GB DDR5 6000")
        self.assertIsNone(evaluate_listing(am4_sig, RULES))

        # Rilevamento storage/RAM anche senza parola esplicita SSD o DDR5 (e non confonde 16GB VRAM con 16GB RAM)
        crev = self._make(
            "PC Crevalcore 9800X3D + Zotac RTX 5070 Ti Solid 16GB",
            "RAM 6400 CL30, 1 TB Crucial, MSI 850 W Gold, 2.800 €",
        )
        res_c = evaluate_listing(crev, RULES)
        self.assertIsNotNone(res_c)
        assert res_c is not None
        self.assertIn("1TB", res_c.storage)
        self.assertIn("6400 CL30", res_c.ram)
        self.assertNotIn("16GB", res_c.ram)
        self.assertTrue(any("1TB" in w for w in res_c.warnings))


class TestCollectorsAndBot(unittest.TestCase):
    def test_email_hub_subito_and_muse(self) -> None:
        known = SOURCES["email_hub"]["known_sender_domains"]
        html_mail = """
        <html><body>
          <div><a href="https://www.subito.it/informatica/pc-gaming-5070-ti-bologna-12345.htm">PC Gaming 7800X3D RTX 5070 Ti 16GB 32GB</a> - 2.390 € Bologna</div>
          <div><a href="https://www.subito.it/informatica/notebook-gaming-99999.htm">Notebook Gaming RTX 5070 Ti</a> - 1.999 €</div>
        </body></html>
        """
        items = parse_alert_email("Nuovi annunci per 5070 ti", "alert@subito.it", "", html_mail, "2026-12-27", known)
        self.assertEqual(len(items), 2)
        evaluated = [e for e in (evaluate_listing(i, RULES) for i in items) if e is not None]
        self.assertEqual(len(evaluated), 1)
        self.assertEqual(evaluated[0].verdict, "HOT_5070TI")

        muse_text = (
            "- PC 9800X3D RTX 5070 Ti 32GB 2TB | 2.420 € | Imola | https://www.facebook.com/marketplace/item/111\n"
            "- PC 7800X3D RTX 4080 Super 32GB | 2.000 € | Modena | https://www.facebook.com/marketplace/item/222\n"
        )
        muse_items = parse_alert_email("Riepilogo Marketplace", "digest@muse.ai", muse_text, "", "2026-12-27", known)
        self.assertEqual(len(muse_items), 2)
        self.assertEqual(muse_items[0].source_id, "email_muse")

        # Muse Mail HTML dove il testo del tag <a> e l'URL stesso -> deve usare il testo descrittivo come titolo!
        muse_html = (
            "<html><body><p>- PC GAMING HIGH-END – Ryzen 7 7800X3D | RTX 5070 Ti PNY | 32GB DDR5 | 2650 € | Bologna | "
            '<a href="https://www.facebook.com/marketplace/item/1156867690443405">'
            "https://www.facebook.com/marketplace/item/1156867690443405</a></p></body></html>"
        )
        muse_html_items = parse_alert_email("Muse Marketplace", "dariosp@muse.ai", "", muse_html, "2026-12-27", known)
        self.assertEqual(len(muse_html_items), 1)
        self.assertIn("PC GAMING HIGH-END", muse_html_items[0].title)
        self.assertNotIn("https://", muse_html_items[0].title)

        # Rilevamento automatico cartella Bozze Gmail (italiano e inglese)
        self.assertEqual(
            _find_drafts_folder([b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Bozze"']),
            "[Gmail]/Bozze",
        )
        self.assertEqual(
            _find_drafts_folder([b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"']),
            "[Gmail]/Drafts",
        )

    def test_telegram_muse_multiline_paste(self) -> None:
        paste = (
            "1. PC 9800X3D + RTX 5070 Ti 16GB | 2.400 € | Bologna | https://www.facebook.com/marketplace/item/777\n"
            "2. PC 7800X3D + RTX 4080 Super | 1.990 € | Ferrara | https://www.facebook.com/marketplace/item/888"
        )
        blocks = split_pasted_entries(paste)
        self.assertEqual(len(blocks), 2)
        lead1 = parse_manual_entry_from_text(blocks[0])
        self.assertEqual(lead1["price"], 2400.0)
        self.assertIn("Facebook Marketplace", lead1["source"])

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
        self.assertIn("&", threads[0][1])

    def test_rss_parser(self) -> None:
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
        self.assertEqual(len(items), 1)
        ev = evaluate_listing(items[0], RULES)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.verdict, "HOT_5070TI")

    def test_justtrackit_telegram_channel_and_sff_gpu(self) -> None:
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
        items = parse_telegram_channel_html(sample_html, "JustTrackIt", "tg_justtrackit", "Telegram @JustTrackIt")
        self.assertEqual(len(items), 2)
        ev0 = evaluate_listing(items[0], RULES)
        self.assertIsNotNone(ev0)
        assert ev0 is not None
        self.assertEqual(ev0.category, "gpu_5070ti")
        self.assertEqual(ev0.verdict, "HOT_5070TI")
        self.assertEqual(ev0.price, 1171.43)
        self.assertEqual(ev0.url, "https://amzlink.to/az0b6YfweSBmQ")
        # RX 9070 scartata
        self.assertIsNone(evaluate_listing(items[1], RULES))


if __name__ == "__main__":
    unittest.main()
