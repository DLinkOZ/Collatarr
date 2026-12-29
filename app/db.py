"""Local SQLite cache of what Plex reported, and the queries behind each page."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date

SCHEMA = """
CREATE TABLE IF NOT EXISTS libraries(
  key INTEGER PRIMARY KEY, title TEXT, type TEXT, agent TEXT,
  enabled INTEGER DEFAULT 1, manual INTEGER DEFAULT 0, available INTEGER DEFAULT 1,
  scanned_at TEXT, error TEXT, incomplete INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS items(
  key INTEGER PRIMARY KEY, library_key INTEGER, title TEXT, sort_title TEXT, year INTEGER,
  path TEXT, thumb TEXT, tmdb_id INTEGER, unmatched INTEGER, no_poster INTEGER,
  no_summary INTEGER, no_rating INTEGER, no_year INTEGER,
  versions INTEGER DEFAULT 0, parts INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS items_library ON items(library_key);
CREATE TABLE IF NOT EXISTS tags(
  item_key INTEGER, kind TEXT, tag TEXT, PRIMARY KEY(item_key, kind, tag)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS tags_kind ON tags(kind, tag);
CREATE TABLE IF NOT EXISTS collections(
  key INTEGER PRIMARY KEY, library_key INTEGER, title TEXT, smart INTEGER, size INTEGER);
CREATE TABLE IF NOT EXISTS members(
  item_key INTEGER, collection_key INTEGER, PRIMARY KEY(item_key, collection_key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS members_collection ON members(collection_key);
CREATE TABLE IF NOT EXISTS tmdb_movies(id INTEGER PRIMARY KEY, collection_id INTEGER, fetched REAL);
CREATE TABLE IF NOT EXISTS tmdb_collections(id INTEGER PRIMARY KEY, name TEXT, parts TEXT, fetched REAL);
CREATE TABLE IF NOT EXISTS meta(name TEXT PRIMARY KEY, value TEXT);
"""

NO_TAG = "NOT EXISTS(SELECT 1 FROM tags t WHERE t.item_key=i.key AND t.kind='{}')"
# Every "what's wrong" filter, usable in both lists and counts.
CHECKS = {
    "no_collection": "NOT EXISTS(SELECT 1 FROM members m WHERE m.item_key=i.key)",
    "no_label": NO_TAG.format("label"),
    "no_genre": NO_TAG.format("genre"),
    "unmatched": "i.unmatched=1",
    "gaps": "(i.no_poster=1 OR i.no_summary=1 OR i.no_rating=1 OR i.no_year=1)",
    "no_poster": "i.no_poster=1",
    "no_summary": "i.no_summary=1",
    "no_rating": "i.no_rating=1",
    "no_year": "i.no_year=1",
    "multi_file": "(i.versions>1 OR i.parts>1)",
    "versions": "i.versions>1",
    "split": "i.parts>1",
    "locked": "EXISTS(SELECT 1 FROM tags t WHERE t.item_key=i.key AND t.kind='lock')",
}
SORTS = {"title": "i.sort_title COLLATE NOCASE", "year": "i.year", "path": "i.path COLLATE NOCASE",
         "library": "l.title COLLATE NOCASE"}
ACTIVE = "l.enabled=1 AND l.available=1"
ITEM_COLUMNS = ("key", "library_key", "title", "sort_title", "year", "path", "thumb", "tmdb_id",
                "unmatched", "no_poster", "no_summary", "no_rating", "no_year", "versions", "parts")


class Database:
    def __init__(self, path):
        self.path = str(path)
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        open(self.path, "a").close()
        try:
            os.chmod(self.path, 0o600)  # it can hold the Plex token
        except OSError:
            pass  # some network filesystems don't support this
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            # Databases made before 0.2.0 don't have these yet.
            have = {r["name"] for r in db.execute("PRAGMA table_info(items)")}
            for column in ("versions", "parts"):
                if column not in have:
                    db.execute(f"ALTER TABLE items ADD COLUMN {column} INTEGER DEFAULT 0")
            if "incomplete" not in {r["name"] for r in db.execute("PRAGMA table_info(libraries)")}:
                db.execute("ALTER TABLE libraries ADD COLUMN incomplete INTEGER DEFAULT 1")

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    # --- libraries -------------------------------------------------------
    def libraries(self):
        with self.open() as db:
            return [dict(r) for r in db.execute(
                "SELECT l.*, (SELECT COUNT(*) FROM items i WHERE i.library_key=l.key) items "
                "FROM libraries l ORDER BY l.title COLLATE NOCASE")]

    def save_discovered(self, found):
        """Refresh the library list and keep the user's on/off choices."""
        with self.open() as db:
            db.execute("UPDATE libraries SET available=0 WHERE manual=0")
            for lib in found:
                self._upsert(db, lib, 0)

    def add_manual(self, lib):
        with self.open() as db:
            self._upsert(db, lib, 1)
            db.execute("UPDATE libraries SET enabled=1 WHERE key=?", (lib["key"],))

    @staticmethod
    def _upsert(db, lib, manual):
        db.execute(
            "INSERT INTO libraries(key,title,type,agent,manual) VALUES(?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET title=excluded.title, type=excluded.type, available=1, "
            "agent=CASE WHEN excluded.agent='' THEN agent ELSE excluded.agent END",
            (lib["key"], lib["title"], lib["type"], lib["agent"], manual))

    def set_enabled(self, key, enabled):
        with self.open() as db:
            return db.execute("UPDATE libraries SET enabled=? WHERE key=?", (int(enabled), key)).rowcount

    def set_incomplete(self, key, included):
        """Whether a movie library's films can put a series on the Incomplete page."""
        with self.open() as db:
            return db.execute("UPDATE libraries SET incomplete=? WHERE key=? AND type='movie'",
                              (int(included), key)).rowcount

    def set_error(self, key, message):
        with self.open() as db:
            db.execute("UPDATE libraries SET error=? WHERE key=?", (message, key))

    def replace_library(self, key, items, collections):
        """Swap in a finished scan all at once, so a failed scan never leaves half a library."""
        with self.open() as db:
            mine = "(SELECT key FROM items WHERE library_key=?)"
            db.execute(f"DELETE FROM tags WHERE item_key IN {mine}", (key,))
            db.execute(f"DELETE FROM members WHERE item_key IN {mine}", (key,))
            db.execute("DELETE FROM items WHERE library_key=?", (key,))
            db.execute("DELETE FROM collections WHERE library_key=?", (key,))
            marks = ",".join("?" * len(ITEM_COLUMNS))
            db.executemany(f"INSERT OR REPLACE INTO items({','.join(ITEM_COLUMNS)}) VALUES({marks})",
                           [[i[c] for c in ITEM_COLUMNS] for i in items])
            db.executemany("INSERT OR IGNORE INTO tags VALUES(?,?,?)",
                           [(i["key"], kind, tag) for i in items for kind, tag in i["tags"]])
            known = {i["key"] for i in items}
            for c in collections:
                db.execute("INSERT OR REPLACE INTO collections VALUES(?,?,?,?,?)",
                           (c["key"], key, c["title"], c["smart"], c["size"]))
                db.executemany("INSERT OR IGNORE INTO members VALUES(?,?)",
                               [(m, c["key"]) for m in c["members"] if m in known])
            db.execute("UPDATE libraries SET scanned_at=datetime('now')||'Z', error=NULL WHERE key=?", (key,))

    def forget_scans(self):
        """Drop everything read from Plex, for when the app is pointed at a different server."""
        with self.open() as db:
            for table in ("libraries", "items", "tags", "collections", "members"):
                db.execute(f"DELETE FROM {table}")

    # --- reports ---------------------------------------------------------
    def overview(self):
        checks = ", ".join(f"COALESCE(SUM({sql}),0) {name}" for name, sql in CHECKS.items())
        with self.open() as db:
            return [dict(r) for r in db.execute(
                f"SELECT l.key, l.title, l.type, l.scanned_at, l.error, COUNT(i.key) total, {checks} "
                f"FROM libraries l JOIN items i ON i.library_key=l.key WHERE {ACTIVE} "
                "GROUP BY l.key ORDER BY l.title COLLATE NOCASE")]

    def items(self, library=None, check=None, q=None, collection=None, label=None, genre=None,
              sort="title", desc=False, limit=100, offset=0):
        where, args = [ACTIVE], []
        if library:
            where.append("i.library_key=?")
            args.append(library)
        if check:
            where.append(CHECKS[check])
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(i.title LIKE ? ESCAPE '\\' OR i.path LIKE ? ESCAPE '\\')")
            args += [like, like]
        if collection:
            where.append("EXISTS(SELECT 1 FROM members m WHERE m.item_key=i.key AND m.collection_key=?)")
            args.append(collection)
        for kind, tag in (("label", label), ("genre", genre)):
            if tag:
                where.append("EXISTS(SELECT 1 FROM tags t WHERE t.item_key=i.key AND t.kind=? AND t.tag=?)")
                args += [kind, tag]
        base = f"FROM items i JOIN libraries l ON l.key=i.library_key WHERE {' AND '.join(where)}"
        order = f"{SORTS[sort]} {'DESC' if desc else 'ASC'}, i.sort_title COLLATE NOCASE, i.key"
        with self.open() as db:
            total = db.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
            rows = [dict(r) for r in db.execute(
                f"SELECT i.*, l.title library {base} ORDER BY {order} LIMIT ? OFFSET ?",
                [*args, limit, offset])]
            for row in rows:
                row["tmdb_id"] = row["tmdb_id"] or None
                row.update(label=[], genre=[], lock=[])
                for t in db.execute("SELECT kind,tag FROM tags WHERE item_key=? ORDER BY tag COLLATE NOCASE",
                                    (row["key"],)):
                    row[t["kind"]].append(t["tag"])
                row["collections"] = [dict(c) for c in db.execute(
                    "SELECT c.key,c.title,c.smart FROM members m JOIN collections c ON c.key=m.collection_key "
                    "WHERE m.item_key=? ORDER BY c.title COLLATE NOCASE", (row["key"],))]
        return {"total": total, "items": rows}

    def collections(self):
        with self.open() as db:
            return [dict(r) for r in db.execute(
                "SELECT c.*, l.title library FROM collections c JOIN libraries l ON l.key=c.library_key "
                f"WHERE {ACTIVE} ORDER BY c.title COLLATE NOCASE")]

    def tags(self, kind):
        with self.open() as db:
            rows = db.execute(
                "SELECT t.tag, l.key, l.title, COUNT(*) size FROM tags t "
                "JOIN items i ON i.key=t.item_key JOIN libraries l ON l.key=i.library_key "
                f"WHERE t.kind=? AND {ACTIVE} GROUP BY t.tag, l.key "
                "ORDER BY t.tag COLLATE NOCASE, t.tag, l.title COLLATE NOCASE", (kind,)).fetchall()
        out = {}
        for r in rows:
            entry = out.setdefault(r["tag"], {"tag": r["tag"], "size": 0, "libraries": []})
            entry["size"] += r["size"]
            entry["libraries"].append({"key": r["key"], "title": r["title"], "size": r["size"]})
        return list(out.values())

    def thumb(self, key):
        with self.open() as db:
            row = db.execute("SELECT thumb FROM items WHERE key=?", (key,)).fetchone()
            return row["thumb"] if row else None

    # --- TMDB ------------------------------------------------------------
    def owned_movies(self, library=None, included=False):
        """TMDB IDs of owned films, optionally from one library or only those included in Incomplete."""
        with self.open() as db:
            return {r[0] for r in db.execute(
                "SELECT DISTINCT i.tmdb_id FROM items i JOIN libraries l ON l.key=i.library_key "
                f"WHERE i.tmdb_id IS NOT NULL AND l.type='movie' AND {ACTIVE} AND (? IS NULL OR l.key=?) "
                "AND l.incomplete>=?", (library, library, int(included)))}

    def fresh(self, table, since):
        assert table in ("tmdb_movies", "tmdb_collections")
        with self.open() as db:
            return {r[0] for r in db.execute(f"SELECT id FROM {table} WHERE fetched>?", (since,))}

    def franchise_ids(self, owned):
        with self.open() as db:
            return {r["collection_id"] for r in db.execute(
                "SELECT id,collection_id FROM tmdb_movies WHERE collection_id IS NOT NULL")
                if r["id"] in owned}

    def save_tmdb_movies(self, rows):
        with self.open() as db:
            db.executemany("INSERT OR REPLACE INTO tmdb_movies VALUES(?,?,?)", rows)

    def save_tmdb_collections(self, rows):
        with self.open() as db:
            db.executemany("INSERT OR REPLACE INTO tmdb_collections VALUES(?,?,?,?)", rows)

    def incomplete(self, library=None):
        """Franchises where you own some, but not all, of the released films.

        A franchise is listed if an included library (or the one given) has a film in it. A film in any
        library, included or not, still counts as owned.
        """
        owned, today, out = self.owned_movies(), date.today().isoformat(), []
        wanted = self.franchise_ids(self.owned_movies(library, included=True))
        with self.open() as db:
            rows = db.execute("SELECT * FROM tmdb_collections ORDER BY name COLLATE NOCASE").fetchall()
            have = {}
            for r in db.execute(
                    "SELECT i.key, i.title, i.year, i.tmdb_id, l.title library FROM items i "
                    "JOIN libraries l ON l.key=i.library_key WHERE i.tmdb_id IS NOT NULL AND l.type='movie' "
                    f"AND {ACTIVE} ORDER BY i.year, l.title COLLATE NOCASE"):
                have.setdefault(r["tmdb_id"], []).append(
                    {"key": r["key"], "title": r["title"], "year": r["year"], "library": r["library"]})
        for row in rows:
            if row["id"] not in wanted:
                continue
            released = [p for p in json.loads(row["parts"]) if p["date"] and p["date"] <= today]
            missing = [p for p in released if p["id"] not in owned]
            if missing:
                out.append({"id": row["id"], "name": row["name"], "total": len(released),
                            "owned": len(released) - len(missing),
                            "have": [i for p in sorted(released, key=lambda p: p["date"]) for i in have.get(p["id"], [])],
                            "missing": sorted(missing, key=lambda p: p["date"])})
        return out

    # --- meta ------------------------------------------------------------
    def get_meta(self, name):
        with self.open() as db:
            row = db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
            return row["value"] if row else ""

    def has_meta(self, name):
        with self.open() as db:
            return db.execute("SELECT 1 FROM meta WHERE name=?", (name,)).fetchone() is not None

    def set_meta(self, name, value):
        with self.open() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (name, value))
