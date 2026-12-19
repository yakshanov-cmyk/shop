import unittest

from instant import parse_prices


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
