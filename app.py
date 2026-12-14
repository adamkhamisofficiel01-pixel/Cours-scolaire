"""Guiray fi Tchad : site des cours (Flask + SQLite ou PostgreSQL/Supabase).

Public  : consultation des cours, sans aucun compte ni lien de connexion.
Admin   : ajout / suppression des cours, uniquement via une adresse secrète
          (voir `python app.py setup`) protégée par mot de passe.
"""
import hmac
import mimetypes
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

import database          # charge aussi le fichier .env : à garder AVANT toute lecture d'environnement
from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

# ── Chemins et réglages ─────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = database.DATA_DIR
if not database.IS_SERVERLESS:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
MAX_TEXT_CHARS = 20_000_000                    # longueur max du texte d'un cours
MAX_FAILS, LOCK_SECONDS = 5, 15 * 60          # 5 essais ratés -> blocage 15 min

# Formats acceptés (ceux que le site sait afficher dans la page) -> début attendu
# du fichier (contrôle anti-fichier déguisé)
SIGNATURES = {
    "pdf": (b"%PDF-",),
    "png": (b"\x89PNG",),
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
}
IMAGES = {"png", "jpg", "jpeg"}
CONTENT_TYPES = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
}

# Niveaux repris de l'ancien site (id, nom, icône, sous-titre, catégorie, badge)
LEVELS = [
    ("6eme", "6ème", "6️⃣", "Collège · 1ʳᵉ année", "Collège", "Collège"),
    ("5eme", "5ème", "5️⃣", "Collège · 2ᵉ année", "Collège", "Collège"),
    ("4eme", "4ème", "4️⃣", "Collège · 3ᵉ année", "Collège", "Collège"),
    ("3eme", "3ème", "3️⃣", "Collège · Brevet", "Collège", "Brevet"),
    ("2nd", "2nde", "2️⃣", "Lycée · 1ʳᵉ année", "Lycée", "Lycée"),
    ("1L", "1ère L", "📖", "Littéraire", "Lycée", "Lycée"),
    ("1S", "1ère S", "🔬", "Scientifique", "Lycée", "Lycée"),
    ("TA", "Tle A", "✒️", "Terminale Littéraire", "Terminale", "Bac"),
    ("TDC", "Tle D/C", "π", "Sciences & Commerce", "Terminale", "Bac"),
]


def init_db():
    if database.IS_SERVERLESS and not database.USE_PG:
        return
    con = database.connect()
    try:
        database.init_schema(con)
        # La liste LEVELS ci-dessus fait foi : elle crée ou met à jour les niveaux
        # (icônes, noms…) à chaque démarrage, sans toucher aux cours déjà publiés.
        con.executemany(
            "INSERT INTO levels VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name, icon=excluded.icon, sub=excluded.sub, cat=excluded.cat, "
            "badge=excluded.badge, position=excluded.position",
            [(*lv, i) for i, lv in enumerate(LEVELS)],
        )
        con.commit()
    finally:
        con.close()


def load_secret_key():
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        return env
    # En environnement serverless (ex. Vercel), /var/task est en lecture seule
    if os.environ.get("VERCEL"):
        return secrets.token_hex(32)
    path = DATA_DIR / "secret_key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path.read_text().strip()


# Types MIME corrects même si le registre Windows est mal configuré
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")

init_db()
app = Flask(__name__)
app.config.update(
    SECRET_KEY=load_secret_key(),
    MAX_CONTENT_LENGTH=MAX_UPLOAD_MB * 1024 * 1024 * 10,   # plafond global (lot de fichiers)
    MAX_FORM_MEMORY_SIZE=MAX_TEXT_CHARS * 4 + 1024 * 1024,  # champs texte (UTF-8 : 4 octets max/caractère)
    MAX_FORM_PARTS=5000,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",   # mettre 1 en HTTPS
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)


# ── Base de données ─────────────────────────────────────────────────────────
def get_db():
    """Une connexion par requête (issue de la réserve de connexions en PostgreSQL)."""
    if "db" not in g:
        g.db = database.acquire()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        database.release(db)


def get_setting(key):
    """Variables d'environnement ADMIN_SLUG / ADMIN_PASSWORD_HASH prioritaires."""
    env = os.environ.get("ADMIN_" + key.upper())
    if env:
        return env
    row = get_db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── Fichiers (Supabase Storage) ──────────────────────────────────────────────
def _storage_config():
    raw_url = os.environ.get("SUPABASE_URL", "").strip().strip('"').strip("'").rstrip("/")
    if raw_url.endswith("/rest/v1"):
        raw_url = raw_url[:-8].rstrip("/")
    url = raw_url
    key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip().strip('"').strip("'")
    bucket = os.environ.get("SUPABASE_BUCKET", "").strip().strip('"').strip("'")
    if not url or not key or not bucket:
        raise ValueError(
            "Configuration Supabase Storage incomplète "
            "(SUPABASE_URL, SUPABASE_SERVICE_KEY, SUPABASE_BUCKET)."
        )
    return url, key, bucket


