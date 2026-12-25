"""Local tests using a temporary database and no external services."""
import os
import tempfile
import unittest
from pathlib import Path

TEMP = tempfile.TemporaryDirectory()
os.environ["TANSTAR_DB_PATH"] = str(Path(TEMP.name) / "test.db")
os.environ["TANSTAR_UPLOAD_DIR"] = str(Path(TEMP.name) / "uploads")
os.environ.pop("TANSTAR_SEED_EXAMPLES", None)

from app import app, get_db
from search_alerts import refresh_search_alerts


class SearchAlertsTest(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["profile"] = {"email": "renter@example.com"}
        with app.app_context():
            db = get_db()
            for table in ("search_seen", "saved_searches", "market_notifications", "rooms"):
                db.execute(f"DELETE FROM {table}")
            db.commit()

    def add_room(self, rid, city, price):
        db = get_db()
        db.execute("""INSERT INTO rooms
          (id,title,city,address,type,price,size_sqft,available,description,safety,lat,lng,posted_at)
          VALUES (?,?,?,?,?,?,100,'Now','Test','[]',-19.4,29.8,'2026-01-01')""",
                   (rid, "Room " + rid, city, city, "Private room", price))
        db.commit()

    def test_matching_alerts_and_deduplication(self):
        with app.app_context():
            self.add_room("existing", "Senga", 80)
        response = self.client.post("/saved-searches", data={"keyword": "Senga", "room_type": "Private room", "max_price": "100", "alerts": "on"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/saved-searches").status_code, 200)
        with app.app_context():
            db = get_db()
            self.add_room("new", "Senga", 90)
            self.add_room("expensive", "Senga", 120)
            self.add_room("elsewhere", "Mkoba", 70)
            self.assertEqual(refresh_search_alerts(db), 1)
            self.assertEqual(refresh_search_alerts(db), 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM market_notifications").fetchone()[0], 1)
            sid = db.execute("SELECT id FROM saved_searches").fetchone()[0]
        self.assertEqual(self.client.post("/saved-searches/" + sid, data={"action": "toggle"}).status_code, 302)
        self.assertEqual(self.client.post("/saved-searches/" + sid, data={"action": "delete"}).status_code, 302)

    def test_invalid_and_no_profile(self):
        self.assertEqual(self.client.post("/saved-searches", data={"max_price": "-1"}).status_code, 400)
        visitor = app.test_client()
        self.assertEqual(visitor.get("/saved-searches").status_code, 200)
        self.assertEqual(visitor.post("/saved-searches", data={}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
