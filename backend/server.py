#!/usr/bin/env python3
"""
Simple Clipper — Full Pipeline Server (Local & Kaggle).

Two-stage interactive flow (persisted in SQLite + disk so sources never re-download on failure):
  Stage 1: Download / reuse source + extract captions or transcribe with GPU Whisper -> registers job in DB.
  Stage 2: Unlock Clip Settings & AI Planner (Ollama / Gemini Free Tier / Heuristic) -> Review -> FFmpeg Render + QA.
"""

from __future__ import annotations

import ctypes
import html
import json
import os
import re
import shutil
import site
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse

from db import (
    delete_job as db_delete_job,
    find_cached_job_by_source_key,
    find_jobs_by_source_key,
    get_job as db_get_job,
    init_db,
    list_jobs as db_list_jobs,
    mark_stale_jobs_interrupted,
    normalize_source_key,
    upsert_job,
)
from llm_planner import (
    SUGGESTED_GEMINI_MODELS,
    detect_ollama,
    plan_clips,
    pull_ollama_model,
)
from renderer import STYLES, has_nvenc, render_clip

# ---------------------------------------------------------------------------
# Configuration & Globals
# ---------------------------------------------------------------------------
_DEFAULT_WORK = Path(__file__).resolve().parent.parent / "clipper_jobs"
WORK_ROOT = Path(os.environ.get("CLIPPER_WORK_DIR", str(_DEFAULT_WORK if _DEFAULT_WORK.exists() else Path("./clipper_jobs")))).resolve()
WORK_ROOT.mkdir(parents=True, exist_ok=True)
init_db(WORK_ROOT / "clipper.db")
mark_stale_jobs_interrupted()

YT_CMD = [sys.executable, "-m", "yt_dlp"]
END_RE = re.compile(r"[.?!।]$")
TAG_RE = re.compile(r"<[^>]+>")
NON_SPEECH_RE = re.compile(
    r"\[[^\]]*\]|\(\s*(?:background\s+)?(?:music|sangeet|संगीत|म्यूज़िक|म्यूजिक|गाना|ध्वनि|वाद्यसंगीत|applause|laughter|cheering|sigh|silence|noise|inaudible|तालियाँ|हँसी)[^)]*\)|[♪♫♬]+",
    re.I,
)
SOLO_MUSIC_RE = re.compile(r"^(?:music|sangeet|संगीत|म्यूज़िक|म्यूजिक|वाद्यसंगीत)$", re.I)
VTT_TIME_RE = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})"
)

JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=int(os.environ.get("CLIPPER_MAX_WORKERS", "2")))
_CUDA_DLLS_READY = False
_MODEL_CACHE: dict[tuple[str, str, str], tuple[Any, threading.Lock]] = {}
_MODEL_CACHE_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Environment / Subprocess Helpers
# ---------------------------------------------------------------------------
def _setup_cuda_dlls() -> None:
    """Register pip-installed NVIDIA CUDA 12 library dirs on Windows (PATH) and Linux/Kaggle (RTLD_GLOBAL)."""
    global _CUDA_DLLS_READY
    if _CUDA_DLLS_READY:
        return
    roots = list(dict.fromkeys([*site.getsitepackages(), site.getusersitepackages()]))
    lib_dirs: list[Path] = []
    for root in roots:
        nv = Path(root) / "nvidia"
        if not nv.is_dir():
            continue
        for sub in nv.iterdir():
            for leaf in ("bin", "lib"):
                d = sub / leaf
                if d.is_dir():
                    lib_dirs.append(d)

    for d in lib_dirs:
        ds = str(d)
        if os.name == "nt":
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(ds)
                except OSError:
                    pass
            if ds not in os.environ.get("PATH", ""):
                os.environ["PATH"] = ds + os.pathsep + os.environ.get("PATH", "")
        else:
            if ds not in os.environ.get("LD_LIBRARY_PATH", ""):
                os.environ["LD_LIBRARY_PATH"] = ds + os.pathsep + os.environ.get("LD_LIBRARY_PATH", "")
            rtld_global = getattr(ctypes, "RTLD_GLOBAL", 0)
            for pattern in ("libcublasLt.so*", "libcublas.so*", "libcudnn*.so*"):
                for so in sorted(d.glob(pattern)):
                    try:
                        ctypes.CDLL(str(so), mode=rtld_global)
                    except OSError:
                        pass
    _CUDA_DLLS_READY = True


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def _get_cuda_info() -> dict[str, Any]:
    """Inspect CUDA GPU availability and supported CTranslate2 compute types."""
    _setup_cuda_dlls()
    gpu_count = 0
    supported: list[str] = []
    gpu_name: Optional[str] = None
    try:
        import ctranslate2
        gpu_count = ctranslate2.get_cuda_device_count()
        if gpu_count > 0:
            supported = sorted(ctranslate2.get_supported_compute_types("cuda"))
    except Exception:
        pass
    if gpu_count > 0 and shutil.which("nvidia-smi"):
        r = _run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"])
        if r.returncode == 0 and r.stdout.strip():
            gpu_name = r.stdout.strip().splitlines()[0].strip()
    return {"cuda_gpus": gpu_count, "gpu_name": gpu_name, "supported_compute_types": supported}


def _hms(t: float) -> str:
    sec = max(0, int(t))
    if sec >= 3600:
        return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60}:{sec % 60:02d}"


def _slug(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:max_len] or "media"


def _probe(path: Path) -> dict[str, Any]:
    r = _run([
        "ffprobe", "-v", "error",
        "-show_entries", "stream=index,codec_type,codec_name,width,height:stream_tags=language:format=duration",
        "-of", "json", str(path),
    ])
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    subs = [
        {
            "index": s.get("index"),
            "codec": s.get("codec_name"),
            "lang": (s.get("tags") or {}).get("language", "und"),
        }
        for s in streams if s.get("codec_type") == "subtitle"
    ]
    return {
        "width": int(v.get("width", 0) or 0),
        "height": int(v.get("height", 0) or 0),
        "duration": float((data.get("format") or {}).get("duration", 0) or 0),
        "subtitle_streams": subs,
    }


