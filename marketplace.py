"""Marketplace tools for listings, conversations and tenancies."""
from datetime import date, datetime, timezone
from urllib.parse import quote
from uuid import uuid4
import re

import click
from flask import abort, jsonify, redirect, render_template, request, session, url_for


def uid():
    return uuid4().hex


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_market_db(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS market_messages (
        id TEXT PRIMARY KEY, thread TEXT NOT NULL, sender TEXT NOT NULL,
        body TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE INDEX IF NOT EXISTS messages_thread ON market_messages(thread, created_at);
      CREATE TABLE IF NOT EXISTS market_notifications (
        id TEXT PRIMARY KEY, recipient TEXT NOT NULL, title TEXT NOT NULL,
        link TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS landlord_contacts (
        landlord_id TEXT PRIMARY KEY, phone TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS market_reviewers (landlord_id TEXT PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS property_verifications (
        room_id TEXT PRIMARY KEY, status TEXT NOT NULL, note TEXT NOT NULL, reviewed_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS tenancy_terms (
        agreement_id TEXT PRIMARY KEY, rent INTEGER NOT NULL, deposit INTEGER NOT NULL,
        move_in TEXT NOT NULL, terms TEXT NOT NULL, proposed_by TEXT NOT NULL,
        confirmed_by TEXT, updated_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS tenancy_records (
        agreement_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS rent_receipts (
        id TEXT PRIMARY KEY, agreement_id TEXT NOT NULL, amount INTEGER NOT NULL,
        paid_on TEXT NOT NULL, reference TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS market_reviews (
        id TEXT PRIMARY KEY, agreement_id TEXT NOT NULL, author TEXT NOT NULL,
        rating INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(agreement_id, author));
    """)
    columns = {r[1] for r in db.execute("PRAGMA table_info(rooms)")}
    if "availability_state" not in columns:
        db.execute("ALTER TABLE rooms ADD COLUMN availability_state TEXT NOT NULL DEFAULT 'Available'")
    db.execute("""UPDATE rooms SET verified=0 WHERE id NOT IN
                 (SELECT room_id FROM property_verifications WHERE status='Approved')""")


def add_notice(db, recipient, title, link):
    if recipient:
        db.execute("INSERT INTO market_notifications VALUES (?,?,?,?,0,?)",
                   (uid(), recipient, title, link, now()))
        pref = db.execute("SELECT * FROM suite_preferences WHERE identity=?", (recipient,)).fetchone()
        if pref and pref["sms_opt_in"] and pref["phone"]:
            db.execute("INSERT INTO sms_outbox VALUES (?,?,?,?,'Pending',?)",
                       (uid(), recipient, pref["phone"], title, now()))


def whatsapp_number(phone):
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("0"):
        digits = "263" + digits[1:]
    return digits if 8 <= len(digits) <= 15 else ""


def register_marketplace(app, get_db, current_landlord, login_required):
    def identity():
        landlord = current_landlord()
        if landlord:
            return "l:" + landlord["id"]
        email = session.get("profile", {}).get("email", "").strip().lower()
        return "r:" + email if email else None

    def parties(kind, item_id):
        db = get_db()
        if kind == "offer":
            row = db.execute("""
              SELECT o.id AS source_id, o.landlord_id, o.room_id, r.email AS renter_email,
                     h.title AS room_title, a.id AS agreement_id
              FROM offers o JOIN requests r ON r.id=o.request_id
              JOIN rooms h ON h.id=o.room_id LEFT JOIN agreements a ON a.offer_id=o.id
              WHERE o.id=?""", (item_id,)).fetchone()
        elif kind == "application":
            row = db.execute("""
              SELECT a.id AS source_id, h.landlord_id, a.room_id, a.email AS renter_email,
                     h.title AS room_title, NULL AS agreement_id
              FROM applications a JOIN rooms h ON h.id=a.room_id WHERE a.id=?""",
                             (item_id,)).fetchone()
        else:
            abort(404)
        if row is None:
            abort(404)
        row = dict(row)
        landlord_key = "l:" + (row["landlord_id"] or "")
        renter_key = "r:" + row["renter_email"].lower()
        who = identity()
        if who not in (landlord_key, renter_key):
            abort(403)
        return db, row, who, renter_key if who == landlord_key else landlord_key

    @app.template_global()
    def room_state(room_id):
        row = get_db().execute("SELECT availability_state FROM rooms WHERE id=?", (room_id,)).fetchone()
        return row[0] if row else "Available"

    @app.template_global()
    def listing_extra(room_id):
        db = get_db()
        row = db.execute("""SELECT h.availability_state, c.phone FROM rooms h
            LEFT JOIN landlord_contacts c ON c.landlord_id=h.landlord_id WHERE h.id=?""",
                         (room_id,)).fetchone()
        reviews = db.execute("""SELECT v.rating, v.body FROM market_reviews v
            JOIN agreements a ON a.id=v.agreement_id WHERE a.room_id=? AND v.author LIKE 'r:%'
            ORDER BY v.created_at DESC""", (room_id,)).fetchall()
        return {"state": row["availability_state"] if row else "Available",
                "whatsapp": whatsapp_number(row["phone"] if row else ""), "reviews": reviews}

    @app.context_processor
    def market_nav():
        who = identity()
        count = get_db().execute(
            "SELECT COUNT(*) FROM market_notifications WHERE recipient=? AND is_read=0", (who,)
        ).fetchone()[0] if who else 0
        reviewer = bool(who and who.startswith("l:") and get_db().execute(
            "SELECT 1 FROM market_reviewers WHERE landlord_id=?", (who[2:],)
        ).fetchone())
        return {"market_identity": who, "notice_count": count, "is_property_reviewer": reviewer}

    @app.route("/notifications")
    def notifications():
        who = identity()
        rows = get_db().execute(
            "SELECT * FROM market_notifications WHERE recipient=? ORDER BY rowid DESC LIMIT 200", (who,)
        ).fetchall() if who else []
        return render_template("market_notifications.html", notices=rows)

    @app.route("/notifications/read", methods=["POST"])
    def read_notifications():
        db = get_db()
        db.execute("UPDATE market_notifications SET is_read=1 WHERE recipient=?", (identity(),))
        db.commit()
        return redirect(url_for("notifications"))

    @app.route("/chat/<kind>/<item_id>", methods=["GET", "POST"])
    def market_chat(kind, item_id):
        db, row, who, other = parties(kind, item_id)
        thread = kind + ":" + item_id
        if request.method == "POST":
            body = request.form.get("body", "").strip()
            if body and len(body) <= 2000:
                db.execute("INSERT INTO market_messages VALUES (?,?,?,?,?)", (uid(), thread, who, body, now()))
                add_notice(db, other, "New message about " + row["room_title"],
                           url_for("market_chat", kind=kind, item_id=item_id))
                db.commit()
            return redirect(url_for("market_chat", kind=kind, item_id=item_id))
        messages = db.execute("SELECT * FROM market_messages WHERE thread=? ORDER BY rowid", (thread,)).fetchall()
        contact = db.execute("SELECT phone FROM landlord_contacts WHERE landlord_id=?",
                             (row["landlord_id"],)).fetchone()
        phone = contact["phone"] if contact else ""
        if who.startswith("l:"):
            if kind == "offer":
                p = db.execute("SELECT phone FROM requests r JOIN offers o ON o.request_id=r.id WHERE o.id=?",
                               (item_id,)).fetchone()
            else:
                p = db.execute("SELECT phone FROM applications WHERE id=?", (item_id,)).fetchone()
            phone = p["phone"] if p else ""
        return render_template("market_chat.html", row=row, messages=messages, who=who,
                               kind=kind, item_id=item_id, whatsapp=whatsapp_number(phone))

    @app.route("/chat/<kind>/<item_id>/messages")
    def chat_messages(kind, item_id):
        db, _, who, _ = parties(kind, item_id)
        rows = db.execute("SELECT * FROM market_messages WHERE thread=? ORDER BY rowid",
                          (kind + ":" + item_id,)).fetchall()
        return jsonify([{"body": r["body"], "mine": r["sender"] == who, "time": r["created_at"]} for r in rows])

    @app.route("/landlord/contact", methods=["GET", "POST"])
    @login_required
    def landlord_contact():
        db = get_db()
        lid = current_landlord()["id"]
        if request.method == "POST":
            phone = request.form.get("phone", "").strip()
            if phone and not whatsapp_number(phone):
                return render_template("market_contact.html", phone=phone, error="Enter a valid phone number.")
            db.execute("INSERT OR REPLACE INTO landlord_contacts VALUES (?,?)", (lid, phone))
            db.commit()
            return redirect(url_for("landlord_contact"))
        row = db.execute("SELECT phone FROM landlord_contacts WHERE landlord_id=?", (lid,)).fetchone()
        return render_template("market_contact.html", phone=row["phone"] if row else "")

    @app.route("/room/<room_id>/availability", methods=["POST"])
    @login_required
    def room_availability(room_id):
        state = request.form.get("state")
        if state not in ("Available", "Reserved", "Occupied"):
            abort(400)
        db = get_db()
        db.execute("UPDATE rooms SET availability_state=? WHERE id=? AND landlord_id=?",
                   (state, room_id, current_landlord()["id"]))
        db.commit()
        return redirect(url_for("dashboard"))

    @app.route("/room/<room_id>/verification", methods=["POST"])
    @login_required
    def request_verification(room_id):
        db = get_db()
        room = db.execute("SELECT id FROM rooms WHERE id=? AND landlord_id=?",
                          (room_id, current_landlord()["id"])).fetchone()
        if not room:
            abort(404)
        existing = db.execute("SELECT status FROM property_verifications WHERE room_id=?", (room_id,)).fetchone()
        if not existing or existing["status"] != "Approved":
            db.execute("INSERT OR REPLACE INTO property_verifications VALUES (?,'Pending','',?)", (room_id, now()))
            db.commit()
        return redirect(url_for("dashboard"))

    @app.cli.command("assign-property-reviewer")
    @click.argument("email")
    def assign_property_reviewer(email):
        db = get_db()
        row = db.execute("SELECT id FROM landlords WHERE email=? COLLATE NOCASE", (email,)).fetchone()
        if not row:
            raise click.ClickException("Create the reviewer account first.")
        db.execute("INSERT OR IGNORE INTO market_reviewers VALUES (?)", (row["id"],))
        db.commit()
        click.echo("Property reviewer assigned.")

    @app.route("/property-review-desk", methods=["GET", "POST"])
    @login_required
    def property_review_desk():
        db = get_db()
        lid = current_landlord()["id"]
        if not db.execute("SELECT 1 FROM market_reviewers WHERE landlord_id=?", (lid,)).fetchone():
            abort(403)
        if request.method == "POST":
            room_id = request.form.get("room_id", "")
            decision = request.form.get("decision", "")
            note = request.form.get("note", "").strip()
            room = db.execute("SELECT landlord_id FROM rooms WHERE id=?", (room_id,)).fetchone()
            if not room or room["landlord_id"] == lid or decision not in ("Approved", "Declined") or not note:
                abort(400)
            db.execute("INSERT OR REPLACE INTO property_verifications VALUES (?,?,?,?)",
                       (room_id, decision, note, now()))
            db.execute("UPDATE rooms SET verified=? WHERE id=?", (int(decision == "Approved"), room_id))
            add_notice(db, "l:" + (room["landlord_id"] or ""), "Property review: " + decision, "/dashboard")
            db.commit()
            return redirect(url_for("property_review_desk"))
        rows = db.execute("""SELECT h.id,h.title,h.address,h.city FROM rooms h
          JOIN property_verifications v ON v.room_id=h.id
          WHERE v.status='Pending' AND h.landlord_id<>? ORDER BY v.reviewed_at""", (lid,)).fetchall()
        return render_template("property_review_desk.html", rooms=rows)

    @app.cli.command("verification-queue")
    def verification_queue():
        for r in get_db().execute("""SELECT h.id, h.title, h.address FROM rooms h
            JOIN property_verifications v ON v.room_id=h.id WHERE v.status='Pending'"""):
            click.echo(f"{r['id']}  {r['title']}  {r['address']}")

    @app.cli.command("review-property")
    @click.argument("room_id")
    @click.option("--decision", type=click.Choice(["Approved", "Declined"]), required=True)
    @click.option("--note", required=True)
    def review_property(room_id, decision, note):
        db = get_db()
        room = db.execute("SELECT landlord_id FROM rooms WHERE id=?", (room_id,)).fetchone()
        if not room:
            raise click.ClickException("Property not found")
        db.execute("INSERT OR REPLACE INTO property_verifications VALUES (?,?,?,?)",
                   (room_id, decision, note, now()))
        db.execute("UPDATE rooms SET verified=? WHERE id=?", (int(decision == "Approved"), room_id))
        add_notice(db, "l:" + (room["landlord_id"] or ""), "Property review: " + decision, "/dashboard")
        db.commit()
        click.echo("Review recorded.")

    def agreement_access(agreement_id):
        db = get_db()
        row = db.execute("""
          SELECT a.*, o.landlord_id, r.email AS renter_email, h.title AS room_title
          FROM agreements a JOIN offers o ON o.id=a.offer_id
          JOIN requests r ON r.id=a.request_id JOIN rooms h ON h.id=a.room_id WHERE a.id=?
        """, (agreement_id,)).fetchone()
        if not row:
            abort(404)
        row = dict(row)
        who = identity()
        landlord_key = "l:" + (row["landlord_id"] or "")
        renter_key = "r:" + row["renter_email"].lower()
        if who not in (landlord_key, renter_key):
            abort(403)
        return db, row, who, renter_key if who == landlord_key else landlord_key

    @app.route("/tenancy/<agreement_id>", methods=["GET", "POST"])
    def tenancy(agreement_id):
        db, agreement, who, other = agreement_access(agreement_id)
        terms = db.execute("SELECT * FROM tenancy_terms WHERE agreement_id=?", (agreement_id,)).fetchone()
        record = db.execute("SELECT * FROM tenancy_records WHERE agreement_id=?", (agreement_id,)).fetchone()
        error = None
        if request.method == "POST":
            action = request.form.get("action")
            if action == "terms":
                try:
                    rent = int(request.form.get("rent", ""))
                    deposit = int(request.form.get("deposit", ""))
                    move_in = date.fromisoformat(request.form.get("move_in", "")).isoformat()
                    if rent < 1 or deposit < 0:
                        raise ValueError
                except ValueError:
                    error = "Enter a valid rent, deposit and move-in date."
                else:
                    db.execute("INSERT OR REPLACE INTO tenancy_terms VALUES (?,?,?,?,?,?,NULL,?)",
                               (agreement_id, rent, deposit, move_in, request.form.get("terms", "").strip(),
                                who, now()))
                    add_notice(db, other, "Tenancy terms proposed", url_for("tenancy", agreement_id=agreement_id))
            elif action == "confirm" and terms and terms["proposed_by"] != who:
                db.execute("UPDATE tenancy_terms SET confirmed_by=?, updated_at=? WHERE agreement_id=?",
                           (who, now(), agreement_id))
                add_notice(db, other, "Tenancy terms confirmed", url_for("tenancy", agreement_id=agreement_id))
            elif action == "occupy" and who.startswith("l:") and terms and terms["confirmed_by"]:
                db.execute("INSERT OR REPLACE INTO tenancy_records VALUES (?,'Occupied',?)", (agreement_id, now()))
                db.execute("UPDATE rooms SET availability_state='Occupied' WHERE id=?", (agreement["room_id"],))
                add_notice(db, other, "Move-in recorded", url_for("tenancy", agreement_id=agreement_id))
            elif action == "end" and who.startswith("l:"):
                db.execute("INSERT OR REPLACE INTO tenancy_records VALUES (?,'Ended',?)", (agreement_id, now()))
                db.execute("UPDATE rooms SET availability_state='Available' WHERE id=?", (agreement["room_id"],))
                add_notice(db, other, "Tenancy marked ended", url_for("tenancy", agreement_id=agreement_id))
            elif action == "receipt" and who.startswith("l:"):
                try:
                    amount = int(request.form.get("amount", ""))
                    paid_on = date.fromisoformat(request.form.get("paid_on", "")).isoformat()
                    if amount < 1:
                        raise ValueError
                except ValueError:
                    error = "Enter a positive amount and payment date."
                else:
                    db.execute("INSERT INTO rent_receipts VALUES (?,?,?,?,?)",
                               (uid(), agreement_id, amount, paid_on, request.form.get("reference", "").strip()))
                    add_notice(db, other, "Rent receipt recorded", url_for("tenancy", agreement_id=agreement_id))
            elif action == "review" and record:
                try:
                    rating = int(request.form.get("rating", ""))
                    if not 1 <= rating <= 5:
                        raise ValueError
                except ValueError:
                    error = "Choose a rating from 1 to 5."
                else:
                    db.execute("INSERT OR REPLACE INTO market_reviews VALUES (?,?,?,?,?,?)",
                               (uid(), agreement_id, who, rating, request.form.get("body", "").strip(), now()))
            if not error:
                db.commit()
                return redirect(url_for("tenancy", agreement_id=agreement_id))
        receipts = db.execute("SELECT * FROM rent_receipts WHERE agreement_id=? ORDER BY paid_on DESC",
                              (agreement_id,)).fetchall()
        review = db.execute("SELECT * FROM market_reviews WHERE agreement_id=? AND author=?",
                            (agreement_id, who)).fetchone()
        other_review = db.execute("SELECT * FROM market_reviews WHERE agreement_id=? AND author<>?",
                                  (agreement_id, who)).fetchone()
        return render_template("tenancy.html", a=agreement, who=who, terms=terms, record=record,
                               receipts=receipts, review=review, other_review=other_review, error=error)

    @app.route("/workspace")
    def market_workspace():
        who = identity()
        db = get_db()
        if not who:
            return render_template("market_workspace.html", items=[], income=0, who=None)
        if who.startswith("l:"):
            rows = db.execute("""SELECT a.id, h.title, a.monthly_price, t.state, o.id AS offer_id
              FROM agreements a JOIN offers o ON o.id=a.offer_id JOIN rooms h ON h.id=a.room_id
              LEFT JOIN tenancy_records t ON t.agreement_id=a.id WHERE o.landlord_id=?""", (who[2:],)).fetchall()
            income = db.execute("""SELECT COALESCE(SUM(p.amount),0) FROM rent_receipts p
              JOIN agreements a ON a.id=p.agreement_id JOIN offers o ON o.id=a.offer_id
              WHERE o.landlord_id=? AND substr(p.paid_on,1,7)=?""",
                                (who[2:], date.today().strftime("%Y-%m"))).fetchone()[0]
            income += db.execute("""SELECT COALESCE(SUM(p.amount),0) FROM bill_payments p
              JOIN rent_bills b ON b.id=p.bill_id JOIN agreements a ON a.id=b.agreement_id
              JOIN offers o ON o.id=a.offer_id WHERE o.landlord_id=? AND substr(p.paid_on,1,7)=?""",
                                 (who[2:], date.today().strftime("%Y-%m"))).fetchone()[0] / 100
            income = f"{income:.2f}"
        else:
            rows = db.execute("""SELECT a.id, h.title, a.monthly_price, t.state, o.id AS offer_id
              FROM agreements a JOIN requests r ON r.id=a.request_id JOIN offers o ON o.id=a.offer_id
              JOIN rooms h ON h.id=a.room_id LEFT JOIN tenancy_records t ON t.agreement_id=a.id
              WHERE lower(r.email)=?""", (who[2:],)).fetchall()
            income = 0
        return render_template("market_workspace.html", items=rows, income=income, who=who)
