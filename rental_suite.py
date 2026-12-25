"""Rental operations and marketplace administration."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from calendar import monthrange
from pathlib import Path
from uuid import uuid4
import json
import re

import click
from flask import abort, jsonify, redirect, render_template, request, session, url_for, send_file
from io import BytesIO
from translations import TRANSLATIONS
from marketplace import add_notice, now, uid
from property_photos import prepare_photos, UPLOAD_DIR

LANG = {
 "sn": {"Explore":"Ongorora","Request a room":"Kumbira imba","My activity":"Zvandakaita",
        "Nearby requests":"Zvikumbiro zviri pedyo","Workspace":"Nzvimbo yangu","Alerts":"Zviziviso",
        "Landlord login":"Pinda semuridzi","List a room":"Isa imba","Search rooms":"Tsvaga dzimba",
        "Available rentals":"Dzimba dziripo","Location or keyword":"Nzvimbo","Room type":"Rudzi rweimba",
        "Max rent / month":"Rendi yepamusoro pamwedzi","Saved":"Dzakachengetwa","Preferences":"Zvaunoda"},
 "nd": {"Explore":"Hlola","Request a room":"Cela indlu","My activity":"Engikwenzileyo",
        "Nearby requests":"Izicelo eziseduze","Workspace":"Indawo yami","Alerts":"Izaziso",
        "Landlord login":"Ngena njengomnikazi","List a room":"Faka indlu","Search rooms":"Dinga izindlu",
        "Available rentals":"Izindlu ezikhona","Location or keyword":"Indawo","Room type":"Umhlobo wendlu",
        "Max rent / month":"Irent ephezulu ngenyanga","Saved":"Okugciniweyo","Preferences":"Okukhethayo"}
}


def cents(value, allow_zero=False):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero) or amount > 10000000:
            raise ValueError
        if amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return int(amount * 100)
    except (InvalidOperation, TypeError):
        raise ValueError("Enter a valid amount.") from None


def money(n):
    return f"{n / 100:.2f}"


def init_suite_db(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS saved_properties (
        identity TEXT NOT NULL, room_id TEXT NOT NULL, PRIMARY KEY(identity,room_id));
      CREATE TABLE IF NOT EXISTS saved_profiles (identity TEXT PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS suite_admins (landlord_id TEXT PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS suite_preferences (
        identity TEXT PRIMARY KEY, language TEXT NOT NULL, low_data INTEGER NOT NULL,
        sms_opt_in INTEGER NOT NULL, phone TEXT NOT NULL, avatar TEXT);
      CREATE TABLE IF NOT EXISTS listing_details (
        room_id TEXT PRIMARY KEY, furnished INTEGER NOT NULL, water INTEGER NOT NULL,
        electricity INTEGER NOT NULL, student INTEGER NOT NULL, moderation TEXT NOT NULL DEFAULT 'Published',
        featured_until TEXT, notes TEXT);
      CREATE TABLE IF NOT EXISTS maintenance (
        id TEXT PRIMARY KEY, agreement_id TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
        photos TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS inspections (
        id TEXT PRIMARY KEY, agreement_id TEXT NOT NULL, kind TEXT NOT NULL,
        notes TEXT NOT NULL, photos TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS renewals (
        id TEXT PRIMARY KEY, agreement_id TEXT NOT NULL, end_date TEXT NOT NULL,
        rent_cents INTEGER NOT NULL, proposed_by TEXT NOT NULL, confirmed_by TEXT);
      CREATE TABLE IF NOT EXISTS moveouts (
        agreement_id TEXT PRIMARY KEY, moved_on TEXT NOT NULL, deposit_cents INTEGER NOT NULL,
        refund_cents INTEGER NOT NULL, status TEXT NOT NULL, notes TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS rent_bills (
        id TEXT PRIMARY KEY, agreement_id TEXT NOT NULL, period TEXT NOT NULL,
        due_on TEXT NOT NULL, amount INTEGER NOT NULL, UNIQUE(agreement_id,period));
      CREATE TABLE IF NOT EXISTS bill_payments (
        id TEXT PRIMARY KEY, bill_id TEXT NOT NULL, amount INTEGER NOT NULL,
        paid_on TEXT NOT NULL, reference TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS reminder_log (key TEXT PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS sms_outbox (
        id TEXT PRIMARY KEY, recipient TEXT NOT NULL, phone TEXT NOT NULL, body TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Pending', created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS support_tickets (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
        body TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS ticket_replies (
        id TEXT PRIMARY KEY, ticket_id TEXT NOT NULL, author TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS platform_plans (
        landlord_id TEXT PRIMARY KEY, plan TEXT NOT NULL, until_date TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS platform_revenue (
        id TEXT PRIMARY KEY, landlord_id TEXT NOT NULL, amount INTEGER NOT NULL,
        paid_on TEXT NOT NULL, reference TEXT NOT NULL);
    """)
    for table, column, definition in [
        ("renewals", "confirmed_on", "TEXT"),
        ("bill_payments", "method", "TEXT NOT NULL DEFAULT 'Other'")]:
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    db.execute("""CREATE TABLE IF NOT EXISTS deposit_refunds (
      agreement_id TEXT PRIMARY KEY, amount INTEGER NOT NULL, paid_on TEXT NOT NULL, reference TEXT NOT NULL)""")


