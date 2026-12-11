#!/usr/bin/env python3
"""
AI Clip Planner for Simple Clipper (Ollama local models, Google Gemini API, or heuristic fallback).
Implements Phase 4 & Phase 7 rules from MASTER_PROMPT.md.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

EMOJI_RE = re.compile(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F\u200D]")
HOOK_RE = re.compile(
    r"\b(secret|truth|mistake|never|nobody|everyone|biggest|worst|best|crazy|insane|shocking|honestly|literally|changed my life|"
    r"here'?s (the|what)|the (thing|problem|reason) is|you (need|have) to|regret|afraid|scared|fired|million|billion|first time|why|"
    r"no way|oh my god|wtf|clutch|unbelievable|impossible)\b|\$\d+|\d+ ?%",
    re.I,
)
NUM_RE = re.compile(r"\b\d[\d,.]*\b")
ADS_RE = re.compile(r"\b(sponsor(ed)?|brought to you by|promo code|use code|discount|link in the (description|bio)|patreon)\b", re.I)
WEAKSTART_RE = re.compile(r"^(and|but|so|because|which|then|also|or|that|it|he|she|they)\b", re.I)

VALID_STYLES = ("hype", "comic", "arcade", "scifi", "horror", "clean", "warm", "business", "serious", "tech")

SUGGESTED_OLLAMA_MODELS = [
    {"name": "qwen2.5:7b", "note": "Strong multilingual (Hindi/English) & JSON structure (~4.7 GB)"},
    {"name": "llama3.1:8b", "note": "Great general & English reasoning (~4.9 GB)"},
    {"name": "gemma3:12b", "note": "High quality Hindi & storytelling (~8.1 GB)"},
    {"name": "qwen2.5:3b", "note": "Fast & lightweight for 4-6 GB VRAM (~1.9 GB)"},
]

SUGGESTED_GEMINI_MODELS = [
    {"name": "gemini-4-hydrogen", "note": "Free Tier — fast general-purpose & reasoning model (1M context)"},
    {"name": "gemini-3.8-flash", "note": "Free Tier — fast multimodal Flash model"},
    {"name": "gemini-3.5-flash-lite", "note": "Free Tier — lightweight Flash-Lite (successor to 2.5 Flash)"},
]


def detect_ollama(host: Optional[str] = None) -> dict[str, Any]:
    """Check if Ollama CLI/server is available and list installed local models."""
    base = (host or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    installed_cli = bool(shutil.which("ollama"))
    running = False
    models: list[str] = []
    err: Optional[str] = None
    try:
        parsed = urllib.parse.urlparse(base)
        if parsed.hostname and parsed.port:
            with socket.create_connection((parsed.hostname, parsed.port), timeout=0.35):
                pass
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = [m["name"] for m in (data.get("models") or []) if m.get("name")]
            running = True
    except Exception as exc:
        err = str(exc)

    return {
        "installed_cli": installed_cli,
        "running": running,
        "host": base,
        "models": models,
        "error": err if not running else None,
        "suggested_models": SUGGESTED_OLLAMA_MODELS,
        "install_hints": {
            "windows": "winget install Ollama.Ollama  &&  ollama pull qwen2.5:7b",
            "linux_kaggle": "curl -fsSL https://ollama.com/install.sh | sh && nohup ollama serve >/tmp/ollama.log 2>&1 & && ollama pull qwen2.5:7b",
        },
    }


def pull_ollama_model(model: str, host: Optional[str] = None) -> dict[str, Any]:
    """Trigger `POST /api/pull` on a running local Ollama instance."""
    base = (host or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    payload = json.dumps({"name": model, "stream": False}).encode("utf-8")
    req = urllib.request.Request(f"{base}/api/pull", data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=600) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _hms(t: float) -> str:
    sec = max(0, int(t))
    if sec >= 3600:
        return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60}:{sec % 60:02d}"


def _build_llm_prompt(
    sents: list[dict[str, Any]],
    meta: dict[str, Any],
    n: int,
    min_dur: float,
    max_dur: float,
    style: str,
    hook_on: bool,
    subtitle_script: str,
    exclude_ranges: list[tuple[float, float]],
) -> str:
    lines = [f"[{s['s']:.2f}-{s['e']:.2f}] {s['text']}" for s in sents]
    transcript_block = "\n".join(lines)
    # Keep prompt within reasonable context if transcript is very long
    if len(transcript_block) > 45000:
        transcript_block = transcript_block[:45000] + "\n...[truncated]"

    heat = meta.get("heat") or meta.get("heatmap") or []
    top_heat = sorted(heat, key=lambda x: x.get("value", 0), reverse=True)[:5]
    heat_note = (
        "Most-replayed YouTube segments: "
        + ", ".join(f"{h['start_time']:.1f}-{h['end_time']:.1f}s (score={h['value']:.2f})" for h in top_heat)
        if top_heat else "No heatmap data."
    )
    excl_note = (
        "Do NOT overlap these already-picked ranges: "
        + ", ".join(f"{a:.1f}-{b:.1f}s" for a, b in exclude_ranges)
        if exclude_ranges else "None."
    )
    style_rule = (
        "Choose the best style per clip from: hype, comic, arcade, scifi, horror, clean, warm, business, serious, tech. "
        "Rules: heavy/news/politics/true-crime/health/grief -> serious; business/finance/motivation -> business; "
        "tech/AI/science -> tech; comedy/casual -> warm; funny/memes -> comic; retro/pixel -> arcade; "
        "sci-fi/esports -> scifi; horror -> horror; high-energy gaming -> hype; otherwise -> clean. "
        "Never use hype/comic/arcade on a serious topic."
        if style == "auto"
        else f"Set every clip's style to '{style}'."
    )
    script_rule = (
        "Write title, hook, caption, and any 'fix' replacements in natural Hinglish (Romanized Hindi + English using Latin letters ONLY, no Devanagari script). For example, map misheard Devanagari English loanwords to English/Hinglish spellings in 'fix'."
        if subtitle_script == "hinglish"
        else "Keep title, hook, caption, and 'fix' in the video's spoken language/script."
    )

    return f"""You are an expert short-form video editor following the Simple Clipper pipeline.