def _get_job_state(job_id: str) -> Optional[dict[str, Any]]:
    with JOBS_LOCK:
        j = JOBS.get(job_id)
        if j is not None:
            return dict(j)
    j = db_get_job(job_id)
    if j is None:
        return None
    # Hydrate transcript_txt / sentences from disk if present
    tr_txt_p = WORK_ROOT / job_id / "transcript.txt"
    tr_json_p = WORK_ROOT / job_id / "transcript.json"
    if tr_txt_p.exists():
        j["transcript_txt"] = tr_txt_p.read_text(encoding="utf-8", errors="replace")
    if tr_json_p.exists():
        try:
            tr_obj = json.loads(tr_json_p.read_text(encoding="utf-8"))
            j["sentences"] = tr_obj.get("sents") or []
        except Exception:
            pass
    with JOBS_LOCK:
        JOBS[job_id] = dict(j)
    return j


def _update_job(job_id: str, **fields: Any) -> None:
    with JOBS_LOCK:
        if job_id not in JOBS:
            existing = db_get_job(job_id)
            if existing:
                JOBS[job_id] = existing
        if job_id in JOBS:
            JOBS[job_id].update(fields)
            JOBS[job_id]["updated_at"] = time.time()
            snapshot = dict(JOBS[job_id])
        else:
            snapshot = None
    if snapshot is not None:
        upsert_job(snapshot)


