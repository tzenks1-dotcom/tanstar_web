"""Rental negotiation and viewing workflow."""
from datetime import datetime, timezone
from uuid import uuid4

from flask import abort, redirect, render_template, request, session, url_for
from marketplace import add_notice


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_flow_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS proposals (
            id TEXT PRIMARY KEY,
            offer_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            price INTEGER NOT NULL,
            message TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS proposals_offer ON proposals(offer_id, created_at);
        CREATE TABLE IF NOT EXISTS agreements (
            id TEXT PRIMARY KEY,
            offer_id TEXT NOT NULL UNIQUE,
            request_id TEXT NOT NULL UNIQUE,
            room_id TEXT NOT NULL,
            monthly_price INTEGER NOT NULL,
            status TEXT NOT NULL,
            viewing_at TEXT,
            viewing_by TEXT,
            created_at TEXT NOT NULL
        );
    """)


def register_rental_flow(app, get_db, current_landlord, socketio):
    def thread_data(offer_id):
        db = get_db()
        row = db.execute("""
            SELECT o.*, r.renter_name, r.email AS renter_email, r.status AS request_status,
                   r.budget, r.move_in, h.title AS room_title, h.city
            FROM offers o JOIN requests r ON r.id=o.request_id
            JOIN rooms h ON h.id=o.room_id WHERE o.id=?
        """, (offer_id,)).fetchone()
        if row is None:
            abort(404)
        offer = dict(row)
        landlord = current_landlord()
        profile = session.get("profile", {})
        if landlord and landlord["id"] == offer["landlord_id"]:
            actor = "landlord"
        elif profile.get("email", "").lower() == offer["renter_email"].lower():
            actor = "renter"
        else:
            abort(403)
        proposals = [dict(p) for p in db.execute(
            "SELECT * FROM proposals WHERE offer_id=? ORDER BY rowid", (offer_id,)
        )]
        agreement = db.execute("SELECT * FROM agreements WHERE offer_id=?", (offer_id,)).fetchone()
        latest = proposals[-1] if proposals else {"actor": "landlord", "price": offer["price"],
                                                  "message": offer["message"]}
        return db, offer, actor, proposals, dict(agreement) if agreement else None, latest

    def notify(offer, actor):
        db = get_db()
        recipient = "l:" + (offer["landlord_id"] or "") if actor == "renter" else "r:" + offer["renter_email"].lower()
        add_notice(db, recipient, "Rental negotiation updated", url_for("negotiation", offer_id=offer["id"]))
        db.commit()
        socketio.emit("new_offer", {"request_id": offer["request_id"]},
                      room="request_" + offer["request_id"])
        socketio.emit("request_matched", {"request_id": offer["request_id"]}, room="landlords")

    @app.route("/negotiations")
    def negotiations():
        landlord = current_landlord()
        if not landlord:
            return redirect(url_for("landlord_login", next=request.path))
        rows = get_db().execute("""
            SELECT o.id, o.price, o.status, h.title AS room_title,
                   r.renter_name, r.status AS request_status, a.status AS agreement_status
            FROM offers o JOIN rooms h ON h.id=o.room_id
            JOIN requests r ON r.id=o.request_id
            LEFT JOIN agreements a ON a.offer_id=o.id
            WHERE o.landlord_id=? ORDER BY o.rowid DESC
        """, (landlord["id"],)).fetchall()
        return render_template("negotiations.html", offers=rows)

    @app.route("/negotiation/<offer_id>", methods=["GET", "POST"])
    def negotiation(offer_id):
        db, offer, actor, proposals, agreement, latest = thread_data(offer_id)
        error = None
        open_thread = offer["status"] == "Pending" and offer["request_status"] == "Open"
        if request.method == "POST":
            if not open_thread or latest["actor"] == actor:
                error = "Wait for the other party to respond."
            else:
                action = request.form.get("action")
                if action == "counter":
                    raw = request.form.get("price", "").strip()
                    if not raw.isdigit() or not 1 <= int(raw) <= 1000000:
                        error = "Enter a valid monthly price."
                    else:
                        db.execute("INSERT INTO proposals VALUES (?,?,?,?,?,?)",
                                   (str(uuid4()), offer_id, actor, int(raw),
                                    request.form.get("message", "").strip(), stamp()))
                        db.commit()
                        notify(offer, actor)
                        return redirect(url_for("negotiation", offer_id=offer_id))
                elif action == "accept":
                    # Only one offer can be accepted for a request.
                    db.execute("BEGIN IMMEDIATE")
                    changed = db.execute(
                        "UPDATE requests SET status='Matched' WHERE id=? AND status='Open'",
                        (offer["request_id"],)
                    ).rowcount
                    if not changed:
                        db.rollback()
                        error = "This request has already been matched."
                    else:
                        aid = str(uuid4())
                        db.execute("INSERT INTO agreements VALUES (?,?,?,?,?,?,?,?,?)",
                                   (aid, offer_id, offer["request_id"], offer["room_id"],
                                    latest["price"], "Matched", None, None, stamp()))
                        db.execute("UPDATE offers SET status='Accepted' WHERE id=?", (offer_id,))
                        db.execute("UPDATE offers SET status='Declined' WHERE request_id=? AND id<>?",
                                   (offer["request_id"], offer_id))
                        db.execute("""
                            INSERT INTO applications
                            (id,room_id,applicant_name,email,phone,move_in,message,status,submitted_at)
                            SELECT ?,?,renter_name,email,phone,move_in,?,'Under review',?
                            FROM requests WHERE id=?
                        """, (str(uuid4()), offer["room_id"], "Agreed monthly rent: US$" +
                              str(latest["price"]), stamp(), offer["request_id"]))
                        db.commit()
                        notify(offer, actor)
                        return redirect(url_for("negotiation", offer_id=offer_id))
                else:
                    error = "Choose an action."
        return render_template("negotiation.html", offer=offer, actor=actor,
                               proposals=proposals, agreement=agreement, latest=latest,
                               open_thread=open_thread, can_respond=open_thread and latest["actor"] != actor,
                               error=error)

    @app.route("/negotiation/<offer_id>/viewing", methods=["POST"])
    def viewing(offer_id):
        db, offer, actor, _, agreement, _ = thread_data(offer_id)
        if not agreement:
            abort(404)
        action = request.form.get("action")
        if action == "propose":
            value = request.form.get("viewing_at", "")
            try:
                datetime.strptime(value, "%Y-%m-%dT%H:%M")
            except ValueError:
                return redirect(url_for("negotiation", offer_id=offer_id))
            db.execute("UPDATE agreements SET status='Viewing proposed', viewing_at=?, viewing_by=? WHERE id=?",
                       (value, actor, agreement["id"]))
        elif action == "confirm" and agreement["status"] == "Viewing proposed" and agreement["viewing_by"] != actor:
            db.execute("UPDATE agreements SET status='Viewing confirmed' WHERE id=?", (agreement["id"],))
        db.commit()
        notify(offer, actor)
        return redirect(url_for("negotiation", offer_id=offer_id))
