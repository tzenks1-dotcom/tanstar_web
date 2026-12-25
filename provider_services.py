"""Optional Paynow checkout and SMS delivery for rental operations."""
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import click
from flask import abort, flash, redirect, render_template, request, session, url_for


def uid():
    return uuid4().hex


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_connected_db(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS online_payments (
        id TEXT PRIMARY KEY, bill_id TEXT NOT NULL, amount INTEGER NOT NULL,
        status TEXT NOT NULL, poll_url TEXT, instructions TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL);
      CREATE UNIQUE INDEX IF NOT EXISTS one_open_online_payment
        ON online_payments(bill_id) WHERE status IN ('Starting','Pending','Review');
      CREATE TABLE IF NOT EXISTS sms_delivery (
        message_id TEXT PRIMARY KEY, provider_id TEXT, detail TEXT NOT NULL DEFAULT '');
    """)


def paynow_client():
    from paynow import Paynow
    base = os.environ["TANSTAR_PUBLIC_URL"].rstrip("/")
    return Paynow(os.environ["PAYNOW_INTEGRATION_ID"],
                  os.environ["PAYNOW_INTEGRATION_KEY"],
                  base + "/connected/paynow/return", base + "/connected/paynow/result")


def payments_enabled():
    return all(os.environ.get(k) for k in
               ("TANSTAR_PUBLIC_URL", "PAYNOW_INTEGRATION_ID", "PAYNOW_INTEGRATION_KEY"))


def sms_enabled():
    return all(os.environ.get(k) for k in
               ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER"))


def balance(db, bill_id):
    row = db.execute("""SELECT b.amount - COALESCE((SELECT SUM(amount)
      FROM bill_payments WHERE bill_id=b.id),0) AS remaining
      FROM rent_bills b WHERE b.id=?""", (bill_id,)).fetchone()
    return row["remaining"] if row else 0


def reconcile(db, payment_id):
    row = db.execute("SELECT * FROM online_payments WHERE id=?", (payment_id,)).fetchone()
    if not row or row["status"] != "Pending" or not row["poll_url"]:
        return
    result = paynow_client().check_transaction_status(row["poll_url"])
    if not result.paid:
        provider_status = str(getattr(result, "status", "")).lower()
        if provider_status == "cancelled":
            db.execute("UPDATE online_payments SET status='Cancelled' WHERE id=? AND status='Pending'", (payment_id,))
            db.commit()
        elif provider_status in ("awaiting delivery", "delivered", "disputed", "refunded"):
            db.execute("UPDATE online_payments SET status='Review' WHERE id=? AND status='Pending'", (payment_id,))
            db.commit()
        return
    if (getattr(result, "reference", None) != payment_id or
            round(getattr(result, "amount", -1) * 100) != row["amount"]):
        db.execute("UPDATE online_payments SET status='Review' WHERE id=?", (payment_id,))
        db.commit()
        return
    # Serialize ledger updates so repeated checks cannot record the same payment twice.
    db.execute("BEGIN IMMEDIATE")
    try:
        current = db.execute("SELECT status FROM online_payments WHERE id=?", (payment_id,)).fetchone()
        if current["status"] != "Pending":
            db.rollback()
            return
        if balance(db, row["bill_id"]) < row["amount"]:
            db.execute("UPDATE online_payments SET status='Review' WHERE id=?", (payment_id,))
        else:
            db.execute("""INSERT INTO bill_payments
              (id,bill_id,amount,paid_on,reference,method) VALUES (?,?,?,?,?,?)""",
              ("online-" + payment_id, row["bill_id"], row["amount"], date.today().isoformat(),
               payment_id, "EcoCash"))
            db.execute("UPDATE online_payments SET status='Paid' WHERE id=?", (payment_id,))
        db.commit()
    except Exception:
        db.rollback()
        raise


def deliver_sms(db):
    from twilio.rest import Client
    client = Client(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"])
    ids = db.execute("SELECT id FROM sms_outbox WHERE status='Pending' ORDER BY created_at LIMIT 50").fetchall()
    sent = 0
    for item in ids:
        changed = db.execute("UPDATE sms_outbox SET status='Sending' WHERE id=? AND status='Pending'",
                             (item["id"],)).rowcount
        db.commit()
        if not changed:
            continue
        row = db.execute("""SELECT s.*, p.sms_opt_in, p.phone AS current_phone
          FROM sms_outbox s LEFT JOIN suite_preferences p ON p.identity=s.recipient
          WHERE s.id=?""", (item["id"],)).fetchone()
        if not row["sms_opt_in"] or row["current_phone"] != row["phone"]:
            db.execute("UPDATE sms_outbox SET status='Cancelled' WHERE id=?", (item["id"],))
            db.commit()
            continue
        from marketplace import whatsapp_number
        number = whatsapp_number(row["phone"])
        if not number.startswith("263") or len(number) != 12:
            db.execute("UPDATE sms_outbox SET status='Review' WHERE id=?", (item["id"],))
            db.commit()
            continue
        try:
            message = client.messages.create(body=row["body"], from_=os.environ["TWILIO_FROM_NUMBER"],
                                             to="+" + number)
        except Exception:
            # A timeout may occur after acceptance. Leave it for review to avoid duplicate SMS.
            db.execute("UPDATE sms_outbox SET status='Review' WHERE id=?", (item["id"],))
            db.execute("INSERT OR REPLACE INTO sms_delivery VALUES (?,?,?)",
                       (item["id"], None, "Provider request failed or outcome unknown"))
        else:
            db.execute("UPDATE sms_outbox SET status='Sent' WHERE id=?", (item["id"],))
            db.execute("INSERT OR REPLACE INTO sms_delivery VALUES (?,?,?)",
                       (item["id"], message.sid, "Accepted by provider"))
            sent += 1
        db.commit()
    return sent


def register_connected(app, get_db, current_landlord):
    def renter_bill(bill_id):
        if current_landlord():
            abort(403)
        email = session.get("profile", {}).get("email", "").strip().lower()
        if not email:
            abort(403)
        row = get_db().execute("""SELECT b.*, r.email FROM rent_bills b
          JOIN agreements a ON a.id=b.agreement_id JOIN requests r ON r.id=a.request_id
          WHERE b.id=?""", (bill_id,)).fetchone()
        if not row or row["email"].lower() != email:
            abort(404)
        return row

    @app.route("/connected/pay/<bill_id>", methods=["POST"])
    def connected_pay(bill_id):
        bill = renter_bill(bill_id)
        if not payments_enabled():
            flash("Online payments are not configured.")
            return redirect(url_for("rental_operations", aid=bill["agreement_id"]))
        phone = "".join(c for c in request.form.get("phone", "") if c.isdigit())
        if phone.startswith("263"):
            phone = "0" + phone[3:]
        if len(phone) != 10 or not phone.startswith("07"):
            flash("Enter a Zimbabwe mobile number starting with 07.")
            return redirect(url_for("rental_operations", aid=bill["agreement_id"]))
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        amount = balance(db, bill_id)
        existing = db.execute("""SELECT 1 FROM online_payments WHERE bill_id=?
          AND status IN ('Starting','Pending','Review')""", (bill_id,)).fetchone()
        if amount <= 0 or existing:
            db.rollback()
            flash("This bill is paid or already has an open payment.")
            return redirect(url_for("rental_operations", aid=bill["agreement_id"]))
        payment_id = uid()
        db.execute("INSERT INTO online_payments VALUES (?,?,?,'Starting',NULL,'',?)",
                   (payment_id, bill_id, amount, timestamp()))
        db.commit()
        try:
            client = paynow_client()
            payment = client.create_payment(payment_id, bill["email"])
            payment.add("Rent " + bill["period"], Decimal(amount) / Decimal(100))
            response = client.send_mobile(payment, phone, "ecocash")
            if response.success and response.poll_url:
                db.execute("""UPDATE online_payments SET status='Pending',poll_url=?,instructions=?
                  WHERE id=?""", (response.poll_url, str(response.data.get("instructions", "")), payment_id))
            else:
                db.execute("UPDATE online_payments SET status='Review' WHERE id=?", (payment_id,))
        except Exception:
            db.execute("UPDATE online_payments SET status='Review' WHERE id=?", (payment_id,))
        db.commit()
        flash("Payment request submitted or queued for review. Check the status below.")
        return redirect(url_for("rental_operations", aid=bill["agreement_id"]))

    @app.route("/connected/check/<payment_id>", methods=["POST"])
    def connected_check(payment_id):
        db = get_db()
        row = db.execute("SELECT bill_id FROM online_payments WHERE id=?", (payment_id,)).fetchone()
        if not row:
            abort(404)
        bill = renter_bill(row["bill_id"])
        if payments_enabled():
            try:
                reconcile(db, payment_id)
            except Exception:
                db.rollback()
                flash("Payment status is temporarily unavailable.")
        return redirect(url_for("rental_operations", aid=bill["agreement_id"]))

    @app.route("/connected/paynow/return")
    def connected_return():
        return redirect(url_for("suite_home"))

    @app.route("/connected/paynow/result", methods=["POST"])
    def connected_result():
        # The worker obtains the transaction status directly from Paynow.
        return "OK", 200

    @app.context_processor
    def connected_context():
        def online_for_bill(bill_id):
            return get_db().execute("""SELECT id,status,instructions FROM online_payments
              WHERE bill_id=? ORDER BY created_at DESC LIMIT 1""", (bill_id,)).fetchone()
        return {"online_payments_enabled": payments_enabled(), "online_for_bill": online_for_bill}

    @app.cli.command("connected-once")
    def connected_once():
        db = get_db()
        checked = 0
        if payments_enabled():
            rows = db.execute("SELECT id FROM online_payments WHERE status='Pending'").fetchall()
            for row in rows:
                try:
                    reconcile(db, row["id"])
                    checked += 1
                except Exception:
                    db.rollback()
        sent = deliver_sms(db) if sms_enabled() else 0
        click.echo(f"Checked {checked} payment requests; {sent} SMS accepted by provider.")

    @app.cli.command("connected-review")
    def connected_review():
        db = get_db()
        for row in db.execute("SELECT id,bill_id,status FROM online_payments WHERE status IN ('Starting','Review')"):
            click.echo(f"Payment {row['id']} bill {row['bill_id']} {row['status']}")
        for row in db.execute("SELECT id,status FROM sms_outbox WHERE status IN ('Sending','Review')"):
            click.echo(f"SMS {row['id']} {row['status']}")

    @app.cli.command("connected-worker")
    def connected_worker():
        import time
        while True:
            try:
                connected_once.callback()
            except Exception:
                get_db().rollback()
                click.echo("Worker cycle failed; retrying.")
            time.sleep(60)