def _load_job_disk(job_id: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    job_dir = WORK_ROOT / job_id
    meta_p = job_dir / "meta.json"
    tr_p = job_dir / "transcript.json"
    if not meta_p.exists() or not tr_p.exists():
        raise HTTPException(status_code=404, detail="Job transcript not ready")
    return (
        job_dir,
        json.loads(meta_p.read_text(encoding="utf-8")),
        json.loads(tr_p.read_text(encoding="utf-8")),
    )


# ---------------------------------------------------------------------------
# Stage 1A: Download / Reuse Cached Source
# ---------------------------------------------------------------------------
def download_or_reuse_source(
    job_id: str,
    job_dir: Path,
    source: str,
    source_key: str,
    height: int = 1080,
    audio_only: bool = False,
    force_redownload: bool = False,
) -> tuple[Path, dict[str, Any], bool, bool]:
    """
    Resolve local file, already-downloaded job file, cached prior download, or download via yt-dlp.
    Returns (media_path, meta, is_url, reused_cache).
    """
    meta_p = job_dir / "meta.json"
    if not force_redownload and meta_p.exists():
        try:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            f = meta.get("file")
            if f and Path(f).exists():
                return Path(f), meta, bool(meta.get("is_url", False)), True
        except Exception:
            pass

    if not force_redownload:
        cached = find_cached_job_by_source_key(source_key, exclude_job_id=job_id)
        if cached and cached.get("meta"):
            c_meta = dict(cached["meta"])
            c_file = Path(c_meta["file"])
            if c_file.exists():
                # Link/reuse cached media file into this job's folder (or reference it directly)
                target = job_dir / c_file.name
                if not target.exists():
                    try:
                        os.link(c_file, target)
                    except OSError:
                        target = c_file
                c_meta["file"] = str(target.resolve())
                c_meta["reused_from_job"] = cached["job_id"]
                return target.resolve(), c_meta, bool(c_meta.get("is_url", False)), True

    src_path = Path(source)
    if src_path.exists() and src_path.is_file():
        info = _probe(src_path)
        meta = {
            "id": _slug(src_path.stem),
            "title": src_path.stem,
            "source": str(src_path.resolve()),
            "file": str(src_path.resolve()),
            "is_url": False,
            **info,
        }
        return src_path.resolve(), meta, False, False

    r_info = _run(YT_CMD + ["--skip-download", "--dump-single-json", "--no-warnings", "--no-playlist", "--", source])
    if r_info.returncode != 0 or not r_info.stdout.strip():
        err = (r_info.stderr.strip().splitlines() or ["yt-dlp metadata fetch failed"])[-1]
        raise RuntimeError(f"yt-dlp failed: {err}")

    info = json.loads(r_info.stdout)
    if info.get("is_live"):
        raise RuntimeError("Live streams are not supported until the stream ends.")

    vid = info.get("id") or _slug(info.get("title") or "video")
    fmt = "ba/b" if audio_only else f"bv*[height<={height}]+ba/b"
    out_tpl = str(job_dir / "source.%(ext)s")

    existing = next((p for p in job_dir.glob("source.*") if not p.name.endswith((".part", ".json", ".vtt", ".srt", ".json3"))), None)
    if not existing or force_redownload:
        r_dl = _run(YT_CMD + ["-N", "8", "-f", fmt, "--merge-output-format", "mp4", "-o", out_tpl, "--", source])
        existing = next((p for p in job_dir.glob("source.*") if not p.name.endswith((".part", ".json", ".vtt", ".srt", ".json3"))), None)
        if not existing:
            err = (r_dl.stderr.strip().splitlines() or ["download failed"])[-1]
            raise RuntimeError(f"Download failed: {err}")

    probed = _probe(existing)
    meta = {
        "id": vid,
        "title": info.get("title") or vid,
        "url": info.get("webpage_url") or source,
        "language": info.get("language"),
        "file": str(existing.resolve()),
        "is_url": True,
        "heatmap": info.get("heatmap"),
        "chapters": info.get("chapters") or [],
        "available_subtitles": list((info.get("subtitles") or {}).keys()),
        "available_auto_captions": list((info.get("automatic_captions") or {}).keys()),
        **probed,
    }
    return existing.resolve(), meta, True, False


# ---------------------------------------------------------------------------
# Stage 1B: Extract Existing Transcript From Source
# ---------------------------------------------------------------------------
def _strip_non_speech(text: str) -> str:
    """Remove [Music]/(संगीत)/♪ annotations and standalone 'संगीत'/'Music' hallucinations."""
    cleaned = re.sub(r"\s+", " ", NON_SPEECH_RE.sub(" ", text)).strip()
    bare = re.sub(r"[\s.,?!।\"'’\-:;()\[\]]+", "", cleaned)
    if not bare or SOLO_MUSIC_RE.match(bare):
        return ""
    return cleaned


def _parse_json3(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    words: list[dict[str, Any]] = []
    for ev in data.get("events") or []:
        t0_ms = ev.get("tStartMs")
        segs = ev.get("segs")
        if t0_ms is None or not segs:
            continue
        dur_ms = ev.get("dDurationMs") or 2000
        ev_end = (t0_ms + dur_ms) / 1000.0
        cur_words: list[dict[str, Any]] = []
        for idx, seg in enumerate(segs):
            raw = _strip_non_speech(TAG_RE.sub("", html.unescape(seg.get("utf8", "")).replace("\n", " ")))
            if not raw:
                continue
            off_ms = seg.get("tOffsetMs") or 0
            ws = (t0_ms + off_ms) / 1000.0
            tokens = raw.split()
            if not tokens:
                continue
            next_off = None
            for nxt in segs[idx + 1:]:
                if nxt.get("tOffsetMs") is not None:
                    next_off = (t0_ms + nxt["tOffsetMs"]) / 1000.0
                    break
            we = min(ev_end, next_off) if next_off else ev_end
            we = max(we, ws + 0.12 * len(tokens))
            step = (we - ws) / len(tokens)
            for ti, tok in enumerate(tokens):
                cur_words.append({"w": tok, "s": round(ws + ti * step, 3), "e": round(ws + (ti + 1) * step, 3)})
        words.extend(cur_words)

    cleaned: list[dict[str, Any]] = []
    for w in words:
        if cleaned and w["w"] == cleaned[-1]["w"] and abs(w["s"] - cleaned[-1]["s"]) < 0.25:
            continue
        if cleaned and w["s"] < cleaned[-1]["s"]:
            w["s"] = cleaned[-1]["e"]
            w["e"] = max(w["e"], round(w["s"] + 0.08, 3))
        cleaned.append(w)
    return cleaned


def _to_seconds(h: Optional[str], m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def _parse_vtt_or_srt(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    words: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        m = VTT_TIME_RE.search(lines[i])
        if not m:
            i += 1
            continue
        t0 = _to_seconds(m.group(1), m.group(2), m.group(3), m.group(4))
        t1 = _to_seconds(m.group(5), m.group(6), m.group(7), m.group(8))
        i += 1
        cue_lines: list[str] = []
        while i < len(lines) and lines[i].strip():
            cue_lines.append(lines[i].strip())
            i += 1
        text = _strip_non_speech(TAG_RE.sub("", html.unescape(" ".join(cue_lines))))
        tokens = text.split()
        if not tokens or t1 <= t0:
            continue
        if words and len(tokens) >= 2:
            prev_tail = " ".join(x["w"] for x in words[-len(tokens):])
            if prev_tail == " ".join(tokens):
                continue
        step = (t1 - t0) / len(tokens)
        for ti, tok in enumerate(tokens):
            words.append({"w": tok, "s": round(t0 + ti * step, 3), "e": round(t0 + (ti + 1) * step, 3)})
    return words


def _lang_matches(code: str, target: str) -> bool:
    c = code.lower()
    t = target.lower()
    base = t.split("-")[0]
    return c == t or c == base or c.startswith(f"{t}-") or c.startswith(f"{base}-")


def _pick_sub_lang(meta: dict[str, Any], requested_lang: str) -> list[str]:
    """Return ordered subtitle language codes matching the requested or spoken language (never arbitrary English)."""
    manual = list(meta.get("available_subtitles") or [])
    auto = list(meta.get("available_auto_captions") or [])

    def find_in(pool: list[str], target: str) -> list[str]:
        t = target.lower()
        base = t.split("-")[0]
        # Prefer exact match or -orig (original audio ASR track) before regional/translated variants
        exact = [k for k in pool if k.lower() in (t, base, f"{t}-orig", f"{base}-orig")]
        prefix = [k for k in pool if _lang_matches(k, target) and k not in exact]
        # Put -orig first if present
        exact.sort(key=lambda k: (0 if k.lower().endswith("-orig") else 1, k))
        return exact + prefix

    if requested_lang not in ("", "auto", None):
        hits = find_in(manual, requested_lang) + [k for k in find_in(auto, requested_lang) if k not in manual]
        return list(dict.fromkeys(hits))[:2]

    orig = (meta.get("language") or "").strip()
    if orig:
        hits = find_in(manual, orig) + [k for k in find_in(auto, orig) if k not in manual]
        if hits:
            return list(dict.fromkeys(hits))[:2]

    # If video language metadata is missing, check for a unique *-orig ASR track or unique manual sub
    orig_tracks = [k for k in auto if k.lower().endswith("-orig")]
    if len(orig_tracks) == 1:
        base = orig_tracks[0][:-5]
        return [orig_tracks[0]] + ([base] if base in auto or base in manual else [])
    if len(manual) == 1:
        return [manual[0]]

    return []


def extract_source_transcript(
    job_dir: Path,
    media_path: Path,
    meta: dict[str, Any],
    is_url: bool,
    lang: str = "auto",
) -> Optional[tuple[list[dict[str, Any]], str, str]]:
    sub_dir = job_dir / "subs"
    sub_dir.mkdir(exist_ok=True)
    for old in sub_dir.glob("sub.*"):
        old.unlink()

    if is_url and meta.get("url"):
        langs = _pick_sub_lang(meta, lang)
        manual_set = set(meta.get("available_subtitles") or [])
        for cand_lang in langs:
            for old in sub_dir.glob("sub.*"):
                old.unlink()
            use_manual = cand_lang in manual_set
            cmd = YT_CMD + [
                "--skip-download",
                "--write-subs" if use_manual else "--write-auto-subs",
                "--sub-langs", cand_lang,
                "--sub-format", "json3/vtt/srt/best",
                "-o", str(sub_dir / "sub.%(ext)s"),
                "--", meta["url"],
            ]
            _run(cmd)
            sub_files = sorted(
                sub_dir.glob("sub.*"),
                key=lambda p: (0 if p.suffix == ".json3" else 1 if p.suffix == ".vtt" else 2),
            )
            for sf in sub_files:
                words = _parse_json3(sf) if sf.suffix == ".json3" else _parse_vtt_or_srt(sf)
                if len(words) >= 5:
                    parts = sf.name.split(".")
                    raw_lang = parts[1] if len(parts) >= 3 else cand_lang
                    detected_lang = raw_lang[:-5] if raw_lang.lower().endswith("-orig") else raw_lang
                    source_kind = "source_subtitles" if use_manual else "source_auto_captions"
                    return words, detected_lang, source_kind

    sub_streams = meta.get("subtitle_streams") or []
    if sub_streams:
        chosen = sub_streams[0]
        target = lang if lang not in ("", "auto", None) else (meta.get("language") or "")
        if target:
            for s in sub_streams:
                if _lang_matches(s.get("lang", ""), target):
                    chosen = s
                    break
        srt_path = sub_dir / "embedded.srt"
        r = _run(["ffmpeg", "-v", "error", "-y", "-i", str(media_path), "-map", f"0:{chosen['index']}", str(srt_path)])
        if r.returncode == 0 and srt_path.exists():
            words = _parse_vtt_or_srt(srt_path)
            if len(words) >= 5:
                return words, chosen.get("lang") or "und", "embedded_subtitles"

    return None


# ---------------------------------------------------------------------------
# Stage 1C: Transcribe With GPU Whisper
# ---------------------------------------------------------------------------
def _get_whisper_model(model_name: str, dev: str, ctype: str) -> tuple[Any, threading.Lock]:
    from faster_whisper import WhisperModel
    key = (model_name, dev, ctype)
    with _MODEL_CACHE_LOCK:
        entry = _MODEL_CACHE.get(key)
        if entry is None:
            m = WhisperModel(model_name, device=dev, compute_type=ctype)
            entry = (m, threading.Lock())
            _MODEL_CACHE[key] = entry
        return entry


def transcribe_whisper(
    media_path: Path,
    model_name: str = "small",
    lang: str = "auto",
    duration: float = 0.0,
    vad: bool = True,
    device: str = "auto",
    compute_type: str = "auto",
    progress_cb=None,
) -> tuple[list[dict[str, Any]], str, str, str]:
    cuda_info = _get_cuda_info()
    has_gpu = cuda_info["cuda_gpus"] > 0
    supported_cuda = set(cuda_info["supported_compute_types"])

    if device == "cuda" and not has_gpu:
        raise RuntimeError("GPU Whisper requested (device='cuda'), but no CUDA GPU was detected by CTranslate2.")

    attempts: list[tuple[str, str]] = []
    if device in ("auto", "cuda") and has_gpu:
        if compute_type != "auto":
            attempts.append(("cuda", compute_type))
        else:
            for ct in ("float16", "int8_float16", "float32"):
                if not supported_cuda or ct in supported_cuda:
                    attempts.append(("cuda", ct))
            if not attempts:
                attempts.append(("cuda", "float16"))
    if device in ("auto", "cpu"):
        cpu_ct = compute_type if (device == "cpu" and compute_type != "auto") else "int8"
        attempts.append(("cpu", cpu_ct))

    lang_arg = None if lang in (None, "", "auto") else lang
    last_err: Optional[Exception] = None

    for idx, (dev, ctype) in enumerate(attempts):
        try:
            if progress_cb:
                gpu_lbl = f" [{cuda_info['gpu_name']}]" if (dev == "cuda" and cuda_info["gpu_name"]) else ""
                progress_cb(25, f"Loading Whisper '{model_name}' on {dev}{gpu_lbl} ({ctype})...")
            m, m_lock = _get_whisper_model(model_name, dev, ctype)
            kwargs: dict[str, Any] = {"language": lang_arg, "word_timestamps": True}
            if vad:
                kwargs["vad_filter"] = True
                kwargs["vad_parameters"] = {"threshold": 0.25, "min_silence_duration_ms": 800}
            else:
                kwargs["vad_filter"] = False
                kwargs["no_speech_threshold"] = None

            with m_lock:
                segs, info = m.transcribe(str(media_path), **kwargs)
                words: list[dict[str, Any]] = []
                for s in segs:
                    if not _strip_non_speech(s.text):
                        if progress_cb and duration > 0:
                            pct = min(98, int(25 + 70 * (s.end / duration)))
                            progress_cb(pct, f"Whisper ({dev}/{ctype}): {_hms(s.end)} / {_hms(duration)}")
                        continue
                    for w in (s.words or []):
                        wt = NON_SPEECH_RE.sub("", w.word).strip()
                        if wt:
                            words.append({"w": wt, "s": round(w.start, 3), "e": round(w.end, 3)})
                    if progress_cb and duration > 0:
                        pct = min(98, int(25 + 70 * (s.end / duration)))
                        progress_cb(pct, f"Whisper ({dev}/{ctype}): {_hms(s.end)} / {_hms(duration)}")
            return words, info.language, dev, ctype
        except Exception as exc:
            last_err = exc
            if idx + 1 < len(attempts):
                nxt_dev, nxt_ct = attempts[idx + 1]
                if progress_cb:
                    progress_cb(25, f"{dev}/{ctype} failed ({type(exc).__name__}), trying {nxt_dev}/{nxt_ct}...")
                continue
    raise RuntimeError(f"Whisper transcription failed: {last_err}")


def build_sentences(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    i0 = 0
    for i, w in enumerate(words):
        if cur and (w["s"] - cur[-1]["e"] > 0.8 or END_RE.search(cur[-1]["w"]) or len(cur) >= 40):
            out.append({"s": cur[0]["s"], "e": cur[-1]["e"], "i0": i0, "i1": i, "text": " ".join(x["w"] for x in cur)})
            cur, i0 = [], i
        cur.append(w)
    if cur:
        out.append({"s": cur[0]["s"], "e": cur[-1]["e"], "i0": i0, "i1": len(words), "text": " ".join(x["w"] for x in cur)})
    return out


# ---------------------------------------------------------------------------
# Background Job Runners
# ---------------------------------------------------------------------------
def _youtube_ts_link(url: Optional[str], t_sec: float) -> Optional[str]:
    if not url or ("youtu" not in url):
        return None
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}t={max(0, int(t_sec))}s"


def _render_job_clips(
    job_id: str,
    only: Optional[set[int]] = None,
    overrides: Optional[dict[str, Any]] = None,
) -> None:
    try:
        job_dir, meta, tr_obj = _load_job_disk(job_id)
        plan_p = job_dir / "plan.json"
        if not plan_p.exists():
            raise RuntimeError("No plan.json found; run planning first.")
        plan_obj = json.loads(plan_p.read_text(encoding="utf-8"))
        ov = overrides or {}
        opts = {
            "aspect": ov.get("aspect") or plan_obj.get("aspect", "9:16"),
            "fit": ov.get("fit") or plan_obj.get("fit", "crop"),
            "focus": float(ov.get("focus") if ov.get("focus") is not None else plan_obj.get("focus", 0.5)),
            "hook": bool(ov.get("hook") if ov.get("hook") is not None else plan_obj.get("hook_on", False)),
            "words": int(ov.get("words") or plan_obj.get("words", 3)),
            "font_size": ov.get("font_size") if ov.get("font_size") is not None else plan_obj.get("font_size"),
            "subtitle_script": ov.get("subtitle_script") or plan_obj.get("subtitle_script", "hinglish"),
            "quality": ov.get("quality", "high"),
            "render_device": ov.get("render_device", "auto"),
            "censor": bool(ov.get("censor", True)),
            "bgcolor": ov.get("bgcolor", "0x101820"),
            "out": str(job_dir / "out"),
        }
        clips = [c for c in (plan_obj.get("clips") or []) if not only or int(c["n"]) in only]
        if not clips:
            raise RuntimeError("No matching clips to render.")

        existing_map: dict[int, dict[str, Any]] = {}
        cur_state = _get_job_state(job_id) or {}
        for rc in cur_state.get("rendered_clips") or []:
            existing_map[int(rc["n"])] = rc

        for i, c in enumerate(clips):
            pct = int(10 + 85 * (i / max(len(clips), 1)))
            _update_job(
                job_id,
                status="rendering",
                progress=pct,
                error=None,
                stage_detail=f"Rendering clip #{c['n']} ({i + 1}/{len(clips)}): {c.get('title', '')}",
            )
            mp4_path, sheet_path, encoder_used = render_clip(meta, tr_obj, plan_obj, c, opts)
            mp4_name = Path(mp4_path).name
            sheet_name = Path(sheet_path).name
            existing_map[int(c["n"])] = {
                "n": int(c["n"]),
                "title": c.get("title", f"Clip {c['n']}"),
                "hook": c.get("hook", ""),
                "style": c.get("style") or plan_obj.get("style"),
                "encoder": encoder_used,
                "start": c["start"],
                "end": c["end"],
                "dur": round(float(c["end"]) - float(c["start"]), 1),
                "timestamp_range": f"{_hms(c['start'])}-{_hms(c['end'])}",
                "youtube_link": _youtube_ts_link(meta.get("url"), float(c["start"])),
                "caption": c.get("caption", ""),
                "hashtags": c.get("hashtags") or [],
                "file_url": f"/jobs/{job_id}/files/{mp4_name}",
                "sheet_url": f"/jobs/{job_id}/files/{sheet_name}",
                "file_path": mp4_path,
                "size_mb": round(Path(mp4_path).stat().st_size / 1e6, 2),
            }

        rendered_list = [existing_map[k] for k in sorted(existing_map)]
        _update_job(
            job_id,
            status="done",
            progress=100,
            error=None,
            stage_detail=f"Rendered {len(rendered_list)} clip(s) with QA sheets.",
            rendered_clips=rendered_list,
        )
    except Exception as exc:
        _update_job(job_id, status="error", error=str(exc), stage_detail=f"Render failed: {exc}")


def _run_prepare_job(job_id: str, cfg: dict[str, Any]) -> None:
    """Stage 1 only: Download (or reuse cached source) and extract/transcribe transcript -> register in DB."""
    job_dir = WORK_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    source = cfg["source"]
    source_key = cfg.get("source_key") or normalize_source_key(source)

    try:
        _update_job(job_id, status="downloading", progress=5, error=None, stage_detail="Checking cache / downloading source...")
        media_path, meta, is_url, reused_dl = download_or_reuse_source(
            job_id,
            job_dir,
            source,
            source_key=source_key,
            height=int(cfg.get("height", 1080)),
            audio_only=bool(cfg.get("audio_only", False)),
            force_redownload=bool(cfg.get("force_redownload", False)),
        )
        (job_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        _update_job(
            job_id,
            meta=meta,
            title=meta.get("title"),
            progress=20,
            stage_detail=("Reused cached source (no re-download)." if reused_dl else "Source downloaded & probed."),
        )

        # Reuse transcript.json if it already exists in this job (e.g. retrying after an error) and not forcing
        tr_json_p = job_dir / "transcript.json"
        tr_txt_p = job_dir / "transcript.txt"
        force_tr = bool(cfg.get("force_retranscribe", False))
        if not force_tr and tr_json_p.exists() and tr_txt_p.exists():
            transcript_obj = json.loads(tr_json_p.read_text(encoding="utf-8"))
            transcript_txt = tr_txt_p.read_text(encoding="utf-8")
            _update_job(
                job_id,
                status="transcript_ready",
                progress=100,
                error=None,
                stage_detail="Reused existing transcript. Ready for clip settings.",
                transcript_source=transcript_obj.get("transcript_source"),
                lang=transcript_obj.get("lang"),
                device=transcript_obj.get("device"),
                compute_type=transcript_obj.get("compute_type"),
                word_count=transcript_obj.get("word_count", 0),
                sentence_count=transcript_obj.get("sentence_count", 0),
                sentences=transcript_obj.get("sents") or [],
                transcript_txt=transcript_txt,
            )
            return

        # Also check if a prior cached job already has a transcript we can reuse (unless force_whisper/retranscribe)
        if not force_tr and not cfg.get("force_whisper", False):
            cached = find_cached_job_by_source_key(source_key, exclude_job_id=job_id)
            if cached:
                c_tr_p = WORK_ROOT / cached["job_id"] / "transcript.json"
                c_txt_p = WORK_ROOT / cached["job_id"] / "transcript.txt"
                if c_tr_p.exists() and c_txt_p.exists():
                    tr_obj = json.loads(c_tr_p.read_text(encoding="utf-8"))
                    tr_obj["source_meta"] = meta
                    tr_txt = c_txt_p.read_text(encoding="utf-8")
                    tr_json_p.write_text(json.dumps(tr_obj, indent=1, ensure_ascii=False), encoding="utf-8")
                    tr_txt_p.write_text(tr_txt, encoding="utf-8")
                    _update_job(
                        job_id,
                        status="transcript_ready",
                        progress=100,
                        error=None,
                        stage_detail=f"Reused cached source & transcript from {cached['job_id']}. Ready for clip settings.",
                        transcript_source=tr_obj.get("transcript_source"),
                        lang=tr_obj.get("lang"),
                        device=tr_obj.get("device"),
                        compute_type=tr_obj.get("compute_type"),
                        word_count=tr_obj.get("word_count", 0),
                        sentence_count=tr_obj.get("sentence_count", 0),
                        sentences=tr_obj.get("sents") or [],
                        transcript_txt=tr_txt,
                    )
                    return

        extracted = None
        if cfg.get("prefer_source_transcript", True) and not cfg.get("force_whisper", False):
            _update_job(job_id, status="extracting_transcript", progress=25, stage_detail="Checking source for existing transcript/captions...")
            extracted = extract_source_transcript(job_dir, media_path, meta, is_url=is_url, lang=cfg.get("lang", "auto"))

        if extracted is not None:
            words, detected_lang, transcript_source = extracted
            device_used = None
            compute_used = None
        else:
            _update_job(
                job_id,
                status="transcribing_whisper",
                progress=25,
                stage_detail=f"Transcribing with Whisper ({cfg.get('model', 'small')}, device={cfg.get('device', 'auto')})...",
            )
            words, detected_lang, device_used, compute_used = transcribe_whisper(
                media_path,
                model_name=cfg.get("model", "small"),
                lang=cfg.get("lang", "auto"),
                duration=meta.get("duration") or 0.0,
                vad=bool(cfg.get("vad", True)),
                device=cfg.get("device", "auto"),
                compute_type=cfg.get("compute_type", "auto"),
                progress_cb=lambda pct, msg: _update_job(job_id, progress=pct, stage_detail=msg),
            )
            transcript_source = f"whisper_{cfg.get('model', 'small')}_{device_used}"

        sents = build_sentences(words)
        txt_lines = [f"[{_hms(s['s'])}] {s['text']}" for s in sents]
        transcript_txt = "\n".join(txt_lines) + ("\n" if txt_lines else "")

        transcript_obj = {
            "source_meta": meta,
            "transcript_source": transcript_source,
            "lang": detected_lang,
            "device": device_used,
            "compute_type": compute_used,
            "word_count": len(words),
            "sentence_count": len(sents),
            "words": words,
            "sents": sents,
        }
        tr_json_p.write_text(json.dumps(transcript_obj, indent=1, ensure_ascii=False), encoding="utf-8")
        tr_txt_p.write_text(transcript_txt, encoding="utf-8")

        _update_job(
            job_id,
            status="transcript_ready",
            progress=100,
            error=None,
            stage_detail="Source registered & transcript ready. Configure clip settings below.",
            transcript_source=transcript_source,
            lang=detected_lang,
            device=device_used,
            compute_type=compute_used,
            word_count=len(words),
            sentence_count=len(sents),
            sentences=sents,
            transcript_txt=transcript_txt,
        )
    except Exception as exc:
        _update_job(job_id, status="error", error=str(exc), stage_detail=f"Failed: {exc}")


# ---------------------------------------------------------------------------
# FastAPI App & Routes
# ---------------------------------------------------------------------------
app = FastAPI(title="Simple Clipper — Full Pipeline Server", version="0.3.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, Any]:
    cuda_info = _get_cuda_info()
    try:
        import faster_whisper
        fw = True
    except Exception:
        fw = False
    yt_ver = _run(YT_CMD + ["--version"]).stdout.strip() or None
    return {
        "ok": True,
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "ffprobe": bool(shutil.which("ffprobe")),
        "yt_dlp": yt_ver,
        "faster_whisper": fw,
        "whisper_gpu_ready": fw and cuda_info["cuda_gpus"] > 0,
        "nvenc_ready": has_nvenc(),
        **cuda_info,
        "gemini_env_configured": bool(os.environ.get("GEMINI_API_KEY")),
        "work_dir": str(WORK_ROOT),
    }


@app.get("/llm/status")
def llm_status(ollama_host: Optional[str] = None) -> dict[str, Any]:
    return {
        "ollama": detect_ollama(ollama_host),
        "gemini": {
            "env_configured": bool(os.environ.get("GEMINI_API_KEY")),
            "suggested_models": SUGGESTED_GEMINI_MODELS,
        },
        "styles": {k: v["desc"] for k, v in STYLES.items()},
    }


@app.post("/llm/ollama/pull")
async def llm_ollama_pull(request: Request) -> dict[str, Any]:
    body = await request.json()
    model = (body.get("model") or "").strip()
    if not model:
        raise HTTPException(status_code=400, detail="Provide 'model' name to pull.")
    try:
        return pull_ollama_model(model, host=body.get("ollama_host"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to pull Ollama model '{model}': {exc}")


@app.get("/styles")
def get_styles() -> dict[str, str]:
    return {k: v["desc"] for k, v in STYLES.items()}


@app.get("/jobs")
def list_all_jobs() -> list[dict[str, Any]]:
    return db_list_jobs(limit=100)


@app.post("/jobs")
async def create_job(
    request: Request,
    source: Optional[str] = Form(None),
    lang: str = Form("auto"),
    model: str = Form("small"),
    prefer_source_transcript: bool = Form(True),
    force_whisper: bool = Form(False),
    force_redownload: bool = Form(False),
    vad: bool = Form(True),
    device: str = Form("auto"),
    compute_type: str = Form("auto"),
    height: int = Form(1080),
    audio_only: bool = Form(False),
    file: Optional[UploadFile] = File(None),
) -> dict[str, Any]:
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        cfg = dict(await request.json())
    else:
        cfg = {
            "source": source,
            "lang": lang,
            "model": model,
            "prefer_source_transcript": prefer_source_transcript,
            "force_whisper": force_whisper,
            "force_redownload": force_redownload,
            "vad": vad,
            "device": device,
            "compute_type": compute_type,
            "height": height,
            "audio_only": audio_only,
        }

    if cfg.get("device", "auto") not in ("auto", "cuda", "cpu"):
        raise HTTPException(status_code=400, detail="device must be 'auto', 'cuda', or 'cpu'.")

    job_id = uuid.uuid4().hex[:12]
    job_dir = WORK_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    if file is not None and file.filename:
        safe_name = Path(file.filename).name
        dest = job_dir / f"upload_{safe_name}"
        with dest.open("wb") as out_f:
            shutil.copyfileobj(file.file, out_f)
        cfg["source"] = str(dest)

    src_val = (cfg.get("source") or "").strip()
    if not src_val:
        raise HTTPException(status_code=400, detail="Provide 'source' (URL or local file path) or upload a 'file'.")
    cfg["source"] = src_val
    source_key = normalize_source_key(src_val)
    cfg["source_key"] = source_key

    now = time.time()
    job_record = {
        "job_id": job_id,
        "source": src_val,
        "source_key": source_key,
        "title": Path(src_val).stem if Path(src_val).exists() else src_val,
        "status": "queued",
        "progress": 0,
        "stage_detail": "Queued",
        "error": None,
        "config": cfg,
        "created_at": now,
        "updated_at": now,
    }
    with JOBS_LOCK:
        JOBS[job_id] = dict(job_record)
    upsert_job(job_record)

    EXECUTOR.submit(_run_prepare_job, job_id, cfg)
    return {"job_id": job_id, "status": "queued", "source_key": source_key}


@app.post("/jobs/{job_id}/retry")
async def retry_job(job_id: str, request: Request) -> dict[str, Any]:
    """Retry a failed job reusing any downloaded source / transcript already saved on disk."""
    job = _get_job_state(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    body = await request.json() if (await request.body()) else {}
    cfg = dict(job.get("config") or {"source": job["source"]})
    cfg.update({k: v for k, v in body.items() if v is not None})
    cfg["force_redownload"] = bool(body.get("force_redownload", False))
    cfg["force_retranscribe"] = bool(body.get("force_retranscribe", False))
    _update_job(job_id, status="queued", progress=0, error=None, config=cfg, stage_detail="Retrying (reusing saved source/transcript)...")
    EXECUTOR.submit(_run_prepare_job, job_id, cfg)
    return {"job_id": job_id, "status": "queued"}


@app.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    job = _get_job_state(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.delete("/jobs/{job_id}")
def remove_job(job_id: str, delete_source: bool = True, purge_all: bool = False) -> dict[str, Any]:
    """Delete a job from DB/memory and optionally remove its downloaded source files."""
    job = _get_job_state(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if purge_all and job.get("source_key"):
        targets = find_jobs_by_source_key(job["source_key"])
    else:
        targets = [job]

    deleted_ids: list[str] = []
    for target in targets:
        tid = target["job_id"]
        tdir = (WORK_ROOT / tid).resolve()
        db_delete_job(tid)
        with JOBS_LOCK:
            JOBS.pop(tid, None)
        deleted_ids.append(tid)

        if not tdir.exists() or WORK_ROOT not in tdir.parents:
            continue

        if delete_source:
            # Preserve media if another remaining job directly references a file inside tdir
            if not purge_all and target.get("source_key"):
                others = [o for o in find_jobs_by_source_key(target["source_key"]) if o["job_id"] != tid]
                for o in others:
                    of = (o.get("meta") or {}).get("file")
                    if of and Path(of).exists() and tdir in Path(of).resolve().parents:
                        odir = WORK_ROOT / o["job_id"]
                        odir.mkdir(parents=True, exist_ok=True)
                        dest = odir / Path(of).name
                        if not dest.exists():
                            shutil.move(of, dest)
                        o["meta"]["file"] = str(dest.resolve())
                        (odir / "meta.json").write_text(json.dumps(o["meta"], indent=2, ensure_ascii=False), encoding="utf-8")
                        upsert_job(o)
                        with JOBS_LOCK:
                            if o["job_id"] in JOBS:
                                JOBS[o["job_id"]]["meta"] = o["meta"]
            shutil.rmtree(tdir, ignore_errors=True)
        else:
            # Keep downloaded source media & meta.json; remove derived outputs/plan
            for item_name in ("out", "plan.json", "transcript.json", "transcript.txt", "subs"):
                p = tdir / item_name
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                elif p.exists():
                    p.unlink()

    return {"deleted": deleted_ids, "delete_source": delete_source, "purge_all": purge_all}


@app.post("/jobs/{job_id}/plan")
async def run_job_plan(job_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    job_dir, _, tr_obj = _load_job_disk(job_id)
    plan_p = job_dir / "plan.json"
    existing_plan = json.loads(plan_p.read_text(encoding="utf-8")) if plan_p.exists() else {}
    append = bool(body.get("append", False))
    prev_clips = existing_plan.get("clips", []) if append else []
    exclude = [(float(c["start"]), float(c["end"])) for c in prev_clips]
    start_idx = (max(int(c["n"]) for c in prev_clips) + 1) if prev_clips else 1

    job = _get_job_state(job_id) or {}
    cfg = dict(job.get("config") or {})

    _update_job(job_id, status="planning", error=None, stage_detail=f"Planning clips with {body.get('llm_provider', 'ollama')}...")
    try:
        planned = plan_clips(
            tr_obj,
            provider=body.get("llm_provider") or cfg.get("llm_provider", "ollama"),
            llm_model=body.get("llm_model") or cfg.get("llm_model"),
            gemini_api_key=body.get("gemini_api_key"),
            ollama_host=body.get("ollama_host") or cfg.get("ollama_host"),
            n=int(body.get("n") or 10),
            min_dur=float(body.get("min_dur") or 25),
            max_dur=float(body.get("max_dur") or 60),
            style=body.get("style") or "auto",
            hook_on=bool(body.get("hook", False)),
            subtitle_script=body.get("subtitle_script") or "hinglish",
            exclude_ranges=exclude,
            start_index=start_idx,
        )
    except Exception as exc:
        _update_job(job_id, status="error", error=str(exc), stage_detail=f"Planning failed: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))

    merged_fix = {**(existing_plan.get("fix") or {}), **planned["fix"]}
    raw_fs = body.get("font_size") if "font_size" in body else existing_plan.get("font_size")
    font_size_val = int(raw_fs) if raw_fs not in (None, "", 0) else None
    plan_doc = {
        "aspect": body.get("aspect") or existing_plan.get("aspect") or "9:16",
        "style": body.get("style") or existing_plan.get("style") or "auto",
        "fit": body.get("fit") or existing_plan.get("fit") or "crop",
        "focus": float(body.get("focus") if "focus" in body else existing_plan.get("focus", 0.5)),
        "hook_on": bool(body.get("hook") if "hook" in body else existing_plan.get("hook_on", False)),
        "words": int(body.get("words") or existing_plan.get("words") or 3),
        "font_size": font_size_val,
        "subtitle_script": body.get("subtitle_script") or existing_plan.get("subtitle_script") or "hinglish",
        "provider": planned["provider"],
        "llm_model": planned["llm_model"],
        "fix": merged_fix,
        "clips": prev_clips + planned["clips"],
    }
    plan_p.write_text(json.dumps(plan_doc, indent=2, ensure_ascii=False), encoding="utf-8")

    auto_render = not bool(body.get("review", True))
    _update_job(job_id, plan=plan_doc, status="awaiting_review", error=None, stage_detail="Clip plan ready.")
    if auto_render and plan_doc["clips"]:
        _update_job(job_id, status="rendering", progress=10, stage_detail="Auto-rendering planned clips...")
        EXECUTOR.submit(_render_job_clips, job_id, None, {"quality": body.get("quality", "high")})
    return plan_doc


@app.put("/jobs/{job_id}/plan")
async def save_job_plan(job_id: str, request: Request) -> dict[str, Any]:
    plan_doc = await request.json()
    job_dir = WORK_ROOT / job_id
    if not job_dir.exists():
        raise HTTPException(status_code=404, detail="Job not found")
    for c in plan_doc.get("clips") or []:
        c["dur"] = round(float(c["end"]) - float(c["start"]), 1)
    (job_dir / "plan.json").write_text(json.dumps(plan_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    _update_job(job_id, plan=plan_doc, stage_detail="Plan saved.")
    return plan_doc


@app.post("/jobs/{job_id}/render")
async def trigger_render(job_id: str, request: Request) -> dict[str, Any]:
    body = await request.json() if (await request.body()) else {}
    only_raw = body.get("only")
    only = {int(x) for x in only_raw} if isinstance(only_raw, list) and only_raw else None
    _update_job(job_id, status="rendering", progress=10, error=None, stage_detail="Queued for rendering...")
    EXECUTOR.submit(_render_job_clips, job_id, only, body)
    return {"job_id": job_id, "status": "rendering"}


def _remove_clip_files(rc: dict[str, Any], out_dir: Path) -> None:
    """Delete rendered MP4 and contact sheet files for a clip entry if they exist."""
    fp = rc.get("file_path")
    candidates: list[Path] = []
    if fp:
        p = Path(fp)
        candidates.append(p)
        candidates.append(Path(str(p) + ".sheet.jpg"))
    for key in ("file_url", "sheet_url"):
        url = rc.get(key) or ""
        if "/files/" in url:
            candidates.append(out_dir / url.split("/files/", 1)[1])
    for cand in candidates:
        try:
            resolved = cand.resolve()
            if out_dir.resolve() in resolved.parents and resolved.exists():
                resolved.unlink()
        except Exception:
            pass


@app.delete("/jobs/{job_id}/clips")
def delete_all_rendered_clips(job_id: str) -> dict[str, Any]:
    """Delete all previously generated/rendered clips for a job while keeping source, transcript, and plan."""
    st = _get_job_state(job_id)
    if not st:
        raise HTTPException(status_code=404, detail="Job not found")
    out_dir = WORK_ROOT / job_id / "out"
    old_clips = st.get("rendered_clips") or []
    for rc in old_clips:
        _remove_clip_files(rc, out_dir)
    next_status = "planned" if st.get("plan") else "ready"
    if st.get("status") in {"done", "error"}:
        _update_job(
            job_id,
            status=next_status,
            rendered_clips=[],
            stage_detail=f"Removed {len(old_clips)} rendered clip(s).",
        )
    else:
        _update_job(
            job_id,
            rendered_clips=[],
            stage_detail=f"Removed {len(old_clips)} rendered clip(s).",
        )
    return {"job_id": job_id, "deleted_count": len(old_clips), "rendered_clips": []}


@app.delete("/jobs/{job_id}/clips/{clip_n}")
def delete_rendered_clip(job_id: str, clip_n: int) -> dict[str, Any]:
    """Delete a single previously generated/rendered clip by clip number."""
    st = _get_job_state(job_id)
    if not st:
        raise HTTPException(status_code=404, detail="Job not found")
    out_dir = WORK_ROOT / job_id / "out"
    old_clips = st.get("rendered_clips") or []
    kept: list[dict[str, Any]] = []
    removed = 0
    for rc in old_clips:
        if int(rc.get("n", -1)) == clip_n:
            _remove_clip_files(rc, out_dir)
            removed += 1
        else:
            kept.append(rc)
    if removed == 0:
        raise HTTPException(status_code=404, detail=f"Rendered clip #{clip_n} not found")
    kwargs: dict[str, Any] = {
        "rendered_clips": kept,
        "stage_detail": f"Removed rendered clip #{clip_n}.",
    }
    if not kept and st.get("status") == "done":
        kwargs["status"] = "planned" if st.get("plan") else "ready"
    _update_job(job_id, **kwargs)
    return {"job_id": job_id, "deleted_clip": clip_n, "rendered_clips": kept}


@app.get("/jobs/{job_id}/files/{filename:path}")
def get_output_file(job_id: str, filename: str) -> FileResponse:
    out_dir = (WORK_ROOT / job_id / "out").resolve()
    target = (out_dir / filename).resolve()
    if out_dir not in target.parents or not target.exists():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(target)


@app.get("/jobs/{job_id}/transcript.txt", response_class=PlainTextResponse)
def get_transcript_txt(job_id: str) -> FileResponse:
    p = WORK_ROOT / job_id / "transcript.txt"
    if not p.exists():
        raise HTTPException(status_code=404, detail="transcript.txt not ready")
    return FileResponse(p, media_type="text/plain; charset=utf-8", filename=f"{job_id}_transcript.txt")


@app.get("/jobs/{job_id}/transcript.json")
def get_transcript_json(job_id: str) -> FileResponse:
    p = WORK_ROOT / job_id / "transcript.json"
    if not p.exists():
        raise HTTPException(status_code=404, detail="transcript.json not ready")
    return FileResponse(p, media_type="application/json", filename=f"{job_id}_transcript.json")


@app.get("/")
def index() -> dict[str, str]:
    return {
        "service": "Simple Clipper Python API",
        "version": "0.4.0",
        "docs": "/docs",
        "health": "/health",
    }


if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("server:app", host=host, port=port, reload=False)
