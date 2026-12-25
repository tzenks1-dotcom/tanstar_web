"""Local tests for payment bookkeeping and SMS delivery. No provider calls."""
import os
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

from provider_services import init_connected_db, reconcile, deliver_sms


class ConnectedTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          CREATE TABLE rent_bills (id TEXT PRIMARY KEY, amount INTEGER);
          CREATE TABLE bill_payments (id TEXT PRIMARY KEY, bill_id TEXT, amount INTEGER,
            paid_on TEXT, reference TEXT, method TEXT);
          CREATE TABLE sms_outbox (id TEXT PRIMARY KEY, recipient TEXT, phone TEXT,
            body TEXT, status TEXT, created_at TEXT);
          CREATE TABLE suite_preferences (identity TEXT PRIMARY KEY, phone TEXT, sms_opt_in INTEGER);
          INSERT INTO rent_bills VALUES ('bill',15500);
        """)
        init_connected_db(self.db)
        self.db.execute("INSERT INTO online_payments VALUES ('pay','bill',15500,'Pending','poll','', 'today')")
        self.db.commit()

    def tearDown(self):
        self.db.close()

    @patch("provider_services.paynow_client")
    def test_paid_once(self, client):
        client.return_value.check_transaction_status.return_value = SimpleNamespace(
            paid=True, reference="pay", amount=155.0)
        reconcile(self.db, "pay")
        reconcile(self.db, "pay")
        self.assertEqual(self.db.execute("SELECT SUM(amount) FROM bill_payments").fetchone()[0], 15500)
        self.assertEqual(self.db.execute("SELECT status FROM online_payments").fetchone()[0], "Paid")
        self.assertEqual(client.return_value.check_transaction_status.call_count, 1)

    @patch("provider_services.paynow_client")
    def test_amount_mismatch_goes_to_review(self, client):
        client.return_value.check_transaction_status.return_value = SimpleNamespace(
            paid=True, reference="pay", amount=1.0)
        reconcile(self.db, "pay")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM bill_payments").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT status FROM online_payments").fetchone()[0], "Review")

    @patch("provider_services.paynow_client")
    def test_pending_remains_pending(self, client):
        client.return_value.check_transaction_status.return_value = SimpleNamespace(paid=False)
        reconcile(self.db, "pay")
        self.assertEqual(self.db.execute("SELECT status FROM online_payments").fetchone()[0], "Pending")

    @patch.dict(os.environ, {"TWILIO_ACCOUNT_SID":"test", "TWILIO_AUTH_TOKEN":"test",
                             "TWILIO_FROM_NUMBER":"Tanstar"})
    @patch("twilio.rest.Client")
    def test_sms_opt_in(self, client):
        self.db.executescript("""
          INSERT INTO suite_preferences VALUES ('r:a','0771111111',1);
          INSERT INTO sms_outbox VALUES ('one','r:a','0771111111','Hello','Pending','1');
          INSERT INTO sms_outbox VALUES ('two','r:b','0772222222','Hello','Pending','2');
        """)
        client.return_value.messages.create.return_value = SimpleNamespace(sid="example")
        self.assertEqual(deliver_sms(self.db), 1)
        self.assertEqual(client.return_value.messages.create.call_args.kwargs["to"], "+263771111111")
        statuses = dict(self.db.execute("SELECT id,status FROM sms_outbox").fetchall())
        self.assertEqual(statuses, {"one":"Sent", "two":"Cancelled"})


if __name__ == "__main__":
    unittest.main()
