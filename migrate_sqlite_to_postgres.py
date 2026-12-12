"""Copie les données d'une base SQLite (school.db) vers PostgreSQL (Supabase, Neon…).

Usage :
    python migrate_sqlite_to_postgres.py                    # data/school.db -> DATABASE_URL
    python migrate_sqlite_to_postgres.py chemin/school.db   # une autre base SQLite
    python migrate_sqlite_to_postgres.py --replace          # vide d'abord les cours de PostgreSQL

Prérequis : DATABASE_URL (postgresql://...) défini, dans le fichier .env ou dans l'environnement.

Copié : niveaux, cours (avec leurs identifiants), réglages (mot de passe haché et adresse
secrète de l'administration). NON copié : les PDF du dossier data/uploads/, qui restent sur
le disque (une base de données n'est pas un stockage de fichiers).
Le script ne modifie jamais la base SQLite : vous pouvez le relancer sans risque.
"""
import sqlite3
import sys
from pathlib import Path

import database

if not database.USE_PG:
    sys.exit("DATABASE_URL (postgresql://...) n'est pas défini : il n'y a pas de destination.")

args = [a for a in sys.argv[1:] if not a.startswith("--")]
replace = "--replace" in sys.argv
source = Path(args[0]) if args else database.SQLITE_PATH
if not source.exists():
    sys.exit(f"Base SQLite introuvable : {source}")

src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)     # lecture seule
src.row_factory = sqlite3.Row
dst = database.connect()

try:
    database.init_schema(dst)
    existing = dst.execute("SELECT COUNT(*) AS n FROM courses").fetchone()["n"]
    if existing and not replace:
        sys.exit(f"PostgreSQL contient déjà {existing} cours. Pour les remplacer par ceux de SQLite, "
                 "relancez avec --replace (sinon vous auriez des doublons).")
    if replace:
        dst.execute("DELETE FROM courses")

    levels = src.execute("SELECT id, name, icon, sub, cat, badge, position FROM levels").fetchall()
    dst.executemany(
        "INSERT INTO levels (id, name, icon, sub, cat, badge, position) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET name=excluded.name, icon=excluded.icon, sub=excluded.sub, "
        "cat=excluded.cat, badge=excluded.badge, position=excluded.position",
        [tuple(r) for r in levels])

    settings = src.execute("SELECT key, value FROM settings").fetchall()
    dst.executemany(
        "INSERT INTO settings (key, value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", [tuple(r) for r in settings])

    courses = src.execute("SELECT id, level_id, title, content, file_name, file_stored, created_at "
                          "FROM courses ORDER BY id").fetchall()
    dst.executemany(
        "INSERT INTO courses (id, level_id, title, content, file_name, file_stored, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        [(r["id"], r["level_id"], r["title"], r["content"].replace("\x00", ""), r["file_name"],
          r["file_stored"], r["created_at"]) for r in courses])
    dst.commit()
    database.fix_sequences(dst)

    # Vérification : mêmes nombres des deux côtés
    ok = True
    for table, n_src in (("levels", len(levels)), ("settings", len(settings)), ("courses", len(courses))):
        n_dst = dst.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
        flag = "OK " if n_dst >= n_src else "ERREUR"
        ok &= n_dst >= n_src
        print(f"{flag}  {table:9s} SQLite : {n_src:4d}   PostgreSQL : {n_dst:4d}")
    keys = {r["key"] for r in settings}
    print("OK   réglages d'administration copiés" if {"slug", "password_hash"} <= keys
          else "Attention : pas d'adresse ou de mot de passe admin dans la base source "
               "(lancez ensuite  python app.py setup).")

    uploads = database.DATA_DIR / "uploads"
    missing = [r["file_stored"] for r in courses if r["file_stored"] and not (uploads / r["file_stored"]).exists()]
    if missing:
        print(f"Attention : {len(missing)} PDF référencés sont absents de {uploads}.")
    print("\nRappel : les PDF (data/uploads/) ne sont pas dans la base ; gardez-les sur un disque "
          "persistant ou dans un stockage de fichiers." if ok else "\nLa copie est incomplète : vérifiez les messages ci-dessus.")
except SystemExit:
    dst.conn.rollback()
    raise
except Exception:
    dst.conn.rollback()
    raise
finally:
    dst.close()
    src.close()
