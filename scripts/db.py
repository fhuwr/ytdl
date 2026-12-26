"""База данных SQLite."""
import contextlib
import json
import os
import sqlite3

import config
import tools

log = tools.get_logger("db")

# ==================== DATABASE (SQLite) ====================
# имена load_jsonl/save_jsonl оставлены, чтобы не менять остальной код

DB_FILE = os.path.join(config.DB_DIR, "videos.db")


def _put(con, rec):
    con.execute("INSERT OR REPLACE INTO videos VALUES (?, ?, ?, ?, ?)",
                (rec["video_id"], rec.get("channel_id"), rec.get("upload_date"),
                 int(bool(rec.get("downloaded"))), json.dumps(rec, ensure_ascii=False)))


@contextlib.contextmanager
def _db():
    os.makedirs(config.DB_DIR, exist_ok=True)
    con = sqlite3.connect(DB_FILE, timeout=30)
    try:
        with con:  # одна транзакция
            if con.execute("PRAGMA user_version").fetchone()[0] == 0:
                con.execute("CREATE TABLE IF NOT EXISTS videos (video_id TEXT PRIMARY KEY, "
                            "channel_id TEXT, upload_date INTEGER, downloaded INTEGER, data TEXT)")
                if os.path.isfile(config.VIDEOS_JSONL):  # разовый перенос старой базы
                    with open(config.VIDEOS_JSONL, encoding="utf-8") as f:
                        for line in f:
                            try:
                                _put(con, json.loads(line))
                            except (ValueError, KeyError):
                                log.warning("bad jsonl line: %s", line[:120])
                con.execute("PRAGMA user_version = 1")
            yield con
    finally:
        con.close()


def load_jsonl():
    """Return dict {video_id: record}."""
    with _db() as con:
        return {vid: json.loads(data) for vid, data in con.execute("SELECT video_id, data FROM videos")}


def save_jsonl(records):
    """Replace the whole table with records."""
    with _db() as con:
        con.execute("DELETE FROM videos")
        for rec in records.values():
            _put(con, rec)


def upsert_record(record):
    """Insert or update one record. downloaded comes from the new record."""
    with _db() as con:
        row = con.execute("SELECT data FROM videos WHERE video_id = ?", (record["video_id"],)).fetchone()
        old = json.loads(row[0]) if row else {}
        if old.get("downloaded") and record.get("downloaded"):
            for k in ("size_mb", "quality"):
                if record.get(k) is None:
                    record[k] = old.get(k)
        _put(con, record)
    return record
