"""Local database (SQLite, data/team.db): topics, videos, activity, code issues."""
import json
import sqlite3
import threading
import time
from pathlib import Path

from .common import ROOT, redact

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
  id INTEGER PRIMARY KEY, title TEXT, format TEXT, score REAL, status TEXT,
  created REAL, data TEXT);
CREATE TABLE IF NOT EXISTS videos (
  id INTEGER PRIMARY KEY, kind TEXT, topic TEXT, title TEXT, status TEXT, step TEXT,
  origin TEXT, error TEXT, created REAL, updated REAL, data TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, ts REAL, team TEXT, level TEXT, message TEXT, video_id INTEGER);
CREATE TABLE IF NOT EXISTS issues (
  id INTEGER PRIMARY KEY, key TEXT UNIQUE, source TEXT, severity TEXT, title TEXT,
  detail TEXT, suggestion TEXT, file TEXT, status TEXT, first_seen REAL, last_seen REAL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""

DEFAULT_SETTINGS = {
    "autopilot": False,
    "shorts_per_day": 1,
    "longs_per_week": 1,
    "research_hours": 6,
    "code_hours": 12,
    "max_waiting": 4,
}


class Store:
    def __init__(self, path: Path | str = ROOT / "data" / "team.db"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def _exec(self, sql: str, args=()) -> int:
        with self._lock, self._db:
            return self._db.execute(sql, args).lastrowid

    def _rows(self, sql: str, args=()) -> list:
        with self._lock:
            rows = [dict(r) for r in self._db.execute(sql, args)]
        for r in rows:
            if "data" in r:
                r["data"] = json.loads(r["data"] or "{}")
        return rows

    # --- settings and small values
    def get(self, key: str, default=None):
        rows = self._rows("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set(self, key: str, value) -> None:
        self._exec("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))

    def settings(self) -> dict:
        return {**DEFAULT_SETTINGS, **self.get("settings", {})}

    # --- activity feed
    def event(self, team: str, message: str, level: str = "info", video_id: int | None = None) -> None:
        self._exec("INSERT INTO events (ts,team,level,message,video_id) VALUES (?,?,?,?,?)",
                   (time.time(), team, level, redact(message)[:500], video_id))
        self._exec("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - 1000")

    def events(self, limit: int = 60) -> list:
        return self._rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    # --- topics
    def add_topic(self, title: str, fmt: str, score: float, data: dict) -> int:
        return self._exec(
            "INSERT INTO topics (title,format,score,status,created,data) VALUES (?,?,?,?,?,?)",
            (title, fmt, score, "new", time.time(), json.dumps(data)))

    def topics(self, status: str = "new") -> list:
        return self._rows("SELECT * FROM topics WHERE status=? ORDER BY score DESC, id DESC",
                          (status,))

    def topic(self, topic_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM topics WHERE id=?", (topic_id,))
        return rows[0] if rows else None

    def topic_titles(self, limit: int = 150) -> list:
        return [r["title"] for r in
                self._rows("SELECT title FROM topics ORDER BY id DESC LIMIT ?", (limit,))]

    def set_topic_status(self, topic_id: int, status: str) -> None:
        self._exec("UPDATE topics SET status=? WHERE id=?", (status, topic_id))

    def claim_topic(self, topic_id: int) -> bool:
        """Mark a topic as used; False if someone already took it (double click)."""
        with self._lock, self._db:
            return self._db.execute("UPDATE topics SET status='used' WHERE id=? AND status='new'",
                                    (topic_id,)).rowcount == 1

    def expire_topics(self, older_than_days: float) -> int:
        """Trends go stale: retire suggestions nobody used. Hand-made requests stay."""
        with self._lock, self._db:
            return self._db.execute(
                "UPDATE topics SET status='expired' WHERE status='new' AND created < ? "
                "AND json_extract(data,'$.manual') IS NULL",
                (time.time() - older_than_days * 86400,)).rowcount

    # --- videos
    def add_video(self, kind: str, topic: str, origin: str, data: dict) -> int:
        now = time.time()
        return self._exec(
            "INSERT INTO videos (kind,topic,title,status,step,origin,created,updated,data) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (kind, topic, topic, "queued", "", origin, now, now, json.dumps(data)))

    def video(self, video_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM videos WHERE id=?", (video_id,))
        return rows[0] if rows else None

    def videos(self, statuses: tuple | None = None, limit: int = 60) -> list:
        if statuses:
            marks = ",".join("?" * len(statuses))
            return self._rows(f"SELECT * FROM videos WHERE status IN ({marks}) ORDER BY id",
                              statuses)
        return self._rows("SELECT * FROM videos ORDER BY id DESC LIMIT ?", (limit,))

    def update_video(self, video_id: int, data: dict | None = None, **fields) -> None:
        """Set columns, and merge data into the JSON blob (a None value removes a key)."""
        with self._lock:
            if data is not None:
                current = self.video(video_id)["data"]
                current.update(data)
                fields["data"] = json.dumps({k: v for k, v in current.items() if v is not None})
            fields["updated"] = time.time()
            cols = ",".join(f"{k}=?" for k in fields)
            self._exec(f"UPDATE videos SET {cols} WHERE id=?", (*fields.values(), video_id))

    def move_video(self, video_id: int, allowed: tuple, status: str) -> bool:
        """Change status only from an allowed one, so two clicks never act twice."""
        marks = ",".join("?" * len(allowed))
        with self._lock, self._db:
            return self._db.execute(
                f"UPDATE videos SET status=?, updated=? WHERE id=? AND status IN ({marks})",
                (status, time.time(), video_id, *allowed)).rowcount == 1

    def count_videos(self, kind: str, origin: str, since: float) -> int:
        return self._rows("SELECT COUNT(*) AS n FROM videos WHERE kind=? AND origin=? AND created>=?",
                          (kind, origin, since))[0]["n"]

    # --- code issues
    def report_issue(self, key: str, source: str, severity: str, title: str, detail: str = "",
                     suggestion: str = "", file: str = "") -> bool:
        """Insert or refresh an issue; True if it is new or came back after being resolved."""
        now = time.time()
        with self._lock:
            old = self._rows("SELECT * FROM issues WHERE key=?", (key,))
            detail, suggestion = redact(detail)[:4000], redact(suggestion)[:4000]
            if not old:
                self._exec(
                    "INSERT INTO issues (key,source,severity,title,detail,suggestion,file,status,"
                    "first_seen,last_seen) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (key, source, severity, redact(title)[:200], detail, suggestion, file,
                     "open", now, now))
                return True
            row = old[0]
            status = "ignored" if row["status"] == "ignored" else "open"
            self._exec("UPDATE issues SET last_seen=?, status=?, severity=?, detail=?, "
                       "suggestion=? WHERE key=?",
                       (now, status, severity, detail, suggestion or row["suggestion"], key))
            return row["status"] == "resolved"

    def resolve_missing(self, source: str, seen: set) -> int:
        """Close open issues of a source that its latest full check no longer finds."""
        gone = [r["id"] for r in self._rows(
            "SELECT id, key FROM issues WHERE source=? AND status='open'", (source,))
            if r["key"] not in seen]
        for issue_id in gone:
            self.set_issue_status(issue_id, "resolved")
        return len(gone)

    def drop_readings(self) -> None:
        """Forget every open suspicion that came from an older way of reading the code."""
        self._exec("UPDATE issues SET status='resolved' WHERE status='open' AND source LIKE 'leitura:%'")

    def issue_by_key(self, key: str) -> dict | None:
        rows = self._rows("SELECT * FROM issues WHERE key=?", (key,))
        return rows[0] if rows else None

    def issues(self, status: str = "open") -> list:
        return self._rows(
            "SELECT * FROM issues WHERE status=? ORDER BY CASE severity WHEN 'grave' THEN 0 "
            "WHEN 'medio' THEN 1 ELSE 2 END, last_seen DESC", (status,))

    def set_issue_status(self, issue_id: int, status: str) -> None:
        self._exec("UPDATE issues SET status=? WHERE id=?", (status, issue_id))