Pick up to {n} standalone, high-retention clip(s) from the timestamped transcript below.

Video title: {meta.get('title', 'Unknown')}
Duration: {meta.get('duration', 0):.1f}s
{heat_note}
{excl_note}

Strict Requirements:
1. Each clip duration MUST be between {min_dur:.0f} and {max_dur:.0f} seconds (end - start).
2. Snap start and end to exact sentence boundaries from the transcript timestamps. Open on the strongest hook line and end right after the payoff.
3. Keep only moments that stand alone with a clear payoff (bold claim, story twist, emotional/funny beat, concrete insight). Drop sponsor reads, ads, housekeeping, small talk, slurs, or private info. Never flip the speaker's meaning or drop essential caveats.
4. Language / Script: {script_rule}
5. For each clip provide:
   - "start": float seconds
   - "end": float seconds
   - "title": short compelling title (4-8 words)
   - "hook": real quote from the clip or accurate question, 12 words or fewer, NO emoji (required even if hook_on={hook_on})
   - "style": {style_rule}
   - "caption": one engaging social caption line
   - "hashtags": list of 5 relevant hashtags (e.g. ["#Tag1", "#Tag2", ...])
6. Optionally output a "fix" object with at most 8 clearly misheard/loanword words INSIDE the selected clips (e.g. {{"misheard": "corrected"}}), or {{}}. Never repeat keys.

Return ONLY valid JSON matching this exact schema (put "clips" first):
{{
  "clips": [
    {{
      "start": 0.0,
      "end": 45.0,
      "title": "...",
      "hook": "...",
      "style": "clean",
      "caption": "...",
      "hashtags": ["#a", "#b", "#c", "#d", "#e"]
    }}
  ],
  "fix": {{"wrong_word": "right_word"}}
}}

