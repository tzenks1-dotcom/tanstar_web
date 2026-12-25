"""Calendars, rental documents, reporting and settlement records."""
from datetime import date, timedelta
from calendar import Calendar, month_name
from contextlib import closing
from pathlib import Path
from statistics import median
from uuid import uuid4
import sqlite3
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

import click
from flask import abort, flash, make_response, redirect, render_template, request, session, url_for
from property_photos import UPLOAD_DIR
from rental_suite import cents, money


def init_growth_db(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS listing_views (
        room_id TEXT NOT NULL, day TEXT NOT NULL, total INTEGER NOT NULL,
        PRIMARY KEY(room_id,day));
      CREATE TABLE IF NOT EXISTS availability_windows (
        id TEXT PRIMARY KEY, room_id TEXT NOT NULL, start_on TEXT NOT NULL, end_on TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS history_choices (
        agreement_id TEXT PRIMARY KEY, renter_email TEXT NOT NULL, included INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS settlement_records (
        id TEXT PRIMARY KEY, landlord_id TEXT NOT NULL, amount INTEGER NOT NULL,
        paid_on TEXT NOT NULL, reference TEXT NOT NULL);
    """)


def record_listing_view(db, room_id):
    db.execute("""INSERT INTO listing_views VALUES (?,?,1)
      ON CONFLICT(room_id,day) DO UPDATE SET total=total+1""", (room_id, date.today().isoformat()))
    db.commit()


def register_growth(app, get_db, current_landlord):
    def identity():
        landlord = current_landlord()
        if landlord:
            return "l:" + landlord["id"]
        email = session.get("profile", {}).get("email", "").strip().lower()
        return "r:" + email if email else None

    def own_room(room_id):
        landlord = current_landlord()
        row = get_db().execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        if not landlord or not row or row["landlord_id"] != landlord["id"]:
            abort(404)
        return row

    def agreement_for_actor(aid):
        row = get_db().execute("""SELECT a.*, h.title, o.landlord_id,
          l.name AS landlord_name, r.renter_name, lower(r.email) AS email
          FROM agreements a JOIN offers o ON o.id=a.offer_id
          JOIN rooms h ON h.id=a.room_id JOIN requests r ON r.id=a.request_id
          LEFT JOIN landlords l ON l.id=o.landlord_id WHERE a.id=?""", (aid,)).fetchone()
        who = identity()
        if not row or not who or who not in ("l:" + (row["landlord_id"] or ""), "r:" + row["email"]):
            abort(404)
        return row

    def calendar_data(viewings):
        today = date.today()
        try:
            month = date.fromisoformat(request.args.get("month", "") + "-01")
            if not 1900 <= month.year <= 2100:
                raise ValueError
        except ValueError:
            month = today.replace(day=1)
        following = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        previous = (month - timedelta(days=1)).replace(day=1)
        events = {}
        for viewing in viewings:
            events.setdefault(viewing["viewing_at"][:10], []).append(viewing)
        weeks = [[{"day": day.day, "iso": day.isoformat(), "events": events.get(day.isoformat(), [])}
                  if day.month == month.month else None for day in week]
                 for week in Calendar().monthdatescalendar(month.year, month.month)]
        return dict(weeks=weeks, label=month_name[month.month] + " " + str(month.year),
                    previous=previous.strftime("%Y-%m"), following=following.strftime("%Y-%m"))

    @app.route("/rental-centre")
    def rental_centre():
        db, who = get_db(), identity()
        if not who:
            return render_template("rental_centre.html", who=None, viewings=[], rooms=[], history=[],
                                   metrics=None, settlements=[], included=[], calendar=calendar_data([]))
        if who.startswith("l:"):
            lid = who[2:]
            rooms = db.execute("""SELECT h.id,h.title,h.availability_state,
              COALESCE((SELECT SUM(total) FROM listing_views WHERE room_id=h.id),0) AS views,
              (SELECT COUNT(*) FROM offers WHERE room_id=h.id) AS offers
              FROM rooms h WHERE landlord_id=? ORDER BY title""", (lid,)).fetchall()
            viewings = db.execute("""SELECT a.id,a.viewing_at,a.status,h.title,r.renter_name,o.id AS offer_id
              FROM agreements a JOIN offers o ON o.id=a.offer_id JOIN rooms h ON h.id=a.room_id
              JOIN requests r ON r.id=a.request_id WHERE o.landlord_id=? AND a.viewing_at IS NOT NULL
              ORDER BY a.viewing_at""", (lid,)).fetchall()
            metrics = db.execute("""SELECT
              (SELECT COALESCE(SUM(v.total),0) FROM listing_views v JOIN rooms h ON h.id=v.room_id
                WHERE h.landlord_id=?) AS views,
              (SELECT COUNT(*) FROM offers WHERE landlord_id=?) AS offers,
              (SELECT COUNT(*) FROM rooms WHERE landlord_id=? AND availability_state='Occupied') AS occupied,
              (SELECT COUNT(*) FROM rooms WHERE landlord_id=?) AS listings,
              (SELECT COALESCE(SUM(p.amount),0) FROM online_payments op
                JOIN bill_payments p ON p.id='online-'||op.id JOIN rent_bills b ON b.id=p.bill_id
                JOIN agreements a ON a.id=b.agreement_id JOIN offers o ON o.id=a.offer_id
                WHERE o.landlord_id=? AND op.status='Paid') AS online_total,
              (SELECT COALESCE(SUM(amount),0) FROM settlement_records WHERE landlord_id=?) AS settled
              """, (lid,lid,lid,lid,lid,lid)).fetchone()
            settlements = db.execute("SELECT * FROM settlement_records WHERE landlord_id=? ORDER BY paid_on DESC",
                                     (lid,)).fetchall()
            history, included = [], []
        else:
            rooms, metrics, settlements = [], None, []
            viewings = db.execute("""SELECT a.id,a.viewing_at,a.status,h.title,o.id AS offer_id
              FROM agreements a JOIN requests r ON r.id=a.request_id JOIN rooms h ON h.id=a.room_id
              JOIN offers o ON o.id=a.offer_id WHERE lower(r.email)=? AND a.viewing_at IS NOT NULL
              ORDER BY a.viewing_at""", (who[2:],)).fetchall()
            history = db.execute("""SELECT a.id,h.title,t.move_in,COALESCE(s.state,'Price agreed') AS state,
              COALESCE(c.included,0) AS included FROM agreements a JOIN requests r ON r.id=a.request_id
              JOIN rooms h ON h.id=a.room_id LEFT JOIN tenancy_terms t ON t.agreement_id=a.id
              LEFT JOIN tenancy_records s ON s.agreement_id=a.id
              LEFT JOIN history_choices c ON c.agreement_id=a.id AND c.renter_email=lower(r.email)
              WHERE lower(r.email)=? AND t.confirmed_by IS NOT NULL ORDER BY t.move_in DESC""",
                                 (who[2:],)).fetchall()
            included = [r for r in history if r["included"]]
        return render_template("rental_centre.html", who=who, rooms=rooms, viewings=viewings,
                               history=history, included=included, metrics=metrics,
                               settlements=settlements, money=money, calendar=calendar_data(viewings),
                               is_admin=bool(who.startswith("l:") and db.execute("SELECT 1 FROM suite_admins WHERE landlord_id=?", (who[2:],)).fetchone()),
                               is_reviewer=bool(who.startswith("l:") and db.execute("SELECT 1 FROM market_reviewers WHERE landlord_id=?", (who[2:],)).fetchone()))

    @app.route("/rental-centre/history/<aid>", methods=["POST"])
    def history_choice(aid):
        agreement = agreement_for_actor(aid)
        who = identity()
        if not who.startswith("r:"):
            abort(403)
        db = get_db()
        db.execute("""INSERT INTO history_choices VALUES (?,?,?)
          ON CONFLICT(agreement_id) DO UPDATE SET renter_email=excluded.renter_email,included=excluded.included""",
                   (aid, who[2:], int(request.form.get("include") == "1")))
        db.commit()
        return redirect(url_for("rental_centre"))

    @app.route("/rental-centre/settlements", methods=["POST"])
    def record_settlement():
        landlord = current_landlord()
        if not landlord:
            abort(403)
        try:
            amount = cents(request.form.get("amount"))
            paid = date.fromisoformat(request.form.get("paid_on", "")).isoformat()
        except ValueError:
            flash("Enter a valid amount and date.")
            return redirect(url_for("rental_centre"))
        reference = request.form.get("reference", "").strip()
        if not reference:
            flash("Enter the provider settlement reference.")
            return redirect(url_for("rental_centre"))
        db = get_db()
        db.execute("INSERT INTO settlement_records VALUES (?,?,?,?,?)",
                   (uuid4().hex, landlord["id"], amount, paid, reference[:160]))
        db.commit()
        flash("External settlement recorded. No money was transferred.")
        return redirect(url_for("rental_centre"))

    @app.route("/rental-centre/availability/<room_id>", methods=["GET","POST"])
    def manage_availability(room_id):
        room = own_room(room_id)
        db = get_db()
        if request.method == "POST":
            if request.form.get("remove"):
                db.execute("DELETE FROM availability_windows WHERE id=? AND room_id=?",
                           (request.form["remove"], room_id))
            else:
                try:
                    start = date.fromisoformat(request.form.get("start_on", ""))
                    end = date.fromisoformat(request.form.get("end_on", ""))
                    if end < start:
                        raise ValueError
                except ValueError:
                    flash("Enter a valid date range.")
                    return redirect(url_for("manage_availability", room_id=room_id))
                db.execute("INSERT INTO availability_windows VALUES (?,?,?,?)",
                           (uuid4().hex, room_id, start.isoformat(), end.isoformat()))
            db.commit()
            return redirect(url_for("manage_availability", room_id=room_id))
        windows = db.execute("SELECT * FROM availability_windows WHERE room_id=? ORDER BY start_on",
                             (room_id,)).fetchall()
        return render_template("availability_manage.html", room=room, windows=windows)

    @app.route("/room/<room_id>/insights")
    def room_insights(room_id):
        db = get_db()
        room = db.execute("""SELECT h.* FROM rooms h LEFT JOIN listing_details d ON d.room_id=h.id
          WHERE h.id=? AND COALESCE(d.moderation,'Published')='Published'""", (room_id,)).fetchone()
        if not room:
            abort(404)
        windows = db.execute("""SELECT start_on,end_on FROM availability_windows
          WHERE room_id=? AND end_on>=? ORDER BY start_on""", (room_id,date.today().isoformat())).fetchall()
        comparable = db.execute("""SELECT h.id,h.title,h.price FROM rooms h
          LEFT JOIN listing_details d ON d.room_id=h.id
          WHERE h.id<>? AND lower(h.city)=lower(?) AND lower(h.type)=lower(?)
          AND h.availability_state='Available' AND COALESCE(d.moderation,'Published')='Published'
          ORDER BY abs(h.price-?) LIMIT 8""", (room_id,room["city"],room["type"],room["price"])).fetchall()
        mid = median([r["price"] for r in comparable]) if comparable else None
        calendar = calendar_data([])
        for week in calendar["weeks"]:
            for day in week:
                if day:
                    day["available"] = any(w["start_on"] <= day["iso"] <= w["end_on"] for w in windows)
        return render_template("room_insights.html", room=room, windows=windows, comparable=comparable,
                               mid=mid, calendar=calendar)

    @app.route("/rental-centre/lease/<aid>")
    def lease_document(aid):
        agreement = agreement_for_actor(aid)
        terms = get_db().execute("SELECT * FROM tenancy_terms WHERE agreement_id=?", (aid,)).fetchone()
        if not terms or not terms["confirmed_by"]:
            flash("Confirm tenancy terms before downloading the agreement.")
            return redirect(url_for("rental_operations", aid=aid))
        html = render_template("lease_document.html", agreement=agreement, terms=terms)
        response = make_response(html)
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response.headers["Content-Disposition"] = 'attachment; filename="tenancy-agreement.html"'
        return response

    @app.route("/rental-centre/support")
    def support_queue():
        landlord = current_landlord()
        db = get_db()
        if not landlord or not db.execute("SELECT 1 FROM suite_admins WHERE landlord_id=?",
                                           (landlord["id"],)).fetchone():
            abort(403)
        state = request.args.get("status", "Open")
        if state not in ("Open", "Closed", "All"):
            state = "Open"
        rows = db.execute("""SELECT id,kind,subject,status,created_at FROM support_tickets
          WHERE (?='All' OR status=?) ORDER BY rowid DESC""", (state,state)).fetchall()
        return render_template("support_queue.html", tickets=rows, state=state)

    @app.cli.command("backup-rentals")
    @click.option("--output", required=True, type=click.Path(path_type=Path))
    def backup_rentals(output):
        """Create a database and photo archive at a new path."""
        output = output.resolve()
        uploads = UPLOAD_DIR.resolve()
        if output == uploads or uploads in output.parents:
            raise click.ClickException("Choose an output path outside the uploads folder.")
        db = get_db()
        with tempfile.TemporaryDirectory() as temp:
            snapshot = Path(temp) / "tanstar.db"
            with closing(sqlite3.connect(snapshot)) as target:
                db.backup(target)
            try:
                with ZipFile(output, "x", ZIP_DEFLATED) as archive:
                    archive.write(snapshot, "tanstar.db")
                    if uploads.exists():
                        for photo in uploads.rglob("*"):
                            if photo.is_file():
                                archive.write(photo, str(Path("uploads") / photo.relative_to(uploads)))
            except FileExistsError:
                raise click.ClickException("Output already exists. Choose a new filename.") from None
        click.echo(f"Backup created at {output}")
