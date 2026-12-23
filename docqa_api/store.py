"""SQLite storage. Every read is scoped to a tenant."""
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, type TEXT NOT NULL, name TEXT NOT NULL, url TEXT,
  cache_key TEXT NOT NULL, status TEXT NOT NULL, error_code TEXT, error_message TEXT,
  total INTEGER, done INTEGER NOT NULL DEFAULT 0, stage TEXT, warning TEXT, ext TEXT, path TEXT, remote_id TEXT,
  created REAL NOT NULL, expires REAL NOT NULL);
CREATE INDEX IF NOT EXISTS files_cache ON files (tenant, cache_key);
CREATE TABLE IF NOT EXISTS segments (
  file_id TEXT NOT NULL REFERENCES files (id) ON DELETE CASCADE,
  position INTEGER NOT NULL, part INTEGER NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY (file_id, position, part));
"""


class Gone(Exception):
    """The file was deleted while it was being processed."""


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        (self.folder / "raw").mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.folder / "docqa.sqlite3", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        for pragma in ("journal_mode = WAL", "foreign_keys = ON", "secure_delete = ON"):
            self.db.execute(f"PRAGMA {pragma}")
        self.db.executescript(SCHEMA)

    def close(self):
        with self.lock:
            self.db.close()

    def query(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def raw_path(self, file_id):
        return self.folder / "raw" / file_id

    def create_or_reuse(self, tenant, kind, name, url, cache_key, ext, *, retention, max_age=None, raw=None):
        """Return (row, created). raw is an uploaded temporary file to adopt."""
        now = time.time()
        with self.lock:
            for row in self.query("SELECT * FROM files WHERE tenant = ? AND cache_key = ? AND status != 'failed' "
                                  "AND expires > ? ORDER BY created DESC LIMIT 1", tenant, cache_key, now):
                if max_age is None or now - row["created"] < max_age:
                    return row, False
            file_id = "file_" + uuid.uuid4().hex
            path = None
            if raw:
                path = self.raw_path(file_id)
                Path(raw).replace(path)
            self.db.execute("INSERT INTO files (id, tenant, type, name, url, cache_key, status, ext, path, created, expires) "
                            "VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
                            (file_id, tenant, kind, name, url, cache_key, ext, path and str(path), now, now + retention))
            return self.internal(file_id), True

    def get(self, tenant, file_id):
        rows = self.query("SELECT * FROM files WHERE id = ? AND tenant = ? AND expires > ?", file_id, tenant, time.time())
        return rows[0] if rows else None

    def internal(self, file_id):
        rows = self.query("SELECT * FROM files WHERE id = ?", file_id)
        if not rows:
            raise Gone
        return rows[0]

    def update(self, file_id, **values):
        names = ", ".join(f"{name} = ?" for name in values)
        with self.lock:
            if not self.db.execute(f"UPDATE files SET {names} WHERE id = ?", (*values.values(), file_id)).rowcount:
                raise Gone

    def add_segments(self, file_id, items, *, position=None, done=0):
        """Store segments. position defaults to the numeric page, else list order."""
        with self.lock:
            self.db.execute("BEGIN")
            try:
                for index, item in enumerate(items):
                    place = position if position is not None else item["value"] if item["kind"] == "page" else 0
                    self.db.execute("INSERT INTO segments VALUES (?, ?, ?, ?, ?, ?)",
                                    (file_id, place, index, item["kind"], str(item["value"]), item["text"]))
                self.db.execute("UPDATE files SET done = done + ? WHERE id = ?", (done, file_id))
                self.db.execute("COMMIT")
            except sqlite3.IntegrityError:
                self.db.execute("ROLLBACK")
                raise Gone from None
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def segments(self, file_id):
        return self.query("SELECT * FROM segments WHERE file_id = ? ORDER BY position, part", file_id)

    def clear_segments(self, file_id):
        with self.lock:
            self.db.execute("DELETE FROM segments WHERE file_id = ?", (file_id,))
            self.db.execute("UPDATE files SET done = 0 WHERE id = ?", (file_id,))

    def characters(self, file_id):
        return self.query("SELECT COALESCE(SUM(LENGTH(text)), 0) FROM segments WHERE file_id = ?", file_id)[0][0]

    def drop_raw(self, file_id):
        self.raw_path(file_id).unlink(missing_ok=True)
        with self.lock:
            self.db.execute("UPDATE files SET path = NULL WHERE id = ?", (file_id,))

    def delete(self, file_id):
        """Remove a file and its text. Returns the remote id to delete, if any."""
        with self.lock:
            row = self.internal(file_id)
            self.db.execute("DELETE FROM files WHERE id = ?", (file_id,))
        self.raw_path(file_id).unlink(missing_ok=True)
        return row["remote_id"]

    def expired(self):
        return [row["id"] for row in self.query("SELECT id FROM files WHERE expires <= ?", time.time())]

    def unfinished(self):
        return self.query("SELECT * FROM files WHERE status IN ('queued', 'processing')")
