import unittest

import time
from unittest.mock import patch

import collect_suppliers
from instant import inspect_prices, make_draft, parse_prices


class SupplierPriceTests(unittest.TestCase):
    def test_supplier_prices(self):
        cases = (
            ("3700€-40%=2.220€", (2220, 3700)),
            ("2900€-%=1695€", (1695, 2900)),
            ("3700€-40%=220€", (None, None)),
            ("3700€-40%=2240€", (None, None)),
            ("3700€-40%=2.22.0€", (None, None)),
            ("3700 EUR − 40% = 2 220 евро", (2220, 3700)),
            ("✅ 2.220€", (2220, None)),
            ("✅ 199,50€", (199.5, None)),
            ("99.95 eur", (99.95, None)),
            ("✅ 2,220.50€", (2220.5, None)),
            ("✅ 2.220,50€", (2220.5, None)),
            ("2\u202f220 €", (2220, None)),
            ("123456€", (None, None)),
            ("123.456€", (None, None)),
            ("2.22.0€", (None, None)),
            ("€ none", (None, None)),
            ("скидка 250€ → 190€", (190, 250)),
            ("310€-%=299€", (299, 310)),
            ("300€-33%=201€", (201, 300)),
            ("✅ 199,90 евро", (199.9, None)),
        )
        for source_text, expected in cases:
            with self.subTest(source_text=source_text):
                self.assertEqual(parse_prices(source_text), expected)

    def test_variant_and_prose_prices(self):
        cases = (
            ("чёрная сумка 300 €; белая сумка 220 €", (None, None, "multiple_prices")),
            ("✅ 300 € чёрная; ✅ 220 € белая", (None, None, "multiple_prices")),
            ("3700€-40%=2.220€; белая 2500€", (None, None, "multiple_prices")),
            ("3700€-40%=2.220€; 300€-20%=240€", (None, None, "multiple_prices")),
            ("Было 3700 €, скидка 40%, стало 220 €", (None, None, "discount_conflict")),
            ("Было 3700 €, скидка 40%, стало 2.220 €", (2220, 3700, None)),
            ("250€ → 190€, скидка 24%", (190, 250, None)),
            ("250€ → 190€, скидка 40%", (None, None, "discount_conflict")),
            ("Було 250 €; тепер 200 €; знижка 20%", (200, 250, None)),
            ("250 € чёрная / 250 € белая", (250, None, None)),
        )
        for source_text, expected in cases:
            with self.subTest(source_text=source_text):
                self.assertEqual(inspect_prices(source_text), expected)

    def test_ambiguous_live_path_does_not_create_draft_or_render(self):
        post = {"src":"italianshops", "srcMsg":12345, "group":"x", "date":int(time.time()*1000),
                "text":"чёрная сумка 300 €; белая сумка 220 €"}
        staged, reviews = [], []
        with patch("instant.api", return_value={"missing": True}), patch("instant.tg") as tg, patch("instant.ai") as ai:
            def unexpected_photos():
                self.fail("ambiguous offers must not be rendered")
            make_draft(post, unexpected_photos, stage=staged.append, price_review=reviews.append)
        self.assertEqual(reviews, ["multiple_prices"])
        self.assertEqual(staged, [])
        tg.assert_not_called()
        ai.assert_not_called()

    def test_zero_draft_summary_keeps_both_review_reasons(self):
        batch = {"posts": {}, "failed": set(), "failed_items": set(), "price_reviews":
                 {"italianshops:12345":"multiple_prices", "italianshopsman:56789":"discount_conflict"}}
        def mock_telegram(method, *, chat_id, text, **kwargs):
            self.assertEqual(method, "sendMessage")
            self.assertIn("Новых черновиков на согласование нет.", text)
            self.assertIn("Несколько разных цен (1)", text)
            self.assertIn("Цены и скидка не сходятся (1)", text)
            self.assertIn("https://t.me/italianshops/12345", text)
            self.assertIn("https://t.me/italianshopsman/56789", text)
            return {"chat":{"id":chat_id}, "message_id":1}
        with patch.dict("os.environ", {"SUPPLIER_SLOT_AT":""}), patch.object(collect_suppliers, "api", return_value={"lana": 13}), patch.object(collect_suppliers, "tg", side_effect=mock_telegram) as send:
            collect_suppliers.deliver_collection(batch)
        self.assertEqual(send.call_count, 2)
