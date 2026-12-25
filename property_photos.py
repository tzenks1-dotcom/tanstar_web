"""Property photo storage and gallery views."""
from io import BytesIO
import os
from pathlib import Path
from uuid import uuid4

from flask import abort, redirect, render_template, request, send_from_directory, url_for
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_PHOTOS = 8
MAX_BYTES = 8 * 1024 * 1024
UPLOAD_DIR = Path(os.environ.get("TANSTAR_UPLOAD_DIR", Path(__file__).resolve().parent / "uploads"))


def init_photo_db(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS property_photos (
            id TEXT PRIMARY KEY,
            room_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            position INTEGER NOT NULL,
            FOREIGN KEY (room_id) REFERENCES rooms(id)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS photos_room ON property_photos(room_id, position)")


def prepare_photos(files, remaining=MAX_PHOTOS):
    files = [f for f in files if f and f.filename]
    if len(files) > remaining:
        raise ValueError(f"You can add up to {remaining} more photos.")
    prepared = []
    for file in files:
        raw = file.stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Each photo must be 8 MB or smaller.")
        try:
            with Image.open(BytesIO(raw)) as source:
                if source.format not in ("JPEG", "PNG", "WEBP"):
                    raise ValueError("Choose JPG, PNG or WebP photos.")
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((1800, 1800))
                output = BytesIO()
                image.save(output, format="JPEG", quality=86, optimize=True)
                prepared.append(output.getvalue())
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise ValueError("One of the files could not be read as a photo.") from None
    return prepared


def room_photos(db, room_id):
    rows = db.execute(
        "SELECT * FROM property_photos WHERE room_id=? ORDER BY position, rowid", (room_id,)
    ).fetchall()
    return [dict(row) | {"url": url_for("property_photo", filename=row["filename"])} for row in rows]


def add_photos(db, room_id, prepared):
    if not prepared:
        return
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    position = db.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM property_photos WHERE room_id=?", (room_id,)
    ).fetchone()[0]
    for data in prepared:
        photo_id = uuid4().hex
        filename = photo_id + ".jpg"
        (UPLOAD_DIR / filename).write_bytes(data)
        db.execute("INSERT INTO property_photos VALUES (?,?,?,?)",
                   (photo_id, room_id, filename, position))
        position += 1
    update_cover(db, room_id)


def update_cover(db, room_id):
    photos = room_photos(db, room_id)
    if photos:
        db.execute("UPDATE rooms SET photo_url=? WHERE id=?", (photos[0]["url"], room_id))
    return photos


def register_photo_routes(app, get_db, current_landlord, login_required):
    @app.route("/property-photos/<filename>")
    def property_photo(filename):
        return send_from_directory(str(UPLOAD_DIR), filename)

    @app.route("/room/<room_id>/photos", methods=["GET", "POST"])
    @login_required
    def manage_photos(room_id):
        db = get_db()
        room = db.execute("SELECT * FROM rooms WHERE id=? AND landlord_id=?",
                          (room_id, current_landlord()["id"])).fetchone()
        if room is None:
            abort(404)
        photos = room_photos(db, room_id)
        error = None
        if request.method == "POST":
            action = request.form.get("action", "upload")
            if action == "upload":
                try:
                    prepared = prepare_photos(request.files.getlist("photos"), MAX_PHOTOS - len(photos))
                    if not prepared:
                        raise ValueError("Choose at least one photo.")
                except ValueError as exc:
                    error = str(exc)
                else:
                    add_photos(db, room_id, prepared)
                    db.commit()
                    return redirect(url_for("manage_photos", room_id=room_id))
            elif action in ("cover", "remove"):
                photo = next((p for p in photos if p["id"] == request.form.get("photo_id")), None)
                if photo is None:
                    abort(404)
                if action == "cover":
                    ordered = [photo] + [p for p in photos if p["id"] != photo["id"]]
                    for index, item in enumerate(ordered):
                        db.execute("UPDATE property_photos SET position=? WHERE id=?", (index, item["id"]))
                    update_cover(db, room_id)
                    db.commit()
                else:
                    db.execute("DELETE FROM property_photos WHERE id=?", (photo["id"],))
                    remaining = update_cover(db, room_id)
                    if not remaining:
                        db.execute("UPDATE rooms SET photo_url=NULL WHERE id=?", (room_id,))
                    db.commit()
                    (UPLOAD_DIR / photo["filename"]).unlink(missing_ok=True)
                return redirect(url_for("manage_photos", room_id=room_id))
        return render_template("manage_photos.html", room=room, photos=photos,
                               error=error, max_photos=MAX_PHOTOS)
