"""Offline regression tests for early preparation and private delivery recovery."""
import os
import io
from contextlib import redirect_stdout
import unittest
from unittest.mock import patch

import collect_suppliers as suppliers
import delivery
import instant
import euro_draft


class State:
    def __init__(self):
        self.data = {}
        self.reject_receipt = False

    def request(self, path, body=None):
        if path == "/api/state":
            return {"lana": 42}
        if path.startswith("/api/dec?"):
            return {}
        if "?key=" in path:
            return self.data.get(path.split("?key=", 1)[1], {"missing": True})
        if path == "/api/idraft":
            if self.reject_receipt and body["key"].startswith("receipt:"):
                return {"ok": False}
            self.data[body["key"]] = dict(body)
            return {"ok": True}
        raise AssertionError(path)


class Journal(unittest.TestCase):
    def test_confirmed_receipt_is_reused_and_recipient_is_independent(self):
        state = State()
        called = []
        def send(recipient):
            called.append(recipient)
            return {"message_id": recipient, "chat": {"id": recipient}}
        delivery.send_once(state.request, lambda: send(41), "product", 41)
        assert delivery.send_once(state.request, lambda: send(41), "product", 41)["_reused"]
        delivery.send_once(state.request, lambda: send(42), "product", 42)
        self.assertEqual(called, [41, 42])

    def test_connection_lost_is_not_replayed(self):
        state = State()
        called = []
        def send():
            called.append(True)
            raise TimeoutError
        with self.assertRaises(TimeoutError):
            delivery.send_once(state.request, send, "product", 41)
        with self.assertRaisesRegex(RuntimeError, "reconciliation"):
            delivery.send_once(state.request, send, "product", 41)
        self.assertEqual(called, [True])

    def test_telegram_ok_but_receipt_write_fails_no_replay(self):
        state = State()
        state.reject_receipt = True
        called = []
        def send():
            called.append(True)
            return {"message_id": 100}
        with self.assertRaisesRegex(RuntimeError, "save Telegram"):
            delivery.send_once(state.request, send, "copy", 42)
        with self.assertRaisesRegex(RuntimeError, "reconciliation"):
            delivery.send_once(state.request, send, "copy", 42)
        self.assertEqual(called, [True])

    def test_photo_receipt_survives_business_draft_write_failure(self):
        state = State()
        prepared = ({"key": "supplier:1", "chat": 41}, "caption", {},
                    ("sendPhoto", "photo", "card.jpg", b"fixture", "image/jpeg"), None)
        calls = []
        def tg(method, **params):
            calls.append(method)
            return {"message_id": 2, "chat": {"id": 41}, "photo": [{"file_id": "file"}]}
        def with_failure(path, body=None):
            if body and body["key"] == "supplier:1":
                return {"ok": False}
            return state.request(path, body)
        with patch.object(instant, "tg", tg), patch.object(instant, "api", with_failure):
            with self.assertRaisesRegex(RuntimeError, "save delivered"):
                instant.deliver_prepared(prepared)
        with patch.object(instant, "tg", tg), patch.object(instant, "api", state.request):
            recovered = instant.deliver_prepared(prepared)
        self.assertTrue(recovered["_reused"])
        self.assertEqual(recovered["file_id"], "file")
        self.assertEqual(calls, ["sendPhoto"])


class Greeting(unittest.TestCase):
    def test_owner_unknown_does_not_block_manager_and_is_not_replayed(self):
        state = State()
        attempts = []
        def send(method, **params):
            if method == "sendMessage":
                chat = params["chat_id"]
                attempts.append(chat)
                if chat == 41:
                    raise TimeoutError
                return {"chat": {"id": chat}, "message_id": 42}
            assert method == "editMessageText" and params["chat_id"] == 42
        with patch.dict(os.environ, EURO_SEND_FROM="0", EURO_SEND_UNTIL="0"), \
             patch.multiple(euro_draft, OWNER=41, api=state.request, tg=send, rate_text=lambda day: "fixture"):
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "incomplete"):
                    euro_draft.send()
        self.assertEqual(attempts, [41, 42])


