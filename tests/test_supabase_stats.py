import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from shop import stats

ENV = {
    "SUPABASE_URL": "https://example.supabase.co",
    "SUPABASE_KEY": "sb_publishable_test",
    "STATS_SECRET": "s" * 40,
}


class SupabaseStorageTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def fake_post(self, reply=None, status=200):
        def post(url, headers, body):
            self.calls.append((url, headers, body))
            return status, reply

        return post

    def test_user_and_order_go_to_supabase_with_the_secret(self):
        with mock.patch.object(stats, "_post_json", self.fake_post()):
            stats.remember_user(42, "@Buyer")
            stats.remember_invoice(
                "77", user_id=42, amount="18.75", source="cryptobot", paid=True,
                kind="stars", quantity=1000, recipient="@friend",
            )
        user_url, headers, user_body = self.calls[0]
        self.assertEqual(user_url, "https://example.supabase.co/rest/v1/rpc/shop_remember_user")
        self.assertEqual(headers["apikey"], "sb_publishable_test")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(user_body, {"p_id": 42, "p_username": "Buyer", "p_secret": "s" * 40})
        order_body = self.calls[1][2]
        self.assertEqual(order_body["p_amount"], "18.75")
        self.assertEqual(order_body["p_kind"], "stars")
        self.assertEqual(order_body["p_quantity"], 1000)
        self.assertEqual(order_body["p_recipient"], "friend")
        self.assertTrue(order_body["p_paid"])

    def test_load_state_reads_supabase(self):
        reply = {
            "users": [{"id": 1, "username": "a", "first_seen": "2026-11-04T10:00:00+00:00"}],
            "orders": [{"id": "9", "user_id": 1, "amount": "14.99", "status": "paid", "paid_at": "2026-11-04T11:00:00+00:00", "kind": "premium", "quantity": 3, "source": "card"}],
        }
        with mock.patch.object(stats, "_post_json", self.fake_post(reply)):
            users, orders = stats.load_state()
        self.assertEqual(users[0]["username"], "a")
        self.assertEqual(orders[0]["kind"], "premium")

    def test_supabase_errors_never_break_a_purchase(self):
        def broken(url, headers, body):
            raise OSError("down")

        with mock.patch.object(stats, "_post_json", broken):
            stats.remember_user(42, "buyer")
            self.assertEqual(stats.load_state(), ([], []))
        with mock.patch.object(stats, "_post_json", self.fake_post(status=401)):
            self.assertEqual(stats.load_state(), ([], []))

    def test_short_secret_keeps_sqlite(self):
        with mock.patch.dict(os.environ, {"STATS_SECRET": "short"}):
            self.assertFalse(stats.supabase_ready())


class SupabaseReportTests(unittest.TestCase):
    def test_orders_stay_on_their_own_days_when_supabase_keeps_them(self):
        orders = [
            {"id": "a", "user_id": 1, "amount": "0.94", "status": "paid", "paid_at": "2026-11-08T08:17:33+00:00", "kind": "stars", "quantity": 50, "source": "card"},
            {"id": "b", "user_id": 1, "amount": "1.88", "status": "paid", "paid_at": "2026-11-11T18:32:35+00:00", "kind": "stars", "quantity": 100, "source": "card"},
        ]
        official = {"30": {"unique_users_count": 9, "paid_invoice_count": 7, "volume": "50.00"}}
        with mock.patch.dict(os.environ, ENV):
            report = stats.build_report([], orders, official=official, now=datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc))
        month = report["periods"]["30"]
        self.assertEqual(month["orders"], 2)
        self.assertEqual(month["sum"], "2.82")
        days = {point["label"]: point["sum"] for point in month["points"] if point["orders"]}
        self.assertEqual(days, {"08.11": "0.94", "11.11": "1.88"})
        self.assertEqual(month["points"][-1]["orders"], 0)


class AdminTests(unittest.TestCase):
    def test_username_is_case_insensitive(self):
        with mock.patch.dict(os.environ, {"ADMIN_TELEGRAM_ID": ""}):
            self.assertTrue(stats.is_admin({"id": 5, "username": "BogdaN22807"}))
            self.assertFalse(stats.is_admin({"id": 5, "username": "bogdan228077"}))

    def test_pinned_id_wins_over_username(self):
        with mock.patch.dict(os.environ, {"ADMIN_TELEGRAM_ID": "555"}):
            self.assertTrue(stats.is_admin({"id": 555, "username": "renamed"}))
            self.assertFalse(stats.is_admin({"id": 6, "username": "Bogdan22807"}))


