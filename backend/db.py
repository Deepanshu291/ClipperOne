#!/usr/bin/env python3
"""
SQLite job & source registry for Simple Clipper Server.
Persists jobs across restarts and avoids re-downloading already-fetched sources.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Iterator, Optional

_LOCK = threading.Lock()
_DB_PATH: Optional[Path] = None

YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def normalize_source_key(source: str) -> str:
    """Canonicalize YouTube URLs (to yt:<id>), other URLs, or local file paths."""
    s = (source or "").strip()
    if not s:
        return ""
    p = Path(s)
    if p.exists():
        return f"file:{p.resolve()}"
    try:
        u = urllib.parse.urlparse(s)
        host = (u.netloc or "").lower()
        if "youtu.be" in host:
            vid = u.path.strip("/").split("/")[0]
            if YT_ID_RE.match(vid):
                return f"yt:{vid}"
        if "youtube.com" in host or "music.youtube.com" in host:
            qs = urllib.parse.parse_qs(u.query)
            if "v" in qs and YT_ID_RE.match(qs["v"][0]):
                return f"yt:{qs['v'][0]}"
            parts = [x for x in u.path.split("/") if x]
            if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed") and YT_ID_RE.match(parts[1]):
                return f"yt:{parts[1]}"
        if u.scheme in ("http", "https"):
            return f"url:{u.scheme}://{host}{u.path}" + (f"?{u.query}" if u.query else "")
    except Exception:
        pass
    return f"raw:{s}"


def init_db(db_path: Path) -> None:
    global _DB_PATH
    _DB_PATH = db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                source_key TEXT NOT NULL,
                title TEXT,
                status TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0,
                stage_detail TEXT,
                error TEXT,
                transcript_source TEXT,
                lang TEXT,
                device TEXT,
                compute_type TEXT,
                word_count INTEGER DEFAULT 0,
                sentence_count INTEGER DEFAULT 0,
                config_json TEXT,
                meta_json TEXT,
                plan_json TEXT,
                rendered_clips_json TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_source_key ON jobs(source_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_updated ON jobs(updated_at DESC)")
        conn.commit()


@contextlib.contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    if _DB_PATH is None:
        raise RuntimeError("Database not initialized; call init_db() first.")
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for col, key in (
        ("config_json", "config"),
        ("meta_json", "meta"),
        ("plan_json", "plan"),
        ("rendered_clips_json", "rendered_clips"),
    ):
        raw = d.pop(col, None)
        d[key] = json.loads(raw) if raw else None
    return d


def upsert_job(job: dict[str, Any]) -> None:
    now = time.time()
    created = float(job.get("created_at") or now)
    updated = float(job.get("updated_at") or now)
    meta = job.get("meta")
    title = job.get("title") or (meta.get("title") if isinstance(meta, dict) else None) or job.get("source")
    with _LOCK, _conn() as conn:
        conn.execute(
            """
            INSERT INTO jobs (
                job_id, source, source_key, title, status, progress, stage_detail, error,
                transcript_source, lang, device, compute_type, word_count, sentence_count,
                config_json, meta_json, plan_json, rendered_clips_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                source=excluded.source,
                source_key=excluded.source_key,
                title=COALESCE(excluded.title, jobs.title),
                status=excluded.status,
                progress=excluded.progress,
                stage_detail=excluded.stage_detail,
                error=excluded.error,
                transcript_source=COALESCE(excluded.transcript_source, jobs.transcript_source),
                lang=COALESCE(excluded.lang, jobs.lang),
                device=COALESCE(excluded.device, jobs.device),
                compute_type=COALESCE(excluded.compute_type, jobs.compute_type),
                word_count=CASE WHEN excluded.word_count > 0 THEN excluded.word_count ELSE jobs.word_count END,
                sentence_count=CASE WHEN excluded.sentence_count > 0 THEN excluded.sentence_count ELSE jobs.sentence_count END,
                config_json=COALESCE(excluded.config_json, jobs.config_json),
                meta_json=COALESCE(excluded.meta_json, jobs.meta_json),
                plan_json=COALESCE(excluded.plan_json, jobs.plan_json),
                rendered_clips_json=COALESCE(excluded.rendered_clips_json, jobs.rendered_clips_json),
                updated_at=excluded.updated_at
            """,
            (
                job["job_id"],
                job.get("source", ""),
                job.get("source_key") or normalize_source_key(job.get("source", "")),
                title,
                job.get("status", "queued"),
                int(job.get("progress", 0)),
                job.get("stage_detail"),
                job.get("error"),
                job.get("transcript_source"),
                job.get("lang"),
                job.get("device"),
                job.get("compute_type"),
                int(job.get("word_count") or 0),
                int(job.get("sentence_count") or 0),
                json.dumps(job.get("config"), ensure_ascii=False) if job.get("config") is not None else None,
                json.dumps(meta, ensure_ascii=False) if meta is not None else None,
                json.dumps(job.get("plan"), ensure_ascii=False) if job.get("plan") is not None else None,
                json.dumps(job.get("rendered_clips"), ensure_ascii=False) if job.get("rendered_clips") is not None else None,
                created,
                updated,
            ),
        )
        conn.commit()


def get_job(job_id: str) -> Optional[dict[str, Any]]:
    with _LOCK, _conn() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None


def list_jobs(limit: int = 100) -> list[dict[str, Any]]:
    with _LOCK, _conn() as conn:
        rows = conn.execute(
            """
            SELECT job_id, source, source_key, title, status, progress, stage_detail, error,
                   transcript_source, lang, device, compute_type, word_count, sentence_count,
                   created_at, updated_at
            FROM jobs
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def find_cached_job_by_source_key(source_key: str, exclude_job_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Find a prior job with the same source_key whose downloaded media file still exists on disk."""
    if not source_key:
        return None
    with _LOCK, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE source_key = ? ORDER BY updated_at DESC",
            (source_key,),
        ).fetchall()
    for r in rows:
        job = _row_to_job(r)
        if exclude_job_id and job["job_id"] == exclude_job_id:
            continue
        meta = job.get("meta") or {}
        f = meta.get("file")
        if f and Path(f).exists():
            return job
    return None


def find_jobs_by_source_key(source_key: str) -> list[dict[str, Any]]:
    if not source_key:
        return []
    with _LOCK, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE source_key = ? ORDER BY created_at DESC",
            (source_key,),
        ).fetchall()
    return [_row_to_job(r) for r in rows]


def delete_job(job_id: str) -> Optional[dict[str, Any]]:
    with _LOCK, _conn() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
        conn.commit()
    return _row_to_job(row)


def mark_stale_jobs_interrupted() -> int:
    """Mark jobs left in an active state across a server restart as interrupted/error so Retry works cleanly."""
    active = ("queued", "downloading", "extracting_transcript", "transcribing_whisper", "planning", "rendering")
    placeholders = ",".join("?" * len(active))
    now = time.time()
    with _LOCK, _conn() as conn:
        cur = conn.execute(
            f"""
            UPDATE jobs
            SET status = 'error',
                error = 'Server restarted while task was running. Click Retry (source is cached).',
                stage_detail = 'Interrupted by server restart — click Retry.',
                updated_at = ?
            WHERE status IN ({placeholders})
            """,
            (now, *active),
        )
        conn.commit()
        return cur.rowcount