Timestamped Transcript:
{transcript_block}
"""


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Recover if a small local model truncated inside trailing fields after emitting "clips": [...]
    m_clips = re.search(r'"clips"\s*:\s*\[', text)
    if m_clips:
        arr_start = text.index("[", m_clips.start())
        try:
            clips_arr, _ = json.JSONDecoder().raw_decode(text, arr_start)
            if isinstance(clips_arr, list) and clips_arr:
                return {"clips": clips_arr, "fix": {}}
        except json.JSONDecodeError:
            # Recover individual complete clip objects from a partially truncated clips array
            objs: list[dict[str, Any]] = []
            dec = json.JSONDecoder()
            pos = arr_start + 1
            while pos < len(text):
                while pos < len(text) and text[pos] in " \t\r\n,":
                    pos += 1
                if pos >= len(text) or text[pos] == "]":
                    break
                try:
                    obj, end_pos = dec.raw_decode(text, pos)
                    if isinstance(obj, dict) and "start" in obj and "end" in obj:
                        objs.append(obj)
                    pos = end_pos
                except json.JSONDecodeError:
                    break
            if objs:
                return {"clips": objs, "fix": {}}
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise ValueError("LLM did not return valid JSON.")
    return json.loads(m.group(0))


def _call_ollama(prompt: str, model: str, host: Optional[str] = None) -> dict[str, Any]:
    base = (host or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "http://" + base

    def post_chat(include_think: bool) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": "You output only valid JSON objects with no extra prose."},
                {"role": "user", "content": prompt},
            ],
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.2, "num_ctx": 16384, "num_predict": 4096},
        }
        if include_think:
            body["think"] = False
        req = urllib.request.Request(
            f"{base}/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=240) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    try:
        data = post_chat(include_think=True)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        if exc.code == 400 and "think" in err_body.lower():
            try:
                data = post_chat(include_think=False)
            except urllib.error.HTTPError as exc2:
                err_body2 = exc2.read().decode("utf-8", errors="replace")[:500]
                raise RuntimeError(f"Ollama HTTP {exc2.code} ({model}): {err_body2}")
        else:
            raise RuntimeError(f"Ollama HTTP {exc.code} ({model}): {err_body}")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach Ollama at {base}: {exc.reason}. Is Ollama running?")

    content = (data.get("message") or {}).get("content") or ""
    if not content.strip():
        raise RuntimeError(f"Ollama ({model}) returned an empty response.")
    return _extract_json(content)


def _call_gemini(prompt: str, model: str, api_key: Optional[str]) -> tuple[dict[str, Any], str]:
    key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("Gemini API key is required (enter it in the frontend or set GEMINI_API_KEY).")

    fallback_order = [model] + [m["name"] for m in SUGGESTED_GEMINI_MODELS if m["name"] != model]
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.25,
        },
    }).encode("utf-8")

    last_err = "Unknown Gemini error"
    for cand_model in fallback_order:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand_model}:generateContent?key={key}"
        for attempt, delay in enumerate((0.0, 2.0, 5.0)):
            if delay > 0:
                time.sleep(delay)
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                cands = data.get("candidates") or []
                parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                text = parts[0].get("text", "") if parts else ""
                if not text:
                    raise RuntimeError(f"Gemini ({cand_model}) returned an empty response.")
                return _extract_json(text), cand_model
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")[:400]
                last_err = f"Gemini API error ({exc.code} on {cand_model}): {err_body}"
                if exc.code in (429, 500, 503):
                    continue
                raise RuntimeError(last_err)
            except urllib.error.URLError as exc:
                last_err = f"Gemini network error ({cand_model}): {exc.reason}"
                continue
    raise RuntimeError(last_err)


def _heuristic_plan(
    sents: list[dict[str, Any]],
    meta: dict[str, Any],
    n: int,
    min_dur: float,
    max_dur: float,
    style: str,
    exclude_ranges: list[tuple[float, float]],
) -> dict[str, Any]:
    dur = float(meta.get("duration") or (sents[-1]["e"] if sents else 0))
    heat = meta.get("heat") or meta.get("heatmap") or []

    def overlap_excluded(a: float, b: float) -> bool:
        return any(max(a, x) < min(b, y) for x, y in exclude_ranges)

    cands: list[dict[str, Any]] = []
    for i, s0 in enumerate(sents):
        t0 = s0["s"]
        if t0 + min_dur > dur + 1:
            break
        parts: list[str] = []
        for j in range(i, len(sents)):
            parts.append(sents[j]["text"])
            t1 = sents[j]["e"]
            d = t1 - t0
            if d < min_dur:
                continue
            if d > max_dur and len(parts) > 1:
                break
            txt = " ".join(parts)
            if ADS_RE.search(txt):
                continue
            sc = len(HOOK_RE.findall(txt)) * 0.4 + len(NUM_RE.findall(txt)) * 0.2 + (0.2 if "?" in txt else 0.0)
            if WEAKSTART_RE.match(s0["text"]):
                sc -= 0.4
            if heat:
                hv = [h["value"] for h in heat if h["end_time"] > t0 and h["start_time"] < t1]
                if hv:
                    sc += max(hv) * 2.0
            cands.append({
                "start": round(t0, 2),
                "end": round(t1, 2),
                "score": round(sc, 2),
                "hook": " ".join(s0["text"].split()[:12]),
                "title": " ".join(s0["text"].split()[:6]),
                "style": "clean" if style == "auto" else style,
                "caption": s0["text"],
                "hashtags": ["#Shorts", "#Reels", "#Podcast", "#Clips", "#Highlights"],
            })

    cands.sort(key=lambda c: c["score"], reverse=True)
    picked: list[dict[str, Any]] = []
    for c in cands:
        if overlap_excluded(c["start"], c["end"]):
            continue
        if any(max(c["start"], p["start"]) < min(c["end"], p["end"]) for p in picked):
            continue
        picked.append(c)
        if len(picked) >= n:
            break
    return {"fix": {}, "clips": picked}


def plan_clips(
    transcript_obj: dict[str, Any],
    provider: str = "ollama",
    llm_model: Optional[str] = None,
    gemini_api_key: Optional[str] = None,
    ollama_host: Optional[str] = None,
    n: int = 5,
    min_dur: float = 25.0,
    max_dur: float = 60.0,
    style: str = "auto",
    hook_on: bool = False,
    subtitle_script: str = "hinglish",
    exclude_ranges: Optional[list[tuple[float, float]]] = None,
    start_index: int = 1,
) -> dict[str, Any]:
    """Generate clip plan using Ollama, Gemini, or heuristic fallback."""
    sents = transcript_obj.get("sents") or []
    words = transcript_obj.get("words") or []
    meta = transcript_obj.get("source_meta") or {}
    dur = float(meta.get("duration") or (words[-1]["e"] if words else 0) or 0)
    excl = exclude_ranges or []

    if provider == "heuristic":
        raw_plan = _heuristic_plan(sents, meta, n, min_dur, max_dur, style, excl)
        used_provider = "heuristic"
        used_model = "local_scoring"
    else:
        prompt = _build_llm_prompt(sents, meta, n, min_dur, max_dur, style, hook_on, subtitle_script, excl)
        if provider == "ollama":
            if llm_model:
                model_name = llm_model
            else:
                ol_info = detect_ollama(ollama_host)
                model_name = ol_info["models"][0] if ol_info["models"] else "qwen2.5:7b"
            raw_plan = _call_ollama(prompt, model_name, host=ollama_host)
            used_provider = "ollama"
            used_model = model_name
        elif provider == "gemini":
            model_name = llm_model or "gemini-4-hydrogen"
            raw_plan, used_model = _call_gemini(prompt, model_name, api_key=gemini_api_key)
            used_provider = "gemini"
        else:
            raise ValueError(f"Unknown planner provider: {provider}")

    fix = {str(k): str(v) for k, v in (raw_plan.get("fix") or {}).items() if str(k).strip() and str(v).strip()}
    clips_out: list[dict[str, Any]] = []
    idx = start_index
    for raw in raw_plan.get("clips") or []:
        t0 = max(0.0, float(raw.get("start", 0)))
        t1 = min(dur if dur > 0 else 1e9, float(raw.get("end", 0)))
        # Snap / expand along sentence boundaries if a smaller LLM undershot min_dur or overshot max_dur
        if sents and (t1 - t0) < min_dur:
            for s in sents:
                if s["e"] > t1 and (s["e"] - t0) <= max_dur:
                    t1 = float(s["e"])
                    if (t1 - t0) >= min_dur:
                        break
        if sents and (t1 - t0) > max_dur:
            for s in reversed(sents):
                if s["s"] >= t0 and (s["e"] - t0) <= max_dur:
                    t1 = float(s["e"])
                    break
        if t1 <= t0 + 5:
            continue
        if any(max(t0, a) < min(t1, b) for a, b in excl):
            continue
        clip_words = [w["w"] for w in words if t0 - 0.05 <= w["s"] < t1]
        text = " ".join(clip_words) if clip_words else str(raw.get("text") or "")
        chosen_style = raw.get("style") if style == "auto" else style
        if chosen_style not in VALID_STYLES:
            chosen_style = "clean"
        hook_txt = EMOJI_RE.sub("", str(raw.get("hook") or "")).strip()
        hook_txt = " ".join(hook_txt.split()[:12])
        tags = [str(t).strip() for t in (raw.get("hashtags") or []) if str(t).strip()][:5]
        clips_out.append({
            "n": idx,
            "start": round(t0, 2),
            "end": round(t1, 2),
            "dur": round(t1 - t0, 1),
            "title": str(raw.get("title") or f"Clip {idx}").strip(),
            "hook": hook_txt,
            "style": chosen_style,
            "caption": str(raw.get("caption") or "").strip(),
            "hashtags": tags,
            "reason": str(raw.get("reason") or "").strip(),
            "text": text,
        })
        idx += 1
        if len(clips_out) >= n:
            break

    return {
        "provider": used_provider,
        "llm_model": used_model,
        "fix": fix,
        "clips": clips_out,
    }
