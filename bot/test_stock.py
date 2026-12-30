import ast
import pathlib
import unittest
from unittest.mock import patch, Mock
import stock

class SupplierStock(unittest.TestCase):
    def test_exact_sizes(self):
        z=stock.inspect("180 €\nРазмеры: S, M, XL\nЧёрный: XS, L\nБілий: 46, 48\nЦена: 98 €")
        self.assertEqual(z["sizes"], ["S, M, XL", "Чёрный: XS, L", "Білий: 46, 48"])
    def test_last_sizes_supplier_ukrainian_and_half_sizes(self):
        cases=[
            ("#Example терміново ‼️ Останні розміри 35,5, 40,5, 41\n\n325€", ["35,5, 40,5, 41"]),
            ("#Example терміново !! Останні розміри 35,5, 39\n325€", ["35,5, 39"]),
            ("Останні\nрозміри 35,5, 40,5, 41\n325€", ["35,5, 40,5, 41"]),
            ("#Example Срочно! Последние размеры: 36.5, 39\n200 €", ["36.5, 39"]),
            ("Available sizes: XS, S, M\n150€", ["XS, S, M"]),
            ("Розміри залишилися: 38,5, 42", ["38,5, 42"]),
        ]
        for caption, expected in cases:
            with self.subTest(caption=caption):
                found=stock.inspect(caption)
                self.assertEqual(found["sizes"], expected)
                self.assertEqual(found["state"], "unknown")
                rendered=stock.with_stock("<b>Example</b>\n📦 Доставка\n📏 Размеры: уточняйте у менеджера",found)
                self.assertIn("📏 Размеры: "+expected[0],rendered)
                self.assertNotIn("уточняйте",rendered)
        for caption in ("#Example терміново ‼ 325€","Останні розміри 325€","Останні розміри уточнюйте", "Останні розміри 35,5, 39 за 325€", "Доставка 325€"):
            self.assertEqual(stock.inspect(caption)["sizes"], [],caption)
        self.assertEqual(stock.inspect("Останні розміри 35,5, 39\n❌ Продано")["state"], "sold")

    def test_exact_partial(self):
        z=stock.inspect("Размеры: M, L, XL\nБелый XL продан\nПродано: размер L")
        self.assertEqual(z["state"], "partial")
        self.assertEqual(z["sold"], ["белый, размер XL", "Размер L"])
    def test_multiple_and_full(self):
        self.assertEqual(stock.sold_label(stock.inspect("Размеры: S, M, L\nM и L проданы")), "❌ Продано: Размер M; Размер L")
        self.assertEqual(stock.sold_label(stock.inspect("Размеры: XL\n❌ Продано")), "❌ Продано")
        self.assertEqual(stock.inspect("Весь товар продан")["state"], "sold")
    def test_no_guessing(self):
        for caption in ("Уже отправлено в Украину", "Часть продана", "Пока не продано", "Продано больше половины"):
            self.assertEqual(stock.inspect(caption)["state"], "review", caption)
        self.assertEqual(stock.inspect("Цена 180 евро\nЕсть другие размеры")["sizes"], [])
    def test_update_text_and_escape(self):
        b=stock.with_stock("<b>Gucci</b>\n📦 Доставка\n📏 Размеры: придуманы", stock.inspect("Размер: M\nБелый L продан"))
        self.assertIn("❌ Продано: белый, размер L",b)
        self.assertIn("📏 Размеры: M", b)
        self.assertNotIn("придуманы",b)
        self.assertEqual(stock.with_stock(b, stock.inspect("Размер: M\nБелый L продан")), b)
    def test_source_identity(self):
        response = Mock(status_code=200, content=b'<div data-post="italianshops/88"><div class="tgme_widget_message_text">180 EUR<br>Sizes: XL</div></div>')
        with patch("stock.requests.get", return_value=response) as req:
            self.assertIsNone(stock.read_source("notourchannel/88"))
            req.assert_not_called()
            self.assertIsNone(stock.read_source("italianshops/87"))
            self.assertEqual(stock.read_source("italianshops/88"), "180 EUR\nSizes: XL")
            self.assertEqual(req.call_args.kwargs["params"], {"before":89})
    def test_publish_recheck_no_duplicate_or_unapproved_send(self):
        path = pathlib.Path(__file__).with_name("instant.py")
        root=ast.parse(path.read_text())
        node=next(x for x in root.body if isinstance(x, ast.FunctionDef) and x.name=="verify_product")
        calls=[]
        def api(*x):
            calls.append(("api", x))
            return {"ok":True}
        tg=lambda *x,**k: calls.append((x[0], k))
        old_stock=stock.inspect("Размер: M")
        body=stock.with_stock("<b>Gucci</b>\n📦 Доставка",old_stock)
        draft={"chat":1,"msg":2,"html":body,"source":"italianshops/88","sourcePrices":[180,None],"stock":old_stock}
        import requests
        env={"read_source":lambda k: "Размер: M","parse_prices":lambda s:(180,None),"inspect_stock":stock.inspect,
             "tg":tg,"api":api,"source_key":stock.source_key,"with_stock":stock.with_stock,"requests":requests}
        exec(compile(ast.Module(body=[node],type_ignores=[]),"<test>","exec"), env)
        verify = env["verify_product"]
        self.assertEqual(verify(draft,"italianshops:88"), draft)
        self.assertFalse(calls)
        env["read_source"]=lambda k: "Размер: L"
        self.assertIsNone(verify(draft,"italianshops:88"))
        self.assertEqual([x[0] for x in calls], ["editMessageCaption","api","api"])
        self.assertIn("Размеры: L", calls[0][1]["caption"])
        self.assertEqual(calls[-1][1][0], "/api/forget")
        env["read_source"]=lambda k: "❌ Продано"
        calls.clear()
        self.assertIsNone(verify(draft,"italianshops:88"))
        self.assertEqual([x[0] for x in calls], ["editMessageReplyMarkup","sendMessage"])
        env["read_source"]=lambda k: None
        calls.clear()
        self.assertIsNone(verify(draft,"italianshops:88"))
        self.assertEqual(calls[0][1][0], "/api/forget")
        self.assertEqual(calls[1][0], "editMessageReplyMarkup")

if __name__=="__main__":
    unittest.main()