def _storage_object_url(stored_name):
    url, _, bucket = _storage_config()
    safe_name = urllib.parse.quote(Path(stored_name).name, safe="")
    return f"{url}/storage/v1/object/{bucket}/{safe_name}"


def ext_of(name):
    return name.rsplit(".", 1)[-1].lower() if name and "." in name else ""


def file_kind(name):
    if not name:
        return None
    ext = ext_of(name)
    return "pdf" if ext == "pdf" else "image" if ext in IMAGES else "other"


def clean_filename(raw):
    name = Path((raw or "").replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    return name[:120].strip()


def save_upload(storage):
    """Contrôle et envoie un fichier vers Supabase Storage. Retourne (nom_affiché, nom_stocké)."""
    shown = clean_filename(storage.filename)
    ext = ext_of(shown)
    if ext not in SIGNATURES:
        raise ValueError(f"Type de fichier non accepté : « {shown} » "
                         f"(autorisés : {', '.join(sorted(SIGNATURES))}).")
    head = storage.stream.read(8)
    storage.stream.seek(0)
    if not any(head.startswith(sig) for sig in SIGNATURES[ext]):
        raise ValueError(f"« {shown} » n'est pas un vrai fichier .{ext}.")
    storage.stream.seek(0, os.SEEK_END)
    size = storage.stream.tell()
    storage.stream.seek(0)
    if size > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError(f"« {shown} » dépasse {MAX_UPLOAD_MB} Mo.")

    _, key, _ = _storage_config()
    stored = f"{uuid.uuid4().hex}.{ext}"
    payload = storage.stream.read()
    ctype = CONTENT_TYPES.get(ext, "application/octet-stream")

    req = urllib.request.Request(
        _storage_object_url(stored),
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "apikey": key,
            "Content-Type": ctype,
            "x-upsert": "true",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status not in (200, 201):
                raise ValueError(f"Échec d'envoi vers Supabase Storage (HTTP {resp.status}).")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ValueError(f"Erreur Supabase Storage ({exc.code}) : {detail}") from exc
    except urllib.error.URLError as exc:
        raise ValueError(f"Connexion impossible à Supabase Storage : {exc.reason}") from exc

    return shown, stored


def fetch_storage_object(stored_name):
    """Télécharge un fichier depuis Supabase Storage et retourne (octets, mimetype)."""
    _, key, _ = _storage_config()
    req = urllib.request.Request(
        _storage_object_url(stored_name),
        method="GET",
        headers={
            "Authorization": f"Bearer {key}",
            "apikey": key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
            ext = ext_of(stored_name)
            ctype = CONTENT_TYPES.get(ext) or resp.headers.get("Content-Type") or "application/octet-stream"
            return data, ctype
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            abort(404)
        abort(502)
    except urllib.error.URLError:
        abort(502)


def remove_file(stored):
    if not stored:
        return
    try:
        _, key, _ = _storage_config()
    except ValueError:
        return
    req = urllib.request.Request(
        _storage_object_url(stored),
        method="DELETE",
        headers={
            "Authorization": f"Bearer {key}",
            "apikey": key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20):
            return
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
    except urllib.error.URLError:
        return


# ── Sécurité : en-têtes, CSRF ───────────────────────────────────────────────
CSP = ("default-src 'self'; script-src 'self'; "
       "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data: blob:; "
       "frame-src 'self'; object-src 'self'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'self'")


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"      # l'adresse admin ne fuit pas
    if not request.path.startswith("/files/"):
        resp.headers["Content-Security-Policy"] = CSP
    if request.path.startswith("/a/"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    elif request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


def verify_csrf():
    sent = request.form.get("csrf", "").encode()
    if not session.get("csrf") or not hmac.compare_digest(sent, session["csrf"].encode()):
        abort(400)


# ── Pages publiques ─────────────────────────────────────────────────────────
@app.get("/")
def home():
    return render_template("index.html")


# anciennes adresses du site
@app.get("/index.html")
def legacy_index():
    return redirect(url_for("home"), 301)


@app.get("/cours.html")
def legacy_cours():
    return redirect(url_for("home") + "#cours", 301)


@app.get("/prepa.html")
def legacy_prepa():
    return redirect(url_for("home") + "#prepa", 301)


# ── API publique (lecture seule) ────────────────────────────────────────────
def course_json(row, full=False):
    data = {
        "id": row["id"],
        "title": row["title"],
        "created_at": row["created_at"],
        "file_kind": file_kind(row["file_name"]),
    }
    if full:
        data.update(
            level_id=row["level_id"],
            content=row["content"],
            file_name=row["file_name"],
            file_url=url_for("serve_file", name=row["file_stored"]) if row["file_stored"] else None,
        )
    return data


@app.get("/api/levels")
def api_levels():
    rows = get_db().execute(
        "SELECT l.id, l.name, l.icon, l.sub, l.cat, l.badge, COUNT(c.id) AS count "
        "FROM levels l LEFT JOIN courses c ON c.level_id = l.id "
        "GROUP BY l.id ORDER BY l.position").fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/api/levels/<level_id>/courses")
def api_level_courses(level_id):
    db = get_db()
    if not db.execute("SELECT 1 FROM levels WHERE id=?", (level_id,)).fetchone():
        abort(404)
    rows = db.execute("SELECT * FROM courses WHERE level_id=? ORDER BY id", (level_id,)).fetchall()
    return jsonify([course_json(r) for r in rows])


@app.get("/api/courses/<int:course_id>")
def api_course(course_id):
    row = get_db().execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
    if not row:
        abort(404)
    return jsonify(course_json(row, full=True))


@app.get("/files/<name>")
def serve_file(name):
    """Sert uniquement les fichiers rattachés à un cours, et seulement à la page du site
    (pas d'ouverture directe de l'adresse du fichier dans un onglet ou un lecteur PDF)."""
    blocked = ("document", "iframe", "frame", "embed", "object")
    if request.headers.get("X-Reader") != "1" or \
            request.headers.get("Sec-Fetch-Dest") in blocked:
        abort(404)
    row = get_db().execute(
        "SELECT file_name FROM courses WHERE file_stored=?", (name,)).fetchone()
    if not row:
        abort(404)
    blob, ctype = fetch_storage_object(name)
    resp = Response(blob, mimetype=ctype)
    resp.headers["Cache-Control"] = "no-store"        # pas de copie gardée par le navigateur
    resp.headers["Vary"] = "X-Reader"
    return resp


# ── Administration (adresse secrète) ────────────────────────────────────────
FAILS = {}     # ip -> [nombre d'échecs, heure du premier échec]


def is_locked(ip):
    rec = FAILS.get(ip)
    if not rec:
        return False
    if time.time() - rec[1] > LOCK_SECONDS:
        FAILS.pop(ip, None)
        return False
    return rec[0] >= MAX_FAILS


def check_slug(slug):
    expected = get_setting("slug")
    if not expected or not hmac.compare_digest(slug.encode(), expected.encode()):
        abort(404)          # une mauvaise adresse est indiscernable d'une page inexistante


def admin_required(view):
    @wraps(view)
    def wrapper(slug, *args, **kwargs):
        check_slug(slug)
        if not session.get("admin"):
            return redirect(url_for("admin_login", slug=slug))
        return view(slug, *args, **kwargs)
    return wrapper


@app.route("/a/<slug>/", methods=["GET", "POST"])
def admin_login(slug):
    check_slug(slug)
    if session.get("admin"):
        return redirect(url_for("admin_dashboard", slug=slug))
    error, status = None, 200
    if request.method == "POST":
        verify_csrf()
        ip = request.remote_addr or "?"
        if is_locked(ip):
            error, status = "Trop d'essais. Réessayez dans quelques minutes.", 429
        elif check_password_hash(get_setting("password_hash") or "x", request.form.get("password", "")):
            FAILS.pop(ip, None)
            session.clear()
            session["admin"] = True
            session.permanent = True
            return redirect(url_for("admin_dashboard", slug=slug))
        else:
            rec = FAILS.setdefault(ip, [0, time.time()])
            rec[0] += 1
            error, status = "Mot de passe incorrect.", 200
    return render_template("admin_login.html", error=error), status


@app.post("/a/<slug>/logout")
@admin_required
def admin_logout(slug):
    verify_csrf()
    session.clear()
    return redirect(url_for("admin_login", slug=slug))


@app.get("/a/<slug>/dashboard")
@admin_required
def admin_dashboard(slug):
    db = get_db()
    levels = db.execute("SELECT * FROM levels ORDER BY position").fetchall()
    grouped = {lv["id"]: [] for lv in levels}
    for c in db.execute("SELECT * FROM courses ORDER BY id").fetchall():
        grouped[c["level_id"]].append(c)
    return render_template("admin.html", levels=levels, grouped=grouped, slug=slug,
                           max_mb=MAX_UPLOAD_MB, total=sum(len(v) for v in grouped.values()))


def valid_level(level_id):
    return get_db().execute("SELECT 1 FROM levels WHERE id=?", (level_id,)).fetchone() is not None


@app.post("/a/<slug>/courses")
@admin_required
def admin_add(slug):
    verify_csrf()
    back = redirect(url_for("admin_dashboard", slug=slug))
    level_id = request.form.get("level_id", "")
    title = request.form.get("title", "").replace("\x00", "").strip()     # PostgreSQL refuse le caractère NUL
    content = request.form.get("content", "").replace("\x00", "").strip()
    upload = request.files.get("file")
    has_file = bool(upload and upload.filename)

    if not valid_level(level_id):
        flash("Choisissez un niveau.", "err")
        return back
    if not title or len(title) > 150:
        flash("Le titre est obligatoire (150 caractères max).", "err")
        return back
    if len(content) > MAX_TEXT_CHARS:
        flash(f"Le texte est trop long ({MAX_TEXT_CHARS:,} caractères max).".replace(",", " "), "err")
        return back
    if not content and not has_file:
        flash("Ajoutez un texte, un fichier, ou les deux.", "err")
        return back

    shown = stored = None
    if has_file:
        try:
            shown, stored = save_upload(upload)
        except ValueError as exc:
            flash(str(exc), "err")
            return back
    get_db().execute(
        "INSERT INTO courses (level_id, title, content, file_name, file_stored, created_at) "
        "VALUES (?,?,?,?,?,?)", (level_id, title, content, shown, stored, now_iso()))
    get_db().commit()
    flash(f"Cours « {title} » ajouté.", "ok")
    return back


@app.post("/a/<slug>/bulk")
@admin_required
def admin_bulk(slug):
    """Import en lot : un cours par fichier, titre = nom du fichier."""
    verify_csrf()
    back = redirect(url_for("admin_dashboard", slug=slug))
    level_id = request.form.get("level_id", "")
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not valid_level(level_id) or not files:
        flash("Choisissez un niveau et au moins un fichier.", "err")
        return back
    added = 0
    for f in files:
        try:
            shown, stored = save_upload(f)
        except ValueError as exc:
            flash(str(exc), "err")
            continue
        title = shown.rsplit(".", 1)[0].replace("_", " ").strip()[:150] or shown
        get_db().execute(
            "INSERT INTO courses (level_id, title, content, file_name, file_stored, created_at) "
            "VALUES (?,?,?,?,?,?)", (level_id, title, "", shown, stored, now_iso()))
        added += 1
    get_db().commit()
    if added:
        flash(f"{added} cours ajouté(s).", "ok")
    return back


@app.post("/a/<slug>/courses/<int:course_id>/delete")
@admin_required
def admin_delete(slug, course_id):
    verify_csrf()
    db = get_db()
    row = db.execute("SELECT title, file_stored FROM courses WHERE id=?", (course_id,)).fetchone()
    if row:
        db.execute("DELETE FROM courses WHERE id=?", (course_id,))
        db.commit()
        remove_file(row["file_stored"])
        flash(f"Cours « {row['title']} » supprimé.", "ok")
    return redirect(url_for("admin_dashboard", slug=slug))


# ── Erreurs ─────────────────────────────────────────────────────────────────
@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(413)
def show_error(err):
    messages = {400: "Requête invalide. Rechargez la page et réessayez.",
                404: "Cette page n'existe pas.",
                413: f"Envoi trop volumineux (max {MAX_UPLOAD_MB} Mo par fichier)."}
    return render_template("error.html", code=err.code, message=messages[err.code]), err.code


# ── Ligne de commande ───────────────────────────────────────────────────────
def read_setting(key):
    con = database.connect()
    try:
        row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None
    finally:
        con.close()


def save_setting(key, value):
    con = database.connect()
    try:
        con.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        con.commit()
    finally:
        con.close()


def cli_setup():
    import getpass
    pw = getpass.getpass("Nouveau mot de passe administrateur (10 caractères min.) : ")
    if len(pw) < 10:
        sys.exit("Trop court.")
    if pw != getpass.getpass("Confirmez le mot de passe : "):
        sys.exit("Les deux mots de passe ne correspondent pas.")
    save_setting("password_hash", generate_password_hash(pw))
    if "--new-slug" in sys.argv or read_setting("slug") is None:
        save_setting("slug", secrets.token_urlsafe(9))
    print("Mot de passe enregistré.")
    cli_show_url()


def cli_show_url():
    slug = read_setting("slug")
    if not slug:
        sys.exit("Rien n'est configuré : lancez d'abord  python app.py setup")
    print(f"Adresse d'administration (à garder secrète) :  /a/{slug}/")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    if command == "setup":
        cli_setup()
    elif command == "show-url":
        cli_show_url()
    else:
        app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")),
                debug=os.environ.get("FLASK_DEBUG") == "1")