class EarlyCollection(unittest.TestCase):
    SLOT = 1797660000  # 2026-12-19 06:00 UTC

    def test_prepares_and_refreshes_before_sending(self):
        import datetime as dt
        slot = int(dt.datetime(2026, 12, 19, 6, tzinfo=dt.timezone.utc).timestamp())
        clock = [slot - 60 * 60]
        state = State()
        stages = []
        sent = []
        state.data["source:1"] = {"missing": True}
        def fetch(channel, cutoff):
            self.assertEqual(cutoff, slot - 48 * 3600)
            if channel == "source":
                yield {"srcMsg": 1, "text": "old" if clock[0] < slot - 200 else "new"}, []
            else:
                raise ConnectionError
        def prepare(post, loader, *, stage, price_review):
            stages.append((clock[0], post["text"]))
            stage(({"key": "source:1", "chat": 41}, post["text"], {}, None, None))
        def deliver(draft):
            self.assertEqual(clock[0], slot)
            self.assertEqual(draft[1], "new")
            return {"key": "source:1", "msg": 1, "chat": 41}
        def tg(method, **kwargs):
            self.assertGreaterEqual(clock[0], slot)
            sent.append((method, kwargs["chat_id"], kwargs.get("text")))
            return {"chat": {"id": kwargs["chat_id"]}, "message_id": len(sent)}
        with patch.dict(os.environ, SUPPLIER_SLOT_AT=str(slot*1000), SUPPLIER_EARLY_PREP="1"), \
             patch("time.time", side_effect=lambda: clock[0]), patch("time.sleep", side_effect=lambda sec: clock.__setitem__(0, clock[0]+sec)), \
             patch.multiple(suppliers, OWNER=41, CHANNELS=("source","other"), api=state.request,
                            posts=fetch, make_draft=prepare, deliver_prepared=deliver, tg=tg):
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                suppliers.collect()
        self.assertEqual(stages, [(slot - 1200, "old"), (slot - 180, "new")])
        self.assertEqual([x[1] for x in sent], [42, 41, 42])
        self.assertIn("неполная", sent[-1][2])

    def test_stale_dispatch_sends_nothing(self):
        import datetime as dt
        slot = int(dt.datetime(2026, 12, 19, 6, tzinfo=dt.timezone.utc).timestamp())
        with patch.dict(os.environ, SUPPLIER_SLOT_AT=str(slot*1000), SUPPLIER_EARLY_PREP="1"), \
             patch("time.time", return_value=slot+301), patch.object(suppliers,"tg") as send:
            suppliers.collect()
        send.assert_not_called()



class RecipientDiagnostics(unittest.TestCase):
    def test_receipt_labels_and_failure_stage_without_resend(self):
        state = State()
        key = "italianshops:123"
        batch = {"posts": {key: ("prepared",)}, "failed": set(), "failed_items": set(), "price_reviews": {}}
        copied = []
        def owner_delivery(prepared):
            d = {"key": key, "chat": 41, "msg": 100}
            state.data[key] = d
            return d
        def telegram(method, **params):
            if method == "copyMessage":
                copied.append(True)
                raise ConnectionError
            return {"chat": {"id": params["chat_id"]}, "message_id": 121}
        out = io.StringIO()
        with patch.dict(os.environ, SUPPLIER_SLOT_AT=""), patch.multiple(
                suppliers, OWNER=41, api=state.request, tg=telegram, deliver_prepared=owner_delivery), redirect_stdout(out):
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "incomplete"):
                    suppliers.deliver_collection(batch)
        text = out.getvalue()
        self.assertIn("Supplier owner card accepted: " + key, text)
        self.assertIn("Supplier card incomplete: ConnectionError; source=" + key + "; stage=manager_copy", text)
        self.assertIn("Supplier card incomplete: RuntimeError; source=" + key + "; stage=manager_copy", text)
        self.assertEqual(len(copied), 1)
        self.assertNotIn("Supplier manager card accepted", text)

    def test_manager_card_receipt_logged_separately(self):
        state = State()
        key = "italianshops:124"
        state.data[key] = {"key": key, "chat": 41, "msg": 101}
        batch = {"posts": {key: None}, "failed": set(), "failed_items": set(), "price_reviews": {}}
        def telegram(method, **params):
            return {"chat": {"id": params["chat_id"]}, "message_id": 123}
        out = io.StringIO()
        with patch.dict(os.environ, SUPPLIER_SLOT_AT=""), patch.multiple(
                suppliers, OWNER=41, api=state.request, tg=telegram), redirect_stdout(out):
            suppliers.deliver_collection(batch)
        self.assertEqual(state.data[key]["supplier_copy"], 123)
        self.assertIn("Supplier manager card accepted: " + key, out.getvalue())
        self.assertNotIn("Supplier owner card accepted:", out.getvalue())


if __name__ == "__main__":
    unittest.main()