def store_images(files, limit=3):
    prepared = prepare_photos(files, limit)
    if prepared:
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    names = []
    for image in prepared:
        name = uid() + ".jpg"
        (UPLOAD_DIR / name).write_bytes(image)
        names.append(name)
    return json.dumps(names)


def register_suite(app, get_db, current_landlord, login_required):
    def actor():
        ll = current_landlord()
        if ll:
            return "l:" + ll["id"]
        email = session.get("profile", {}).get("email", "").strip().lower()
        return "r:" + email if email else None

    def admin():
        who = actor()
        return bool(who and who.startswith("l:") and get_db().execute(
            "SELECT 1 FROM suite_admins WHERE landlord_id=?", (who[2:],)).fetchone())

    def require_admin():
        if not admin():
            abort(403)

    def require_actor():
        who = actor()
        if not who:
            abort(403)
        return who

    def agreement_info(aid):
        db = get_db()
        row = db.execute("""SELECT a.*, o.landlord_id, r.email AS renter_email, h.title
          FROM agreements a JOIN offers o ON o.id=a.offer_id JOIN requests r ON r.id=a.request_id
          JOIN rooms h ON h.id=a.room_id WHERE a.id=?""", (aid,)).fetchone()
        if not row:
            abort(404)
        row = dict(row)
        ll, renter = "l:" + (row["landlord_id"] or ""), "r:" + row["renter_email"].lower()
        who = require_actor()
        if who not in (ll, renter):
            abort(403)
        return db, row, who, renter if who == ll else ll

    def notify(db, who, title, link):
        add_notice(db, who, title, link)

    LANG["sn"].update({
      "Rental tools":"Zvishandiso zvekurenda", "Preferences":"Zvaunoda",
      "Support & disputes":"Rubatsiro nemakakatanwa", "Recently viewed":"Zvichangobva kuonekwa",
      "Compare properties":"Enzanisa dzimba", "Maintenance requests":"Zvikumbiro zvekugadzirisa",
      "Rent schedule":"Hurongwa hwerendi", "Property inspections":"Kuongorora dzimba",
      "Lease renewals":"Kuvandudza zvibvumirano", "Move-out & deposit":"Kubuda nedhipoziti",
      "Save preferences":"Chengeta zvaunoda", "Rental management":"Kutarisira rendi",
      "Platform administration":"Kutarisira chikuva", "Landlord plans":"Zvirongwa zvevaridzi"
    })
    LANG["nd"].update({
      "Rental tools":"Amathuluzi okuqhatsha", "Preferences":"Okukhethayo",
      "Support & disputes":"Uncedo lezingxabano", "Recently viewed":"Okusanda kubonwa",
      "Compare properties":"Qathanisa izindlu", "Maintenance requests":"Izicelo zokulungisa",
      "Rent schedule":"Uhlelo lwerenti", "Property inspections":"Ukuhlola izindlu",
      "Lease renewals":"Ukuvuselela izivumelwano", "Move-out & deposit":"Ukuphuma lediphozithi",
      "Save preferences":"Gcina okukhethayo", "Rental management":"Ukuphatha ukuqhatsha",
      "Platform administration":"Ukuphathwa kwenkundla", "Landlord plans":"Izinhlelo zabanikazi"
    })

    @app.template_global()
    def tr(text):
        lang = session.get("suite_language", "en")
        return TRANSLATIONS.get(lang, {}).get(text, LANG.get(lang, {}).get(text, text))

    @app.context_processor
    def suite_context():
        who = actor()
        if who and "suite_language" not in session:
            pref = get_db().execute("SELECT language,low_data FROM suite_preferences WHERE identity=?", (who,)).fetchone()
            if pref:
                session["suite_language"] = pref["language"]
                session["suite_low_data"] = bool(pref["low_data"])
        language = session.get("suite_language", "en")
        return {"suite_admin": admin(), "low_data": session.get("suite_low_data", False),
                "suite_language": language, "translation_data": TRANSLATIONS.get(language, {}),
                "has_market_identity": bool(who)}

    @app.cli.command("assign-platform-admin")
    @click.argument("email")
    def assign_admin(email):
        db = get_db()
        row = db.execute("SELECT id FROM landlords WHERE email=? COLLATE NOCASE", (email,)).fetchone()
        if not row:
            raise click.ClickException("Create the operator account first.")
        db.execute("INSERT OR IGNORE INTO suite_admins VALUES (?)", (row["id"],))
        db.commit()
        click.echo("Administrator assigned.")

    @app.route("/service-worker.js")
    def suite_worker():
        return app.send_static_file("service-worker.js")

    @app.route("/rental-tools")
    def suite_home():
        who = actor()
        db = get_db()
        rows = []
        if who and who.startswith("l:"):
            rows = db.execute("""SELECT a.id,h.title,t.state FROM agreements a
              JOIN offers o ON o.id=a.offer_id JOIN rooms h ON h.id=a.room_id
              LEFT JOIN tenancy_records t ON t.agreement_id=a.id WHERE o.landlord_id=?""", (who[2:],)).fetchall()
        elif who:
            rows = db.execute("""SELECT a.id,h.title,t.state FROM agreements a
              JOIN requests r ON r.id=a.request_id JOIN rooms h ON h.id=a.room_id
              LEFT JOIN tenancy_records t ON t.agreement_id=a.id WHERE lower(r.email)=?""", (who[2:],)).fetchall()
        return render_template("suite_home.html", who=who, agreements=rows)

    @app.route("/recent")
    def recent_page():
        return render_template("recent.html")

    @app.cli.command("sms-outbox")
    def sms_outbox():
        for row in get_db().execute("SELECT * FROM sms_outbox WHERE status='Pending' ORDER BY created_at"):
            click.echo(f"{row['id']}  {row['phone']}  {row['body']}")

    @app.cli.command("mark-sms-sent")
    @click.argument("message_id")
    def mark_sms_sent(message_id):
        db = get_db()
        db.execute("UPDATE sms_outbox SET status='Sent' WHERE id=?", (message_id,))
        db.commit()
        click.echo("Outbox record updated.")

    @app.route("/api/saved-properties", methods=["GET","POST"])
    def saved_properties():
        who = require_actor()
        db = get_db()
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            if data.get("action") == "import":
                exists = db.execute("SELECT 1 FROM saved_profiles WHERE identity=?", (who,)).fetchone()
                if not exists:
                    for rid in data.get("ids", [])[:200]:
                        if isinstance(rid, str):
                            db.execute("""INSERT OR IGNORE INTO saved_properties
                              SELECT ?, id FROM rooms WHERE id=?""", (who, rid))
            elif data.get("action") in ("save", "remove"):
                rid = data.get("room_id", "")
                if data["action"] == "save":
                    db.execute("INSERT OR IGNORE INTO saved_properties SELECT ?,id FROM rooms WHERE id=?", (who, rid))
                else:
                    db.execute("DELETE FROM saved_properties WHERE identity=? AND room_id=?", (who, rid))
            else:
                abort(400)
            db.execute("INSERT OR IGNORE INTO saved_profiles VALUES (?)", (who,))
            db.commit()
        ids = [r[0] for r in db.execute("SELECT room_id FROM saved_properties WHERE identity=?", (who,))]
        initialized = bool(db.execute("SELECT 1 FROM saved_profiles WHERE identity=?", (who,)).fetchone())
        return jsonify({"ids": ids, "initialized": initialized})

    @app.route("/preferences", methods=["GET","POST"])
    def suite_preferences():
        db = get_db()
        who = actor()
        pref = db.execute("SELECT * FROM suite_preferences WHERE identity=?", (who,)).fetchone() if who else None
        error = None
        if request.method == "POST":
            lang = request.form.get("language", "en")
            if lang not in ("en","sn","nd"):
                abort(400)
            low = int(request.form.get("low_data") == "on")
            phone = request.form.get("phone", "").strip()
            sms = int(request.form.get("sms") == "on")
            avatar = pref["avatar"] if pref else None
            try:
                images = store_images(request.files.getlist("avatar"), 1) if who else "[]"
                names = json.loads(images)
                if names:
                    avatar = names[0]
            except ValueError as exc:
                error = str(exc)
            if not error:
                session["suite_language"], session["suite_low_data"] = lang, bool(low)
                if who:
                    db.execute("INSERT OR REPLACE INTO suite_preferences VALUES (?,?,?,?,?,?)",
                               (who, lang, low, sms, phone, avatar))
                    db.commit()
                return redirect(url_for("suite_preferences"))
        return render_template("suite_preferences.html", pref=pref, who=who, error=error)

    @app.route("/suite/property/<room_id>", methods=["GET","POST"])
    @login_required
    def listing_options(room_id):
        db = get_db()
        room = db.execute("SELECT * FROM rooms WHERE id=? AND landlord_id=?",
                          (room_id, current_landlord()["id"])).fetchone()
        if not room:
            abort(404)
        details = db.execute("SELECT * FROM listing_details WHERE room_id=?", (room_id,)).fetchone()
        if request.method == "POST":
            flags = [int(request.form.get(k) == "on") for k in ("furnished","water","electricity","student")]
            db.execute("""INSERT INTO listing_details (room_id,furnished,water,electricity,student)
              VALUES (?,?,?,?,?) ON CONFLICT(room_id) DO UPDATE SET furnished=excluded.furnished,
              water=excluded.water,electricity=excluded.electricity,student=excluded.student""", (room_id,*flags))
            db.commit()
            return redirect(url_for("dashboard"))
        return render_template("listing_options.html", room=room, details=details)

    @app.route("/api/discovery-details")
    def discovery_details():
        db = get_db()
        rows = db.execute("""SELECT h.id, COALESCE(d.furnished,0) furnished, COALESCE(d.water,0) water,
          COALESCE(d.electricity,0) electricity, COALESCE(d.student,0) student, d.featured_until
          FROM rooms h LEFT JOIN listing_details d ON d.room_id=h.id
          WHERE COALESCE(d.moderation,'Published')='Published'""").fetchall()
        return jsonify({r["id"]: dict(r) for r in rows})

    @app.route("/compare")
    def compare():
        ids = list(dict.fromkeys(request.args.getlist("id")))[:4]
        db = get_db()
        rows = []
        for rid in ids:
            row = db.execute("""SELECT h.*, d.furnished,d.water,d.electricity,d.student
              FROM rooms h LEFT JOIN listing_details d ON d.room_id=h.id WHERE h.id=?""", (rid,)).fetchone()
            if row:
                rows.append(row)
        return render_template("compare.html", rooms=rows)

    @app.route("/suite/tenancy/<aid>", methods=["GET","POST"])
    def rental_operations(aid):
        db, a, who, other = agreement_info(aid)
        record = db.execute("SELECT * FROM tenancy_records WHERE agreement_id=?", (aid,)).fetchone()
        terms = db.execute("SELECT * FROM tenancy_terms WHERE agreement_id=?", (aid,)).fetchone()
        error = None
        if request.method == "POST":
            action = request.form.get("action")
            try:
                if action == "maintenance":
                    title, body = request.form.get("title","").strip(), request.form.get("body","").strip()
                    if not title or not body:
                        raise ValueError("Add a title and description.")
                    photos = store_images(request.files.getlist("photos"))
                    db.execute("INSERT INTO maintenance VALUES (?,?,?,?,?,'Open',?)",
                               (uid(), aid, title, body, photos, now()))
                    notify(db, other, "Maintenance request: " + title, url_for("rental_operations", aid=aid))
                elif action == "maintenance_status" and who.startswith("l:"):
                    status = request.form.get("status")
                    if status not in ("Open","In progress","Resolved"):
                        raise ValueError("Choose a status.")
                    db.execute("UPDATE maintenance SET status=? WHERE id=? AND agreement_id=?",
                               (status, request.form.get("id"), aid))
                    notify(db, other, "Maintenance updated", url_for("rental_operations", aid=aid))
                elif action == "inspection":
                    kind = request.form.get("kind")
                    if kind not in ("Move-in","Routine","Move-out"):
                        raise ValueError("Choose an inspection type.")
                    photos = store_images(request.files.getlist("photos"))
                    db.execute("INSERT INTO inspections VALUES (?,?,?,?,?,?)",
                               (uid(), aid, kind, request.form.get("notes","").strip(), photos, now()))
                    notify(db, other, "Inspection recorded", url_for("rental_operations", aid=aid))
                elif action == "renew":
                    end = date.fromisoformat(request.form.get("end_date","")).isoformat()
                    rent = cents(request.form.get("rent"))
                    db.execute("INSERT INTO renewals (id,agreement_id,end_date,rent_cents,proposed_by) VALUES (?,?,?,?,?)", (uid(), aid, end, rent, who))
                    notify(db, other, "Lease renewal proposed", url_for("rental_operations", aid=aid))
                elif action == "confirm_renewal":
                    changed = db.execute("UPDATE renewals SET confirmed_by=?,confirmed_on=? WHERE id=? AND agreement_id=? AND proposed_by<>? AND confirmed_by IS NULL",
                               (who, date.today().isoformat(), request.form.get("id"), aid, who)).rowcount
                    if changed:
                        renewal = db.execute("SELECT rent_cents FROM renewals WHERE id=?", (request.form.get("id"),)).fetchone()
                        db.execute("""UPDATE rent_bills SET amount=? WHERE agreement_id=? AND due_on>=?
                          AND id NOT IN (SELECT bill_id FROM bill_payments)""",
                                   (renewal[0], aid, date.today().isoformat()))
                    notify(db, other, "Lease renewal updated", url_for("rental_operations", aid=aid))
                elif action == "moveout":
                    moved = date.fromisoformat(request.form.get("moved_on","")).isoformat()
                    dep = cents(request.form.get("deposit","0"), True)
                    refund = cents(request.form.get("refund","0"), True)
                    if refund > dep:
                        raise ValueError("Refund cannot exceed the recorded deposit.")
                    db.execute("INSERT OR REPLACE INTO moveouts VALUES (?,?,?,?,?,?)",
                               (aid, moved, dep, refund, "Proposed", request.form.get("notes","")))
                    notify(db, other, "Move-out and deposit statement proposed", url_for("rental_operations", aid=aid))
                elif action == "confirm_moveout" and who.startswith("l:"):
                    db.execute("UPDATE moveouts SET status='Recorded' WHERE agreement_id=?", (aid,))
                    db.execute("UPDATE tenancy_records SET state='Ended',updated_at=? WHERE agreement_id=?", (now(),aid))
                    db.execute("UPDATE rooms SET availability_state='Available' WHERE id=?", (a["room_id"],))
                    notify(db, other, "Move-out recorded", url_for("rental_operations", aid=aid))
                elif action == "refund" and who.startswith("l:"):
                    statement = db.execute("SELECT * FROM moveouts WHERE agreement_id=?", (aid,)).fetchone()
                    if not statement or statement["status"] != "Recorded":
                        raise ValueError("Record the move-out first.")
                    paid = date.fromisoformat(request.form.get("paid_on","")).isoformat()
                    db.execute("INSERT OR REPLACE INTO deposit_refunds VALUES (?,?,?,?)",
                               (aid, statement["refund_cents"], paid, request.form.get("reference","")))
                    notify(db, other, "Deposit refund recorded", url_for("rental_operations", aid=aid))
                elif action == "bill_payment" and who.startswith("l:"):
                    bill = db.execute("SELECT * FROM rent_bills WHERE id=? AND agreement_id=?",
                                      (request.form.get("bill_id"), aid)).fetchone()
                    if not bill:
                        raise ValueError("Bill not found.")
                    amount = cents(request.form.get("amount"))
                    paid = date.fromisoformat(request.form.get("paid_on","")).isoformat()
                    received = db.execute("SELECT COALESCE(SUM(amount),0) FROM bill_payments WHERE bill_id=?",
                                          (bill["id"],)).fetchone()[0]
                    if amount > bill["amount"] - received:
                        raise ValueError("Payment exceeds the outstanding balance.")
                    method = request.form.get("method", "Other")
                    if method not in ("EcoCash","Bank","Cash","Other"):
                        raise ValueError("Choose a payment method.")
                    db.execute("INSERT INTO bill_payments (id,bill_id,amount,paid_on,reference,method) VALUES (?,?,?,?,?,?)",
                               (uid(), bill["id"], amount, paid, request.form.get("reference",""), method))
                    notify(db, other, "Rent payment recorded", url_for("rental_operations", aid=aid))
                else:
                    raise ValueError("Choose a valid action.")
            except (ValueError, TypeError) as exc:
                error = str(exc) or "Check the entered details."
            if not error:
                db.commit()
                return redirect(url_for("rental_operations", aid=aid))
        generate_bills(db, aid)
        db.commit()
        def rows(sql):
            return db.execute(sql, (aid,)).fetchall()
        maintenance = rows("SELECT * FROM maintenance WHERE agreement_id=? ORDER BY rowid DESC")
        inspections = rows("SELECT * FROM inspections WHERE agreement_id=? ORDER BY rowid DESC")
        renewals = rows("SELECT * FROM renewals WHERE agreement_id=? ORDER BY rowid DESC")
        moveout = db.execute("SELECT * FROM moveouts WHERE agreement_id=?", (aid,)).fetchone()
        bills = rows("""SELECT b.*, COALESCE((SELECT SUM(p.amount) FROM bill_payments p WHERE p.bill_id=b.id),0) paid
          FROM rent_bills b WHERE agreement_id=? ORDER BY period DESC""")
        payments = rows("""SELECT p.*, b.period FROM bill_payments p JOIN rent_bills b ON b.id=p.bill_id
          WHERE b.agreement_id=? ORDER BY p.paid_on DESC""")
        refund = db.execute("SELECT * FROM deposit_refunds WHERE agreement_id=?", (aid,)).fetchone()
        return render_template("rental_operations.html", a=a, who=who, record=record, terms=terms, refund=refund,
                               maintenance=maintenance, inspections=inspections, renewals=renewals,
                               moveout=moveout, bills=bills, payments=payments, money=money,
                               photos=json.loads, error=error)

    def generate_bills(db, aid=None):
        sql = """SELECT a.id, t.rent, t.move_in FROM agreements a JOIN tenancy_terms t ON t.agreement_id=a.id
          JOIN tenancy_records r ON r.agreement_id=a.id WHERE r.state='Occupied' AND t.confirmed_by IS NOT NULL"""
        params = ()
        if aid:
            sql += " AND a.id=?"
            params = (aid,)
        for a in db.execute(sql, params).fetchall():
            start = date.fromisoformat(a["move_in"])
            end = date.today() + timedelta(days=7)
            renewals = db.execute("""SELECT * FROM renewals WHERE agreement_id=? AND confirmed_by IS NOT NULL
              ORDER BY confirmed_on, rowid""", (a["id"],)).fetchall()
            if renewals:
                end = min(end, date.fromisoformat(renewals[-1]["end_date"]))
            year, month = start.year, start.month
            while (year, month) <= (end.year, end.month):
                due = date(year, month, min(start.day, monthrange(year, month)[1]))
                if due <= end:
                    amount = a["rent"] * 100
                    for renewal in renewals:
                        if renewal["confirmed_on"] and renewal["confirmed_on"] <= due.isoformat():
                            amount = renewal["rent_cents"]
                    db.execute("INSERT OR IGNORE INTO rent_bills VALUES (?,?,?,?,?)",
                               (uid(), a["id"], f"{year:04}-{month:02}", due.isoformat(), amount))
                month += 1
                if month == 13:
                    year, month = year + 1, 1

    def run_reminders_once():
        db = get_db()
        generate_bills(db)
        rows = db.execute("""SELECT b.*, r.email, h.title FROM rent_bills b
          JOIN agreements a ON a.id=b.agreement_id JOIN requests r ON r.id=a.request_id
          JOIN rooms h ON h.id=a.room_id JOIN tenancy_records t ON t.agreement_id=a.id
          WHERE t.state='Occupied' AND b.due_on<=?
          AND b.amount>COALESCE((SELECT SUM(p.amount) FROM bill_payments p WHERE p.bill_id=b.id),0)""",
                          ((date.today()+timedelta(days=7)).isoformat(),)).fetchall()
        for b in rows:
            key = "rent:" + b["id"]
            if db.execute("INSERT OR IGNORE INTO reminder_log VALUES (?)", (key,)).rowcount:
                notify(db, "r:" + b["email"].lower(), "Rent due for " + b["title"],
                       "/suite/tenancy/" + b["agreement_id"])
        db.commit()
        return len(rows)

    @app.cli.command("generate-rent-reminders")
    def rent_reminders():
        click.echo(f"Checked {run_reminders_once()} outstanding bills.")

    @app.cli.command("reminder-worker")
    def reminder_worker():
        from time import sleep
        while True:
            with app.app_context():
                run_reminders_once()
            sleep(3600)

    app.extensions["suite_reminder_tick"] = run_reminders_once

    @app.route("/receipt/<payment_id>")
    def payment_receipt(payment_id):
        db = get_db()
        row = db.execute("""SELECT p.*, b.agreement_id,b.period FROM bill_payments p
          JOIN rent_bills b ON b.id=p.bill_id WHERE p.id=?""", (payment_id,)).fetchone()
        if not row:
            abort(404)
        _, a, _, _ = agreement_info(row["agreement_id"])
        return render_template("payment_receipt.html", p=row, a=a, money=money)

    @app.route("/support", methods=["GET","POST"])
    def support():
        who = require_actor()
        db = get_db()
        if request.method == "POST":
            kind = request.form.get("kind")
            subject, body = request.form.get("subject","").strip(), request.form.get("body","").strip()
            if kind not in ("Support","Dispute") or not subject or not body:
                abort(400)
            tid = uid()
            db.execute("INSERT INTO support_tickets VALUES (?,?,?,?,?,'Open',?)", (tid,who,kind,subject,body,now()))
            db.commit()
            return redirect(url_for("ticket", tid=tid))
        rows = db.execute("SELECT * FROM support_tickets WHERE owner=? ORDER BY rowid DESC", (who,)).fetchall()
        return render_template("support.html", tickets=rows)

    @app.route("/support/<tid>", methods=["GET","POST"])
    def ticket(tid):
        db = get_db()
        row = db.execute("SELECT * FROM support_tickets WHERE id=?", (tid,)).fetchone()
        who = require_actor()
        if not row or (row["owner"] != who and not admin()):
            abort(404)
        if request.method == "POST":
            body = request.form.get("body","").strip()
            if body:
                db.execute("INSERT INTO ticket_replies VALUES (?,?,?,?,?)", (uid(),tid,who,body,now()))
            if admin() and request.form.get("close") == "1":
                db.execute("UPDATE support_tickets SET status='Closed' WHERE id=?", (tid,))
            if admin():
                notify(db, row["owner"], "Support ticket updated", url_for("ticket", tid=tid))
            db.commit()
            return redirect(url_for("ticket", tid=tid))
        replies = db.execute("SELECT * FROM ticket_replies WHERE ticket_id=? ORDER BY rowid", (tid,)).fetchall()
        return render_template("ticket.html", ticket=row, replies=replies, is_admin=admin())

    @app.route("/platform-admin", methods=["GET","POST"])
    def platform_admin():
        require_admin()
        db = get_db()
        if request.method == "POST":
            action = request.form.get("action")
            if action == "moderate":
                rid, state = request.form.get("room_id"), request.form.get("state")
                if state not in ("Published","Hidden"):
                    abort(400)
                db.execute("""INSERT INTO listing_details VALUES (?,0,0,0,0,?,NULL,'')
                  ON CONFLICT(room_id) DO UPDATE SET moderation=excluded.moderation""", (rid,state))
            elif action == "plan":
                lid, plan, until = request.form.get("landlord_id"), request.form.get("plan"), request.form.get("until")
                if plan not in ("Free","Pro","Featured"):
                    abort(400)
                date.fromisoformat(until)
                db.execute("INSERT OR REPLACE INTO platform_plans VALUES (?,?,?)", (lid,plan,until))
            elif action == "feature":
                until = request.form.get("until","")
                date.fromisoformat(until)
                rid = request.form.get("room_id")
                db.execute("""INSERT INTO listing_details VALUES (?,0,0,0,0,'Published',?,'')
                  ON CONFLICT(room_id) DO UPDATE SET featured_until=excluded.featured_until""", (rid,until))
            elif action == "revenue":
                amount = cents(request.form.get("amount"))
                paid = date.fromisoformat(request.form.get("paid_on","")).isoformat()
                db.execute("INSERT INTO platform_revenue VALUES (?,?,?,?,?)",
                           (uid(),request.form.get("landlord_id"),amount,paid,request.form.get("reference","")))
            else:
                abort(400)
            db.commit()
            return redirect(url_for("platform_admin"))
        rooms = db.execute("""SELECT h.id,h.title,h.landlord_id,COALESCE(d.moderation,'Published') moderation,
          d.featured_until FROM rooms h LEFT JOIN listing_details d ON d.room_id=h.id ORDER BY h.rowid DESC""").fetchall()
        landlords = db.execute("SELECT id,name FROM landlords ORDER BY name").fetchall()
        tickets = db.execute("SELECT * FROM support_tickets ORDER BY rowid DESC").fetchall()
        revenue = db.execute("SELECT COALESCE(SUM(amount),0) FROM platform_revenue").fetchone()[0]
        monthly = db.execute("""SELECT substr(paid_on,1,7) month,SUM(amount) total FROM platform_revenue
          GROUP BY month ORDER BY month DESC""").fetchall()
        return render_template("platform_admin.html", rooms=rooms, landlords=landlords, tickets=tickets,
                               revenue=money(revenue), monthly=monthly, money=money)

    @app.route("/plans")
    @login_required
    def plans():
        db = get_db()
        lid = current_landlord()["id"]
        plan = db.execute("SELECT * FROM platform_plans WHERE landlord_id=?", (lid,)).fetchone()
        return render_template("plans.html", plan=plan)
