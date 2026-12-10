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
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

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
WORK_ROOT = Path(os.environ.get("CLIPPER_WORK_DIR", "./clipper_jobs")).resolve()
WORK_ROOT.mkdir(parents=True, exist_ok=True)
init_db(WORK_ROOT / "clipper.db")
mark_stale_jobs_interrupted()

YT_CMD = [sys.executable, "-m", "yt_dlp"]
END_RE = re.compile(r"[.?!।]$")
TAG_RE = re.compile(r"<[^>]+>")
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
            raw = html.unescape(seg.get("utf8", "")).replace("\n", " ").strip()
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
        text = TAG_RE.sub("", html.unescape(" ".join(cue_lines))).strip()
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


def _pick_sub_lang(meta: dict[str, Any], requested_lang: str) -> list[str]:
    avail = list(dict.fromkeys([
        *(meta.get("available_subtitles") or []),
        *(meta.get("available_auto_captions") or []),
    ]))
    if requested_lang not in ("", "auto", None):
        matches = [k for k in avail if k == requested_lang or k.startswith(f"{requested_lang}-")]
        if matches:
            return matches[:2]
    orig = meta.get("language")
    prefs = [p for p in (orig, "en", "hi") if p]
    picked: list[str] = []
    for p in prefs:
        for k in avail:
            if k == p or k.startswith(f"{p}-"):
                picked.append(k)
    return list(dict.fromkeys(picked))[:3] or ["en", "hi"]


