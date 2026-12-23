"""N'djamena University : site des cours (Flask + SQLite).

Public  : consultation des cours, sans aucun compte ni lien de connexion.
Admin   : ajout / suppression des cours, uniquement via une adresse secrète
          (voir `python app.py setup`) protégée par mot de passe.
"""
import hmac
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
SUPABASE_BUCKET = os.environ.get("SUPABASE_BUCKET", "")

def _supabase_storage_ready():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_KEY and SUPABASE_BUCKET)

def _supabase_object_url(stored_name):
    encoded = urllib.parse.quote(stored_name)
    return f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}/{encoded}"

def _supabase_headers(content_type=None, upsert=False):
    h = {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}", "apikey": SUPABASE_SERVICE_KEY}
    if content_type:
        h["Content-Type"] = content_type
    if upsert:
        h["x-upsert"] = "true"
    return h

import secrets
import sqlite3
import database
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import (Response, Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, send_from_directory, session, stream_with_context, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

# ── Chemins et réglages ─────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = Path("/tmp/data") if os.environ.get("VERCEL") else (BASE_DIR / "data")
DATA_DIR = Path(os.environ.get("DATA_DIR", DEFAULT_DATA_DIR))
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "school.db"
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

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

# Niveaux repris de l'ancien site (id, nom, icône, sous-titre, catégorie, badge)
LEVELS = [
    ("6eme", "6ème", "fa-solid fa-6", "Collège · 1ʳᵉ année", "Collège", "Collège"),
    ("5eme", "5ème", "fa-solid fa-5", "Collège · 2ᵉ année", "Collège", "Collège"),
    ("4eme", "4ème", "fa-solid fa-4", "Collège · 3ᵉ année", "Collège", "Collège"),
    ("3eme", "3ème", "fa-solid fa-3", "Collège · Brevet", "Collège", "Brevet"),
    ("2nd", "2nde", "fa-solid fa-2", "Lycée · 1ʳᵉ année", "Lycée", "Lycée"),
    ("1L", "1ère L", "fa-solid fa-book-open", "Littéraire", "Lycée", "Lycée"),
    ("1S", "1ère S", "fa-solid fa-flask", "Scientifique", "Lycée", "Lycée"),
    ("TA", "Tle A", "fa-solid fa-scroll", "Terminale Littéraire", "Terminale", "Bac"),
    ("TDC", "Tle D/C", "fa-solid fa-square-root-variable", "Sciences & Commerce", "Terminale", "Bac"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS levels (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, icon TEXT NOT NULL, sub TEXT NOT NULL,
    cat TEXT NOT NULL, badge TEXT NOT NULL, position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level_id TEXT NOT NULL REFERENCES levels(id),
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    file_name TEXT,            -- nom d'origine (affiché)
    file_stored TEXT,          -- nom aléatoire sur le disque
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_courses_level ON courses(level_id, id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def init_db():
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    # La liste LEVELS ci-dessus fait foi : elle crée ou met à jour les niveaux
    # (icônes, noms…) à chaque démarrage, sans toucher aux cours déjà publiés.
    con.executemany(
        "INSERT INTO levels VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "name=excluded.name, icon=excluded.icon, sub=excluded.sub, cat=excluded.cat, "
        "badge=excluded.badge, position=excluded.position",
        [(*lv, i) for i, lv in enumerate(LEVELS)],
    )
    con.commit()
    con.close()


def load_secret_key():
    env = os.environ.get("SECRET_KEY")
    if env:
        return env
    path = DATA_DIR / "secret_key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path.read_text().strip()


# ── Publicités (activation / désactivation automatique) ──────────────────────
def ads_enabled():
    return os.environ.get("ADS_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")


def get_ads_config():
    enabled = ads_enabled()
    return {
        "ADS_ENABLED": enabled,
        "ADS_PROVIDER": os.environ.get("ADS_PROVIDER", "adsterra").strip().lower(),
        "ADS_TOP_SLOT": os.environ.get("ADS_TOP_SLOT", "").strip(),
        "ADS_BOTTOM_SLOT": os.environ.get("ADS_BOTTOM_SLOT", "").strip(),
    }


# Types MIME corrects même si le registre Windows est mal configuré
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")

if not database.USE_PG:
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


@app.context_processor
def inject_ads_config():
    return get_ads_config()


# ── Base de données ─────────────────────────────────────────────────────────
_schema_ready = False
_schema_lock = threading.Lock()


def get_db():
    global _schema_ready
    if "db" not in g:
        g.db = database.acquire()
        if g.db.pg and not _schema_ready:
            with _schema_lock:
                if not _schema_ready:
                    database.init_schema(g.db)
                    _schema_ready = True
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


# ── Fichiers ────────────────────────────────────────────────────────────────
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
    """Contrôle et enregistre un fichier. Retourne (nom_affiché, nom_stocké)."""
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
    stored = f"{uuid.uuid4().hex}.{ext}"
    if _supabase_storage_ready():
        raw = storage.stream.read()
        storage.stream.seek(0)
        ctype = storage.mimetype or mimetypes.guess_type(stored)[0] or "application/octet-stream"
        req = urllib.request.Request(
            _supabase_object_url(stored),
            data=raw,
            headers=_supabase_headers(content_type=ctype, upsert=True),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30):
                pass
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Erreur upload Supabase Storage ({exc.code})") from exc
    else:
        storage.save(UPLOAD_DIR / stored)
    return shown, stored


def remove_file(stored):
    if not stored:
        return
    if _supabase_storage_ready():
        req = urllib.request.Request(
            _supabase_object_url(stored),
            headers=_supabase_headers(),
            method="DELETE",
        )
        try:
            with urllib.request.urlopen(req, timeout=15):
                pass
        except urllib.error.HTTPError as exc:
            if exc.code not in (400, 404):
                raise RuntimeError(f"Erreur suppression Supabase Storage ({exc.code})") from exc
    else:
        (UPLOAD_DIR / stored).unlink(missing_ok=True)


# ── Sécurité : en-têtes, CSRF ───────────────────────────────────────────────
def build_csp():
    script_src = "'self'"
    style_src = "'self' 'unsafe-inline' https://fonts.googleapis.com"
    img_src = "'self' data: blob:"
    frame_src = "'self'"
    connect_src = "'self'"
    worker_src = "'self'"
    manifest_src = "'self'"
    ad_domains = (
        "https://*.adsterra.com https://*.highperformanceformat.com "
        "https://*.effectivegatecpm.com https://*.monetag.com "
        "https://3nbf4.com https://*.3nbf4.com "
        "https://nap5k.com https://*.nap5k.com "
        "https://my.rtmark.net https://*.rtmark.net "
        "https://jhnwr.com https://*.jhnwr.com "
        "https://aichouphaugn.com https://*.aichouphaugn.com"
    )
    if ads_enabled():
        script_src = f"'self' 'unsafe-inline' {ad_domains}"
        img_src = f"'self' data: blob: {ad_domains}"
        frame_src = f"'self' {ad_domains}"
        connect_src = f"'self' {ad_domains}"
    elif request.path == "/sw.js":
        script_src = "'self' https://3nbf4.com https://*.3nbf4.com"
        connect_src = "'self' https://3nbf4.com https://*.3nbf4.com"
    return (
        f"default-src 'self'; script-src {script_src}; "
        f"style-src {style_src}; "
        f"font-src 'self' https://fonts.gstatic.com; img-src {img_src}; "
        f"connect-src {connect_src}; worker-src {worker_src}; manifest-src {manifest_src}; "
        f"frame-src {frame_src}; object-src 'self'; base-uri 'none'; "
        f"form-action 'self'; frame-ancestors 'self'"
    )


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"      # l'adresse admin ne fuit pas
    if not request.path.startswith("/files/"):
        resp.headers["Content-Security-Policy"] = build_csp()
    if request.path.startswith("/a/"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    elif request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "public, max-age=30, stale-while-revalidate=120"
    return resp


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token
app.jinja_env.globals["ads_enabled"] = ads_enabled


# ── Pages publiques ─────────────────────────────────────────────────────────
@app.get("/")
def home():
    return render_template("index.html")


@app.get("/sw.js")
def monetag_service_worker():
    sw_path = BASE_DIR / "sw.js"
    if not sw_path.is_file():
        abort(404)
    resp = send_from_directory(
        BASE_DIR,
        "sw.js",
        mimetype="application/javascript; charset=utf-8",
        max_age=0,
    )
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp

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
    rows = db.execute(
        "SELECT id, title, file_name, created_at FROM courses WHERE level_id=? ORDER BY id",
        (level_id,),
    ).fetchall()
    if not rows and not db.execute("SELECT 1 FROM levels WHERE id=?", (level_id,)).fetchone():
        abort(404)
    return jsonify([course_json(r) for r in rows])


@app.get("/api/courses/<int:course_id>")
def api_course(course_id):
    row = get_db().execute(
        "SELECT id, level_id, title, content, file_name, file_stored, created_at "
        "FROM courses WHERE id=?",
        (course_id,),
    ).fetchone()
    if not row:
        abort(404)
    return jsonify(course_json(row, full=True))


@app.get("/files/<name>")
def serve_file(name):
    """Sert uniquement les fichiers rattachés à un cours, et seulement à la page du site
    (pas d'ouverture directe de l'adresse du fichier dans un onglet ou un lecteur PDF)."""
    # Seul le lecteur du site (static/js/site.js) envoie cet en-tête : l'adresse du fichier
    # ouverte à la main, dans un onglet ou dans un lecteur PDF, ne donne rien.
    if request.headers.get("X-Reader") != "1" or \
            request.headers.get("Sec-Fetch-Dest") in ("document", "iframe", "frame", "embed", "object"):
        abort(404)
    row = get_db().execute("SELECT 1 FROM courses WHERE file_stored=?", (name,)).fetchone()
    if not row:
        abort(404)
    if _supabase_storage_ready():
        req_headers = _supabase_headers()
        range_header = request.headers.get("Range")
        if range_header:
            req_headers["Range"] = range_header
        req = urllib.request.Request(
            _supabase_object_url(name),
            headers=req_headers,
            method="GET",
        )
        try:
            remote = urllib.request.urlopen(req, timeout=30)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                abort(404)
            if exc.code == 416:
                return Response(status=416)
            raise RuntimeError(f"Erreur lecture Supabase Storage ({exc.code})") from exc

        ctype = remote.headers.get("Content-Type") or mimetypes.guess_type(name)[0] or "application/pdf"

        def stream_chunks():
            try:
                while True:
                    chunk = remote.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                remote.close()

        resp = Response(stream_with_context(stream_chunks()), status=remote.status, mimetype=ctype)
        for hdr in ("Content-Length", "Content-Range"):
            if remote.headers.get(hdr):
                resp.headers[hdr] = remote.headers[hdr]
        resp.headers["Accept-Ranges"] = remote.headers.get("Accept-Ranges") or "bytes"
    else:
        resp = send_from_directory(UPLOAD_DIR, name, as_attachment=False, max_age=0)
    resp.headers["Cache-Control"] = "private, max-age=300"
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
                           level_icons={lv[0]: lv[2] for lv in LEVELS},
                           max_mb=MAX_UPLOAD_MB, total=sum(len(v) for v in grouped.values()))


def valid_level(level_id):
    return get_db().execute("SELECT 1 FROM levels WHERE id=?", (level_id,)).fetchone() is not None


@app.post("/a/<slug>/courses")
@admin_required
def admin_add(slug):
    verify_csrf()
    back = redirect(url_for("admin_dashboard", slug=slug))
    level_id = request.form.get("level_id", "")
    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()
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
def cli_setup():
    import getpass
    pw = getpass.getpass("Nouveau mot de passe administrateur (10 caractères min.) : ")
    if len(pw) < 10:
        sys.exit("Trop court.")
    if pw != getpass.getpass("Confirmez le mot de passe : "):
        sys.exit("Les deux mots de passe ne correspondent pas.")
    con = sqlite3.connect(DB_PATH)
    put = "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    con.execute(put, ("password_hash", generate_password_hash(pw)))
    if "--new-slug" in sys.argv or not con.execute("SELECT 1 FROM settings WHERE key='slug'").fetchone():
        con.execute(put, ("slug", secrets.token_urlsafe(9)))
    con.commit()
    con.close()
    print("Mot de passe enregistré.")
    cli_show_url()


def cli_show_url():
    con = sqlite3.connect(DB_PATH)
    row = con.execute("SELECT value FROM settings WHERE key='slug'").fetchone()
    con.close()
    if not row:
        sys.exit("Rien n'est configuré : lancez d'abord  python app.py setup")
    print(f"Adresse d'administration (à garder secrète) :  /a/{row[0]}/")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    if command == "setup":
        cli_setup()
    elif command == "show-url":
        cli_show_url()
    else:
        app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")),
                debug=os.environ.get("FLASK_DEBUG") == "1")