class ReportTests(unittest.TestCase):
    def test_report_splits_products_sources_and_lists_recent(self):
        users = [{"id": 1, "username": "anna", "first_seen": "2026-11-04T09:00:00+00:00"}]
        orders = [
            {"id": "a", "user_id": 1, "amount": "18.75", "status": "paid", "paid_at": "2026-11-04T10:00:00+00:00", "kind": "stars", "quantity": 1000, "source": "card", "recipient": "bob"},
            {"id": "b", "user_id": 1, "amount": "14.99", "status": "paid", "paid_at": "2026-11-04T11:00:00+00:00", "kind": "premium", "quantity": 3, "source": "cryptobot", "recipient": "anna"},
        ]
        crypto = [{"invoice_id": "c", "status": "paid", "asset": "USDT", "amount": "0.94", "paid_at": "2026-11-04T12:00:00Z",
                   "created_at": "2026-11-04T11:59:00Z", "payload": '{"order":{"kind":"stars","amount":50,"recipient":"zed","buyer_id":1}}'}]
        report = stats.build_report(users, orders, crypto=crypto, now=datetime(2026, 11, 4, 13, tzinfo=timezone.utc))
        today = report["periods"]["1"]
        self.assertEqual(today["orders"], 3)
        self.assertEqual(today["sum"], "34.68")
        self.assertEqual(today["average"], "11.56")
        self.assertEqual(today["products"]["stars"], {"orders": 2, "sum": "19.69"})
        self.assertEqual(today["products"]["premium"], {"orders": 1, "sum": "14.99"})
        self.assertEqual(today["sources"]["card"]["orders"], 1)
        self.assertEqual(today["stars"], 1050)
        recent = report["recent"]
        self.assertEqual([item["id"] for item in recent], ["c", "b", "a"])
        self.assertEqual(recent[0]["recipient"], "zed")
        self.assertEqual(recent[0]["buyer"], "anna")
        self.assertEqual(recent[2]["when"], "4 ноя, 11:00")


if __name__ == "__main__":
    unittest.main()


class CardReconcileTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_unpaid_card_orders_are_checked_with_monobank(self):
        from shop.checkout import reconcile_card_orders

        class Mono:
            def get_invoice(self, invoice_id):
                return {
                    "big": {"status": "success", "modifiedDate": "2026-11-07T16:31:02Z"},
                    "old": {"status": "expired"},
                    "slow": {"status": "processing"},
                }[invoice_id]

        orders = [
            {"id": "big", "source": "card", "status": "created", "amount": "140.63", "kind": "stars", "quantity": 7500, "user_id": 5, "created_at": "2026-11-07T16:29:40+00:00"},
            {"id": "old", "source": "card", "status": "created", "amount": "1.88", "created_at": "2026-11-07T13:33:13+00:00"},
            {"id": "slow", "source": "card", "status": "created", "amount": "0.94", "created_at": "2026-11-06T10:00:00+00:00"},
            {"id": "crypto", "source": "cryptobot", "status": "created", "amount": "0.94"},
        ]
        calls = []

        def post(url, headers, body):
            calls.append((url.rsplit("/", 1)[-1], body))
            return 200, None

        with mock.patch.object(stats, "_post_json", post):
            found = reconcile_card_orders(orders, monobank=Mono())
        self.assertEqual(found, 1)
        paid = dict(calls)["shop_remember_invoice"]
        self.assertEqual(paid["p_id"], "big")
        self.assertTrue(paid["p_paid"])
        self.assertEqual(paid["p_quantity"], 7500)
        self.assertEqual(paid["p_paid_at"], "2026-11-07T16:31:02+00:00")
        self.assertEqual(dict(calls)["shop_close_order"], {"p_id": "old", "p_status": "expired", "p_secret": "s" * 40})
        self.assertEqual([o["status"] for o in orders], ["paid", "expired", "created", "created"])
        report = stats.build_report([], orders, now=datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc))
        days = {p["label"]: p["sum"] for p in report["periods"]["all"]["points"] if p["orders"]}
        self.assertEqual(days, {"07.11": "140.63"})
        self.assertEqual(report["periods"]["all"]["stars"], 7500)
