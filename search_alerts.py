"""Saved rental searches and in-app matching-listing alerts."""
from uuid import uuid4
from time import sleep

from flask import abort, redirect, render_template, request, session, url_for
from marketplace import add_notice, now


def init_search_db(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS saved_searches (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, keyword TEXT NOT NULL,
        room_type TEXT NOT NULL, max_price INTEGER, alerts INTEGER NOT NULL,
        created_at TEXT NOT NULL);
      CREATE INDEX IF NOT EXISTS searches_owner ON saved_searches(owner);
      CREATE TABLE IF NOT EXISTS search_seen (
        search_id TEXT NOT NULL, room_id TEXT NOT NULL, PRIMARY KEY(search_id,room_id));
    """)


def matching_rooms(db, search):
    query = """SELECT h.id,h.title,h.city,h.type,h.price FROM rooms h
      LEFT JOIN listing_details d ON d.room_id=h.id
      WHERE h.availability_state='Available' AND COALESCE(d.moderation,'Published')='Published'"""
    args = []
    if search["keyword"]:
        query += " AND (instr(lower(h.title),lower(?)) OR instr(lower(h.city),lower(?)) OR instr(lower(h.address),lower(?)))"
        args.extend([search["keyword"]] * 3)
    if search["room_type"]:
        query += " AND h.type=?"
        args.append(search["room_type"])
    if search["max_price"] is not None:
        query += " AND h.price<=?"
        args.append(search["max_price"])
    return db.execute(query + " ORDER BY h.posted_at DESC,h.title", args).fetchall()


def refresh_search_alerts(db):
    count = 0
    for search in db.execute("SELECT * FROM saved_searches WHERE alerts=1").fetchall():
        for room in matching_rooms(db, search):
            inserted = db.execute("INSERT OR IGNORE INTO search_seen VALUES (?,?)", (search["id"], room["id"]))
            if inserted.rowcount:
                add_notice(db, search["owner"], "New rental match: " + room["title"], "/room/" + room["id"])
                count += 1
    db.commit()
    return count


def register_search_alerts(app, get_db, current_landlord, room_types):
    def identity():
        landlord = current_landlord()
        if landlord:
            return "l:" + landlord["id"]
        email = session.get("profile", {}).get("email", "").strip().lower()
        return "r:" + email if email else None

    @app.route("/saved-searches", methods=["GET", "POST"])
    def saved_searches():
        db, owner = get_db(), identity()
        if request.method == "POST":
            if not owner:
                abort(403)
            keyword = request.form.get("keyword", "").strip()[:100]
            room_type = request.form.get("room_type", "")
            raw_price = request.form.get("max_price", "").strip()
            if room_type and room_type not in room_types:
                abort(400)
            if raw_price and (not raw_price.isascii() or not raw_price.isdigit() or len(raw_price) > 7 or int(raw_price) < 1):
                abort(400)
            if db.execute("SELECT COUNT(*) FROM saved_searches WHERE owner=?", (owner,)).fetchone()[0] >= 20:
                return render_template("saved_searches.html", owner=owner, searches=[], room_types=room_types,
                                       error="You can save up to 20 searches."), 400
            search = dict(keyword=keyword, room_type=room_type, max_price=int(raw_price) if raw_price else None)
            sid = uuid4().hex
            db.execute("INSERT INTO saved_searches VALUES (?,?,?,?,?,?,?)",
                       (sid, owner, keyword, room_type, search["max_price"], int(request.form.get("alerts") == "on"), now()))
            # Existing matches appear in results without generating new-listing alerts.
            db.executemany("INSERT OR IGNORE INTO search_seen VALUES (?,?)",
                           [(sid, room["id"]) for room in matching_rooms(db, search)])
            db.commit()
            return redirect(url_for("saved_searches"))
        rows = db.execute("SELECT * FROM saved_searches WHERE owner=? ORDER BY created_at DESC", (owner,)).fetchall() if owner else []
        searches = [(row, matching_rooms(db, row)) for row in rows]
        return render_template("saved_searches.html", owner=owner, searches=searches, room_types=room_types)

    @app.route("/saved-searches/<sid>", methods=["POST"])
    def update_saved_search(sid):
        db, owner = get_db(), identity()
        row = db.execute("SELECT * FROM saved_searches WHERE id=? AND owner=?", (sid, owner)).fetchone() if owner else None
        if not row:
            abort(404)
        if request.form.get("action") == "delete":
            db.execute("DELETE FROM search_seen WHERE search_id=?", (sid,))
            db.execute("DELETE FROM saved_searches WHERE id=?", (sid,))
        elif request.form.get("action") == "toggle":
            if not row["alerts"]:
                db.executemany("INSERT OR IGNORE INTO search_seen VALUES (?,?)",
                               [(sid, room["id"]) for room in matching_rooms(db, row)])
            db.execute("UPDATE saved_searches SET alerts=? WHERE id=?", (int(not row["alerts"]), sid))
        else:
            abort(400)
        db.commit()
        return redirect(url_for("saved_searches"))

    @app.before_request
    def refresh_visible_alerts():
        if request.endpoint == "notifications":
            refresh_search_alerts(get_db())

    @app.cli.command("search-alerts-once")
    def search_alerts_once():
        import click
        click.echo(f"Created {refresh_search_alerts(get_db())} matching-listing alerts.")

    @app.cli.command("search-alerts-worker")
    def search_alerts_worker():
        while True:
            with app.app_context():
                refresh_search_alerts(get_db())
            sleep(3600)