def extract_source_transcript(
    job_dir: Path,
    media_path: Path,
    meta: dict[str, Any],
    is_url: bool,
    lang: str = "auto",
) -> Optional[tuple[list[dict[str, Any]], str, str]]:
    sub_dir = job_dir / "subs"
    sub_dir.mkdir(exist_ok=True)

    if is_url and meta.get("url"):
        langs = _pick_sub_lang(meta, lang)
        sub_lang_arg = ",".join(langs)
        manual = set(meta.get("available_subtitles") or [])
        has_manual = any(l in manual for l in langs)

        cmd = YT_CMD + [
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs", sub_lang_arg,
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
                detected_lang = parts[1] if len(parts) >= 3 else (lang if lang != "auto" else (meta.get("language") or "und"))
                source_kind = "source_subtitles" if has_manual else "source_auto_captions"
                return words, detected_lang, source_kind

    sub_streams = meta.get("subtitle_streams") or []
    if sub_streams:
        chosen = sub_streams[0]
        if lang not in ("", "auto", None):
            for s in sub_streams:
                if s.get("lang", "").startswith(lang):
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
                    for w in (s.words or []):
                        wt = w.word.strip()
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


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Simple Clipper — Pipeline Studio</title>
<style>
  :root { --bg:#0d1117; --side:#11161f; --card:#161b22; --border:#30363d; --text:#e6edf3; --muted:#8b949e; --accent:#2f81f7; --ok:#238636; --err:#f85149; }
  * { box-sizing:border-box; }
  body { margin:0; font-family: system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--text); display:flex; min-height:100vh; }
  aside { width:290px; flex-shrink:0; background:var(--side); border-right:1px solid var(--border); display:flex; flex-direction:column; max-height:100vh; position:sticky; top:0; }
  .side-head { padding:0.9rem; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; gap:0.5rem; }
  .side-list { overflow-y:auto; padding:0.5rem; flex:1; }
  .job-item { padding:0.65rem 0.75rem; border-radius:8px; border:1px solid transparent; cursor:pointer; margin-bottom:0.35rem; }
  .job-item:hover { background:#1c2330; }
  .job-item.active { background:#1c2536; border-color:var(--accent); }
  .job-title { font-size:0.86rem; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .job-sub { font-size:0.74rem; color:var(--muted); font-family: ui-monospace, monospace; display:flex; justify-content:space-between; align-items:center; margin-top:0.2rem; }
  .job-actions { display:flex; gap:0.35rem; margin-top:0.4rem; }
  .job-actions button { padding:0.18rem 0.45rem; font-size:0.7rem; font-weight:500; background:#21262d; border:1px solid var(--border); color:#c9d1d9; }
  .job-actions button.del-src { border-color:#6e2323; color:#ff938b; }
  .job-actions button:hover { border-color:var(--err); color:#ff7b72; }
  main { flex:1; padding:1.4rem 1.6rem 3rem; max-width:1050px; width:100%; margin:0 auto; }
  h1 { font-size:1.38rem; margin:0 0 0.2rem; }
  h2 { font-size:1.02rem; margin:0 0 0.75rem; color:#c9d1d9; }
  .muted { color:var(--muted); font-size:0.85rem; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:1.1rem; margin-bottom:1rem; }
  label { display:block; font-size:0.79rem; color:#9fb0c3; margin:0.5rem 0 0.2rem; }
  input, select, textarea { width:100%; padding:0.5rem 0.65rem; border-radius:6px; border:1px solid var(--border); background:#0d1117; color:var(--text); font-size:0.87rem; }
  textarea { font-family: ui-monospace, monospace; }
  .grid2 { display:grid; grid-template-columns:1fr 1fr; gap:0.75rem; }
  .grid3 { display:grid; grid-template-columns:repeat(3,1fr); gap:0.75rem; }
  .grid4 { display:grid; grid-template-columns:repeat(4,1fr); gap:0.75rem; }
  .checks { display:flex; flex-wrap:wrap; gap:1.1rem; margin-top:0.7rem; font-size:0.85rem; }
  .checks label { display:flex; align-items:center; gap:0.35rem; margin:0; color:var(--text); }
  .checks input { width:auto; }
  button { padding:0.52rem 0.95rem; background:var(--ok); color:#fff; border:none; border-radius:6px; font-weight:600; cursor:pointer; font-size:0.86rem; }
  button.sec { background:#21262d; border:1px solid var(--border); }
  button.blue { background:#1f6feb; }
  button.warn { background:#9e6a03; }
  button.danger { background:#b62324; padding:0.32rem 0.6rem; font-size:0.76rem; }
  button:disabled { opacity:0.5; cursor:wait; }
  .pill { display:inline-block; padding:0.15rem 0.5rem; border-radius:999px; font-size:0.74rem; background:#21262d; border:1px solid var(--border); }
  .pill.ok { border-color:#2ea043; color:#56d364; }
  .pill.warn { border-color:#d29922; color:#e3b341; }
  .pill.err { border-color:var(--err); color:#ff7b72; }
  .hintbox { background:#0d1117; border:1px dashed var(--border); border-radius:8px; padding:0.75rem; margin-top:0.65rem; font-size:0.82rem; }
  .errbox { background:#2a1215; border:1px solid var(--err); color:#ffb3ad; border-radius:8px; padding:0.75rem; margin-top:0.65rem; font-size:0.84rem; display:flex; justify-content:space-between; align-items:center; gap:0.75rem; }
  .progress-wrap { background:#0d1117; border-radius:6px; height:9px; overflow:hidden; margin:0.55rem 0; border:1px solid var(--border); }
  .progress-bar { background:var(--accent); height:100%; width:0%; transition:width 0.25s; }
  .clip-row { background:#0d1117; border:1px solid var(--border); border-radius:8px; padding:0.8rem; margin-bottom:0.7rem; }
  .out-card { display:grid; grid-template-columns:260px 1fr; gap:1rem; background:#0d1117; border:1px solid var(--border); border-radius:8px; padding:0.9rem; margin-bottom:0.9rem; }
  video { width:100%; border-radius:6px; background:#000; max-height:460px; }
  img.sheet { width:100%; border-radius:6px; border:1px solid var(--border); margin-top:0.45rem; }
  pre { background:#0d1117; border:1px solid var(--border); border-radius:6px; padding:0.75rem; white-space:pre-wrap; max-height:240px; overflow:auto; font-size:0.81rem; }
  a { color:#58a6ff; }
  @media (max-width:860px) { body { flex-direction:column; } aside { width:100%; max-height:240px; position:static; } .grid2,.grid3,.grid4,.out-card { grid-template-columns:1fr; } }
</style>
</head>
<body>
  <aside>
    <div class="side-head">
      <strong style="font-size:0.92rem">Sources &amp; Jobs</strong>
      <button type="button" class="blue" style="padding:0.35rem 0.65rem;font-size:0.78rem" onclick="newSourceView()">+ New Source</button>
    </div>
    <div class="side-list" id="sidebar_list">
      <div class="muted" style="padding:0.5rem">No jobs yet.</div>
    </div>
  </aside>

  <main>
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem;margin-bottom:1rem">
      <div>
        <h1>Simple Clipper — Pipeline Studio</h1>
        <div class="muted">Step 1: Download &amp; Transcribe (cached in DB) → Step 2: Clip Settings &amp; AI Planner → Step 3: Render &amp; QA</div>
      </div>
      <div>
        <span id="gpu_badge" class="pill">Checking GPU...</span>
        <span id="ollama_badge" class="pill">Checking Ollama...</span>
        <a href="/docs" target="_blank" class="pill">API /docs</a>
      </div>
    </div>

    <!-- STEP 1: SOURCE + TRANSCRIPT SETUP -->
    <div class="card" id="step1_card">
      <h2>Step 1 — Source Download &amp; Transcript Setup</h2>
      <form id="source_form">
        <div class="grid2">
          <div>
            <label>Video / Audio URL (YouTube, Twitch, Kick, podcast)</label>
            <input id="source" placeholder="https://youtu.be/..." />
          </div>
          <div>
            <label>Or Upload Local Video / Audio File</label>
            <input id="file" type="file" accept="video/*,audio/*" />
          </div>
        </div>

        <div class="grid4">
          <div><label>Spoken Language</label><input id="lang" value="auto" /></div>
          <div><label>Whisper Model</label>
            <select id="model"><option>tiny</option><option>base</option><option selected>small</option><option>medium</option><option>large-v3</option></select>
          </div>
          <div><label>Whisper Device</label>
            <select id="device"><option value="auto" selected>auto (GPU preferred)</option><option value="cuda">cuda (Force GPU)</option><option value="cpu">cpu</option></select>
          </div>
          <div><label>Max Video Height</label>
            <select id="height"><option>720</option><option selected>1080</option></select>
          </div>
        </div>

        <div class="checks">
          <label><input type="checkbox" id="prefer_source" checked /> Extract source captions first (if available)</label>
          <label><input type="checkbox" id="force_whisper" /> Force Whisper transcription</label>
          <label><input type="checkbox" id="audio_only" /> Audio only</label>
          <label><input type="checkbox" id="force_redownload" /> Force re-download (ignore cache)</label>
        </div>

        <div style="margin-top:0.85rem">
          <button id="start_btn" type="submit">Download &amp; Create Transcript</button>
        </div>
      </form>
    </div>

    <!-- SOURCE STATUS & TRANSCRIPT CARD -->
    <div class="card" id="status_card" style="display:none">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem">
        <h2 id="active_title" style="margin:0">Source Status</h2>
        <span id="active_job_pill" class="pill"></span>
      </div>
      <div id="stage_text" style="margin-top:0.5rem">Starting...</div>
      <div class="progress-wrap"><div class="progress-bar" id="pbar"></div></div>
      <div id="meta_summary" class="muted"></div>
      <div id="error_box" class="errbox" style="display:none">
        <span id="error_msg"></span>
        <button type="button" class="warn" onclick="retryJob()">Retry (Keep Downloaded Source)</button>
      </div>
      <details id="tr_details" style="margin-top:0.65rem;display:none">
        <summary style="cursor:pointer;color:#58a6ff">View Transcript &amp; Download Links</summary>
        <div id="tr_links" style="margin:0.4rem 0"></div>
        <pre id="tr_txt"></pre>
      </details>
    </div>

    <!-- STEP 2: CLIP SETTINGS & AI PLANNER (UNLOCKED AFTER STEP 1) -->
    <div class="card" id="step2_card" style="display:none">
      <h2>Step 2 — Clip Creation Settings &amp; AI Planner (MASTER_PROMPT)</h2>
      <div class="grid4">
        <div><label>Number of Clips</label><input id="n" type="number" min="1" max="30" value="10" /></div>
        <div><label>Aspect Ratio</label>
          <select id="aspect">
            <option value="9:16" selected>9:16 (Reel / Short / TikTok)</option>
            <option value="1:1">1:1 (Instagram Square)</option>
            <option value="4:5">4:5 (Instagram Portrait)</option>
          </select>
        </div>
        <div><label>Subtitle Typography</label>
          <select id="style">
            <option value="auto" selected>auto (match topic &amp; tone)</option>
            <option value="hype">hype</option><option value="comic">comic</option><option value="arcade">arcade</option>
            <option value="scifi">scifi</option><option value="horror">horror</option><option value="clean">clean</option>
            <option value="warm">warm</option><option value="business">business</option><option value="serious">serious</option><option value="tech">tech</option>
          </select>
        </div>
        <div><label>Clip Length (Min / Max sec)</label>
          <div style="display:flex;gap:0.4rem"><input id="min_dur" type="number" value="25" /><input id="max_dur" type="number" value="60" /></div>
        </div>
      </div>

      <div class="grid4">
        <div><label>Framing (Wide Video)</label>
          <select id="fit"><option value="crop" selected>crop (fill)</option><option value="blur">blur (whole frame)</option></select>
        </div>
        <div><label>Horizontal Focus</label>
          <select id="focus"><option value="0.3">left (0.3)</option><option value="0.5" selected>center (0.5)</option><option value="0.7">right (0.7)</option></select>
        </div>
        <div><label>Hook Title Card</label>
          <select id="hook"><option value="false" selected>No</option><option value="true">Yes</option></select>
        </div>
        <div><label>Words Per Subtitle Line</label>
          <select id="words"><option value="3" selected>3</option><option value="2">2</option></select>
        </div>
      </div>

      <div class="grid4">
        <div><label>Subtitle Script (Default: Hinglish)</label>
          <select id="subtitle_script">
            <option value="hinglish" selected>Hinglish (Romanized Hindi + English)</option>
            <option value="original">Original Spoken Script (Devanagari / En)</option>
          </select>
        </div>
        <div><label>Subtitle Font Size (px)</label>
          <input id="font_size" type="number" min="24" max="160" placeholder="Auto (style default)" />
        </div>
        <div><label>Review Plan Before Rendering?</label>
          <select id="review"><option value="true" selected>Yes (review &amp; edit before render)</option><option value="false">No (auto-render after AI plan)</option></select>
        </div>
        <div><label>Render Quality</label>
          <select id="quality"><option value="high" selected>high (CRF 18)</option><option value="fast">fast (CRF 21)</option></select>
        </div>
      </div>

      <div class="hintbox">
        <div class="grid3">
          <div>
            <label>AI Clip Planner Provider</label>
            <select id="llm_provider" onchange="toggleLlmProvider()">
              <option value="ollama" selected>Local AI (Ollama)</option>
              <option value="gemini">Google Gemini API</option>
              <option value="heuristic">Heuristic (No LLM)</option>
            </select>
          </div>
          <div id="ollama_col">
            <label>Ollama Model <a href="#" onclick="refreshLlm();return false;">(refresh)</a></label>
            <select id="ollama_model"></select>
          </div>
          <div id="ollama_host_col">
            <label>Ollama Host</label>
            <input id="ollama_host" value="http://127.0.0.1:11434" />
          </div>
          <div id="gemini_col" style="display:none">
            <label>Gemini Model (Free Tier)</label>
            <select id="gemini_model">
              <option value="gemini-4-hydrogen" selected>gemini-4-hydrogen (Free Tier)</option>
              <option value="gemini-3.8-flash">gemini-3.8-flash (Free Tier)</option>
              <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite (Free Tier)</option>
            </select>
          </div>
          <div id="gemini_key_col" style="display:none">
            <label>Gemini API Key <span id="gemini_env_hint" class="muted"></span></label>
            <input id="gemini_api_key" type="password" placeholder="AIza... (or set GEMINI_API_KEY)" />
          </div>
        </div>
        <div id="ollama_suggestions" class="muted" style="margin-top:0.55rem"></div>
      </div>

      <div style="margin-top:0.85rem;display:flex;gap:0.6rem">
        <button type="button" class="blue" id="plan_btn" onclick="runPlan(false)">Create Clip Plan</button>
      </div>
    </div>

    <!-- STEP 3: PLAN REVIEW -->
    <div class="card" id="plan_card" style="display:none">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem">
        <h2>Step 3 — Review &amp; Edit Clip Plan</h2>
        <div style="display:flex;gap:0.5rem;align-items:center;flex-wrap:wrap">
          <select id="plan_subtitle_script" style="width:auto" title="Subtitle script">
            <option value="hinglish" selected>Script: Hinglish</option>
            <option value="original">Script: Original</option>
          </select>
          <input id="plan_font_size" type="number" min="24" max="160" placeholder="Font px (auto)" style="width:130px" title="Subtitle font size in px (leave blank for style default)" />
          <select id="render_device" style="width:auto" title="Video encoder for rendering">
            <option value="auto" selected>Render: Auto (GPU NVENC if available)</option>
            <option value="gpu">Render: GPU (NVIDIA h264_nvenc)</option>
            <option value="cpu">Render: CPU (libx264)</option>
          </select>
          <button type="button" class="sec" onclick="runPlan(true)">+ Generate More Clips</button>
          <button type="button" class="blue" id="render_btn" onclick="approveAndRender()">Render Approved Clips</button>
        </div>
      </div>
      <div id="plan_meta" class="muted" style="margin-bottom:0.6rem"></div>
      <div id="clips_editor"></div>
      <label>Word Spelling Fixes JSON (<code>{"misheard": "corrected"}</code>)</label>
      <textarea id="fix_json" rows="3">{}</textarea>
    </div>

    <!-- STEP 4: RENDERED CLIPS & QA -->
    <div class="card" id="deliver_card" style="display:none">
      <h2>Step 4 — Rendered Clips &amp; QA Contact Sheets</h2>
      <div id="deliver_list"></div>
    </div>
  </main>

<script>
let CURRENT_JOB = null;
let CURRENT_PLAN = null;
let STYLES_LIST = [];
let POLL_TIMER = null;

async function initPage() {
  try {
    const h = await (await fetch('/health')).json();
    const gb = document.getElementById('gpu_badge');
    if (h.whisper_gpu_ready || h.nvenc_ready) {
      gb.className = 'pill ok';
      const parts = [];
      if (h.whisper_gpu_ready) parts.push('Whisper CUDA');
      if (h.nvenc_ready) parts.push('NVENC Render');
      gb.innerText = `GPU Ready: ${h.gpu_name || 'CUDA'} (${parts.join(' + ')})`;
    } else {
      gb.className = 'pill warn';
      gb.innerText = 'CPU Whisper (no CUDA GPU)';
    }
  } catch (e) {}
  await refreshLlm();
  await refreshSidebar();
}

async function refreshSidebar() {
  const jobs = await (await fetch('/jobs')).json();
  const list = document.getElementById('sidebar_list');
  if (!jobs.length) {
    list.innerHTML = '<div class="muted" style="padding:0.5rem">No jobs registered yet.</div>';
    return;
  }
  list.innerHTML = '';
  jobs.forEach(j => {
    const div = document.createElement('div');
    div.className = 'job-item' + (j.job_id === CURRENT_JOB ? ' active' : '');
    const stClass = j.status === 'error' ? 'err' : (j.status === 'done' || j.status === 'transcript_ready' ? 'ok' : 'warn');
    div.innerHTML = `
      <div class="job-title" title="${(j.title || j.source || '').replace(/"/g,'&quot;')}">${j.title || j.source || 'Untitled'}</div>
      <div class="job-sub">
        <span>${j.job_id}</span>
        <span class="pill ${stClass}">${j.status}</span>
      </div>
      <div class="job-actions">
        <button type="button" onclick="deleteJobItem(event, '${j.job_id}', false)" title="Delete job record (keep source cache if shared)">Del Job</button>
        <button type="button" class="del-src" onclick="deleteJobItem(event, '${j.job_id}', true)" title="Delete job and its downloaded source files">Del Job + Source</button>
      </div>
    `;
    div.onclick = () => selectJob(j.job_id);
    list.appendChild(div);
  });
}

async function deleteJobItem(ev, jobId, purgeSource) {
  ev.stopPropagation();
  const msg = purgeSource
    ? `Delete job ${jobId} AND all downloaded source files for this video?`
    : `Delete job ${jobId}?`;
  if (!confirm(msg)) return;
  const qs = purgeSource ? 'delete_source=true&purge_all=true' : 'delete_source=true&purge_all=false';
  const r = await fetch(`/jobs/${jobId}?${qs}`, { method: 'DELETE' });
  if (!r.ok) {
    alert('Failed to delete job');
    return;
  }
  const res = await r.json();
  if (CURRENT_JOB && (res.deleted || []).includes(CURRENT_JOB)) {
    newSourceView();
  } else {
    await refreshSidebar();
  }
}

function newSourceView() {
  if (POLL_TIMER) { clearTimeout(POLL_TIMER); POLL_TIMER = null; }
  CURRENT_JOB = null;
  CURRENT_PLAN = null;
  document.getElementById('step1_card').style.display = 'block';
  document.getElementById('status_card').style.display = 'none';
  document.getElementById('step2_card').style.display = 'none';
  document.getElementById('plan_card').style.display = 'none';
  document.getElementById('deliver_card').style.display = 'none';
  refreshSidebar();
}

async function selectJob(jobId) {
  if (POLL_TIMER) { clearTimeout(POLL_TIMER); POLL_TIMER = null; }
  CURRENT_JOB = jobId;
  CURRENT_PLAN = null;
  document.getElementById('status_card').style.display = 'block';
  document.getElementById('step2_card').style.display = 'none';
  document.getElementById('plan_card').style.display = 'none';
  document.getElementById('deliver_card').style.display = 'none';
  await refreshSidebar();
  await pollJob();
}

async function refreshLlm() {
  const host = document.getElementById('ollama_host').value.trim();
  const data = await (await fetch('/llm/status?ollama_host=' + encodeURIComponent(host))).json();
  STYLES_LIST = Object.keys(data.styles || {});
  const ol = data.ollama;
  const ob = document.getElementById('ollama_badge');
  const sel = document.getElementById('ollama_model');
  const sug = document.getElementById('ollama_suggestions');
  sel.innerHTML = '';

  if (ol.running && ol.models.length) {
    ob.className = 'pill ok';
    ob.innerText = `Ollama: ${ol.models.length} local model(s)`;
    ol.models.forEach(m => {
      const o = document.createElement('option');
      o.value = m; o.textContent = m;
      sel.appendChild(o);
    });
    sug.innerHTML = 'Installed local Ollama models loaded. Suggested alternatives: ' +
      ol.suggested_models.map(s => `<a href="#" onclick="pullOllama('${s.name}');return false;" title="${s.note}">${s.name}</a>`).join(', ');
  } else {
    ob.className = 'pill warn';
    ob.innerText = ol.running ? 'Ollama running (0 models pulled)' : 'Ollama not running';
    ol.suggested_models.forEach(s => {
      const o = document.createElement('option');
      o.value = s.name; o.textContent = `${s.name} (not pulled)`;
      sel.appendChild(o);
    });
    const pullBtns = ol.running
      ? ol.suggested_models.map(s => `<button type="button" class="sec" style="padding:0.2rem 0.5rem;font-size:0.76rem" onclick="pullOllama('${s.name}')">Pull ${s.name}</button>`).join(' ')
      : '';
    sug.innerHTML = `<b>Ollama setup suggestion:</b> Install &amp; pull a local model, or switch provider to <b>Google Gemini API</b>.<br>` +
      `Windows: <code>${ol.install_hints.windows}</code><br>` +
      `Linux/Kaggle: <code>${ol.install_hints.linux_kaggle}</code>` +
      (pullBtns ? `<div style="margin-top:0.4rem">Quick pull: ${pullBtns}</div>` : '');
  }
  document.getElementById('gemini_env_hint').innerText = data.gemini.env_configured ? '(server env key detected)' : '';
}

async function pullOllama(model) {
  document.getElementById('ollama_suggestions').innerText = `Pulling Ollama model '${model}'...`;
  const r = await fetch('/llm/ollama/pull', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ model, ollama_host: document.getElementById('ollama_host').value.trim() })
  });
  if (!r.ok) { alert((await r.json()).detail || 'Pull failed'); }
  await refreshLlm();
}

function toggleLlmProvider() {
  const p = document.getElementById('llm_provider').value;
  document.getElementById('ollama_col').style.display = p === 'ollama' ? 'block' : 'none';
  document.getElementById('ollama_host_col').style.display = p === 'ollama' ? 'block' : 'none';
  document.getElementById('ollama_suggestions').style.display = p === 'ollama' ? 'block' : 'none';
  document.getElementById('gemini_col').style.display = p === 'gemini' ? 'block' : 'none';
  document.getElementById('gemini_key_col').style.display = p === 'gemini' ? 'block' : 'none';
}

function getLlmSelection() {
  const provider = document.getElementById('llm_provider').value;
  return {
    llm_provider: provider,
    llm_model: provider === 'ollama' ? document.getElementById('ollama_model').value : document.getElementById('gemini_model').value,
    gemini_api_key: document.getElementById('gemini_api_key').value.trim() || null,
    ollama_host: document.getElementById('ollama_host').value.trim() || null,
  };
}

document.getElementById('source_form').onsubmit = async (e) => {
  e.preventDefault();
  const btn = document.getElementById('start_btn');
  btn.disabled = true;
  const fd = new FormData();
  const file = document.getElementById('file').files[0];
  if (file) fd.append('file', file);
  else fd.append('source', document.getElementById('source').value.trim());
  fd.append('lang', document.getElementById('lang').value.trim() || 'auto');
  fd.append('model', document.getElementById('model').value);
  fd.append('device', document.getElementById('device').value);
  fd.append('height', document.getElementById('height').value);
  fd.append('prefer_source_transcript', document.getElementById('prefer_source').checked);
  fd.append('force_whisper', document.getElementById('force_whisper').checked);
  fd.append('audio_only', document.getElementById('audio_only').checked);
  fd.append('force_redownload', document.getElementById('force_redownload').checked);

  const r = await fetch('/jobs', { method: 'POST', body: fd });
  const j = await r.json();
  if (!r.ok) { alert(j.detail || 'Failed to start job'); btn.disabled = false; return; }
  await selectJob(j.job_id);
};

async function retryJob() {
  if (!CURRENT_JOB) return;
  await fetch(`/jobs/${CURRENT_JOB}/retry`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      model: document.getElementById('model').value,
      device: document.getElementById('device').value,
      lang: document.getElementById('lang').value.trim() || 'auto',
      force_whisper: document.getElementById('force_whisper').checked,
    })
  });
  await pollJob();
}

async function pollJob() {
  if (!CURRENT_JOB) return;
  const d = await (await fetch('/jobs/' + CURRENT_JOB)).json();
  document.getElementById('active_title').innerText = d.title || (d.meta && d.meta.title) || d.source || 'Source';
  document.getElementById('active_job_pill').innerText = `job_id: ${d.job_id}`;
  document.getElementById('stage_text').innerText = `[${d.status}] ${d.progress || 0}% — ${d.stage_detail || ''}`;
  document.getElementById('pbar').style.width = (d.progress || 0) + '%';

  const errBox = document.getElementById('error_box');
  if (d.status === 'error') {
    errBox.style.display = 'flex';
    document.getElementById('error_msg').innerText = d.error || 'Unknown error';
  } else {
    errBox.style.display = 'none';
  }

  if (d.meta) {
    const dev = d.device ? ` (${d.device}/${d.compute_type || ''})` : '';
    const trInfo = d.transcript_source ? ` | Transcript: ${d.transcript_source}${dev}, lang=${d.lang}, ${d.word_count} words` : '';
    const reuse = d.meta.reused_from_job ? ` | Cached from ${d.meta.reused_from_job}` : '';
    document.getElementById('meta_summary').innerText =
      `${d.meta.width || 0}x${d.meta.height || 0}, ${Math.round(d.meta.duration || 0)}s${trInfo}${reuse}`;
  } else {
    document.getElementById('meta_summary').innerText = '';
  }

  const hasTranscript = Boolean(d.transcript_txt || d.word_count > 0);
  if (hasTranscript) {
    document.getElementById('tr_details').style.display = 'block';
    document.getElementById('tr_links').innerHTML =
      `<a href="/jobs/${CURRENT_JOB}/transcript.txt" target="_blank">Download transcript.txt</a> | ` +
      `<a href="/jobs/${CURRENT_JOB}/transcript.json" target="_blank">Download transcript.json</a>`;
    document.getElementById('tr_txt').innerText = d.transcript_txt || '';
    // Unlock Step 2 clip settings only after initial download & transcript are complete
    document.getElementById('step2_card').style.display = 'block';
  } else {
    document.getElementById('tr_details').style.display = 'none';
    document.getElementById('step2_card').style.display = 'none';
  }

  if (d.plan) {
    CURRENT_PLAN = d.plan;
    renderPlanEditor(d.plan);
  }
  if (d.rendered_clips && d.rendered_clips.length) {
    renderDelivered(d.rendered_clips);
  }

  await refreshSidebar();

  const active = ['queued', 'downloading', 'extracting_transcript', 'transcribing_whisper', 'planning', 'rendering'].includes(d.status);
  if (active) {
    POLL_TIMER = setTimeout(pollJob, 1500);
  } else {
    document.getElementById('start_btn').disabled = false;
    document.getElementById('plan_btn').disabled = false;
    document.getElementById('render_btn').disabled = false;
  }
}

async function runPlan(append) {
  if (!CURRENT_JOB) return;
  document.getElementById('plan_btn').disabled = true;
  const llm = getLlmSelection();
  const r = await fetch(`/jobs/${CURRENT_JOB}/plan`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      append,
      n: parseInt(document.getElementById('n').value),
      min_dur: parseFloat(document.getElementById('min_dur').value),
      max_dur: parseFloat(document.getElementById('max_dur').value),
      style: document.getElementById('style').value,
      aspect: document.getElementById('aspect').value,
      fit: document.getElementById('fit').value,
      focus: parseFloat(document.getElementById('focus').value),
      hook: document.getElementById('hook').value === 'true',
      words: parseInt(document.getElementById('words').value),
      font_size: document.getElementById('font_size').value ? parseInt(document.getElementById('font_size').value) : null,
      subtitle_script: document.getElementById('subtitle_script').value,
      review: document.getElementById('review').value === 'true',
      quality: document.getElementById('quality').value,
      ...llm,
    }),
  });
  const p = await r.json();
  document.getElementById('plan_btn').disabled = false;
  if (!r.ok) { alert(p.detail || 'Planning failed'); await pollJob(); return; }
  CURRENT_PLAN = p;
  renderPlanEditor(p);
  await pollJob();
}

function renderPlanEditor(plan) {
  document.getElementById('plan_card').style.display = 'block';
  document.getElementById('plan_subtitle_script').value = plan.subtitle_script || 'hinglish';
  document.getElementById('plan_font_size').value = plan.font_size || '';
  document.getElementById('plan_meta').innerText =
    `Planned by: ${plan.provider || ''} (${plan.llm_model || ''}) | Aspect: ${plan.aspect} | Fit: ${plan.fit} (focus=${plan.focus}) | Script: ${plan.subtitle_script || 'hinglish'}`;
  document.getElementById('fix_json').value = JSON.stringify(plan.fix || {}, null, 2);
  const box = document.getElementById('clips_editor');
  box.innerHTML = '';
  (plan.clips || []).forEach((c, idx) => {
    const styleOpts = STYLES_LIST.map(s => `<option value="${s}" ${c.style === s ? 'selected' : ''}>${s}</option>`).join('');
    const row = document.createElement('div');
    row.className = 'clip-row';
    row.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.4rem">
        <b>Clip #${c.n} (${(c.end - c.start).toFixed(1)}s)</b>
        <button type="button" class="danger" onclick="removeClip(${idx})">Remove</button>
      </div>
      <div class="grid4">
        <div><label>Start (sec)</label><input type="number" step="0.1" value="${c.start}" onchange="CURRENT_PLAN.clips[${idx}].start=parseFloat(this.value)" /></div>
        <div><label>End (sec)</label><input type="number" step="0.1" value="${c.end}" onchange="CURRENT_PLAN.clips[${idx}].end=parseFloat(this.value)" /></div>
        <div><label>Style</label><select onchange="CURRENT_PLAN.clips[${idx}].style=this.value">${styleOpts}</select></div>
        <div><label>Title</label><input value="${(c.title || '').replace(/"/g,'&quot;')}" onchange="CURRENT_PLAN.clips[${idx}].title=this.value" /></div>
      </div>
      <div class="grid2">
        <div><label>Hook Card (<= 12 words, no emoji)</label><input value="${(c.hook || '').replace(/"/g,'&quot;')}" onchange="CURRENT_PLAN.clips[${idx}].hook=this.value" /></div>
        <div><label>Caption</label><input value="${(c.caption || '').replace(/"/g,'&quot;')}" onchange="CURRENT_PLAN.clips[${idx}].caption=this.value" /></div>
      </div>
      <div class="muted" style="margin-top:0.45rem;font-size:0.8rem">${c.text || ''}</div>
    `;
    box.appendChild(row);
  });
}

function removeClip(idx) {
  CURRENT_PLAN.clips.splice(idx, 1);
  renderPlanEditor(CURRENT_PLAN);
}

async function savePlanEdits() {
  try {
    CURRENT_PLAN.fix = JSON.parse(document.getElementById('fix_json').value || '{}');
  } catch (e) {
    alert('Invalid JSON in Word Spelling Fixes');
    throw e;
  }
  CURRENT_PLAN.aspect = document.getElementById('aspect').value;
  CURRENT_PLAN.fit = document.getElementById('fit').value;
  CURRENT_PLAN.focus = parseFloat(document.getElementById('focus').value);
  CURRENT_PLAN.hook_on = document.getElementById('hook').value === 'true';
  CURRENT_PLAN.words = parseInt(document.getElementById('words').value);
  const pfs = document.getElementById('plan_font_size').value;
  CURRENT_PLAN.font_size = pfs ? parseInt(pfs) : null;
  CURRENT_PLAN.subtitle_script = document.getElementById('plan_subtitle_script').value;
  await fetch(`/jobs/${CURRENT_JOB}/plan`, {
    method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(CURRENT_PLAN),
  });
}

async function approveAndRender(onlyList = null) {
  if (!CURRENT_JOB || !CURRENT_PLAN) return;
  await savePlanEdits();
  document.getElementById('render_btn').disabled = true;
  await fetch(`/jobs/${CURRENT_JOB}/render`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      only: onlyList,
      quality: document.getElementById('quality').value,
      render_device: document.getElementById('render_device').value,
      font_size: document.getElementById('plan_font_size').value ? parseInt(document.getElementById('plan_font_size').value) : null,
      subtitle_script: document.getElementById('plan_subtitle_script').value,
      aspect: document.getElementById('aspect').value,
      fit: document.getElementById('fit').value,
      focus: parseFloat(document.getElementById('focus').value),
      hook: document.getElementById('hook').value === 'true',
      words: parseInt(document.getElementById('words').value),
    }),
  });
  pollJob();
}

function renderDelivered(list) {
  document.getElementById('deliver_card').style.display = 'block';
  const box = document.getElementById('deliver_list');
  box.innerHTML = '';
  list.forEach(item => {
    const el = document.createElement('div');
    el.className = 'out-card';
    const yt = item.youtube_link ? ` | <a href="${item.youtube_link}" target="_blank">YouTube @ ${item.timestamp_range}</a>` : ` | ${item.timestamp_range}`;
    el.innerHTML = `
      <div>
        <video controls src="${item.file_url}"></video>
        <div style="margin-top:0.45rem;display:flex;gap:0.5rem">
          <a href="${item.file_url}" download>Download MP4 (${item.size_mb} MB)</a>
          <button type="button" class="sec" style="padding:0.2rem 0.55rem;font-size:0.78rem" onclick="approveAndRender([${item.n}])">Re-render #${item.n}</button>
        </div>
      </div>
      <div>
        <div><b>#${item.n} — ${item.title}</b> <span class="pill">${item.style}</span> <span class="pill">${item.dur}s</span> <span class="pill">${item.encoder || ''}</span></div>
        <div class="muted" style="margin:0.35rem 0">Hook: ${item.hook || '-'}${yt}</div>
        <div style="margin:0.4rem 0">${item.caption || ''}</div>
        <div class="muted" style="margin-bottom:0.5rem">${(item.hashtags || []).join(' ')}</div>
        <div class="muted" style="font-size:0.78rem">QA Contact Sheet:</div>
        <img class="sheet" src="${item.sheet_url}?t=${Date.now()}" alt="QA contact sheet" />
      </div>
    `;
    box.appendChild(el);
  });
}

initPage();
</script>
</body>
</html>"""


if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("server:app", host=host, port=port, reload=False)
