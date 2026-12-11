#!/usr/bin/env python3
"""
FFmpeg + Pillow/libass renderer for Simple Clipper Server.
Supports 9:16 / 1:1 / 4:5, crop/blur framing with horizontal focus, 10 typography styles,
2-3 word spoken-highlighted subtitles, hook cards, loudness normalization, and QA contact sheets.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import unicodedata
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

HOME = Path(os.environ.get("CLIPPER_ASSETS_DIR", os.path.expanduser("~/.clipkit")))
W = 1080
ASPECTS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}
CAPY = {"9:16": 0.68, "1:1": 0.76, "4:5": 0.72}
END_RE = re.compile(r"[.?!।]$")
SWEAR_RE = re.compile(r"^(f+u+c+k|s+h+i+t|b+i+t+c+h|c+u+n+t|d+i+c+k|p+u+s+s+y|a+s+s+h+o+l+e|n+[i1]+g{2,})", re.I)
EMOJI_RE = re.compile(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F\u200D]")
NON_SPEECH_RE = re.compile(
    r"\[[^\]]*\]|\(\s*(?:background\s+)?(?:music|sangeet|संगीत|म्यूज़िक|म्यूजिक|गाना|ध्वनि|वाद्यसंगीत|applause|laughter|cheering|sigh|silence|noise|inaudible|तालियाँ|हँसी)[^)]*\)|[♪♫♬]+",
    re.I,
)
SOLO_PAREN_MUSIC_RE = re.compile(
    r"^\(\s*(?:background\s+)?(?:music|sangeet|संगीत|म्यूज़िक|म्यूजिक|गाना|ध्वनि|वाद्यसंगीत|applause|laughter|cheering|sigh|silence|noise|inaudible|तालियाँ|हँसी)",
    re.I,
)

FB = "https://raw.githubusercontent.com/google/fonts/main/"
FONTS = {
    "montserrat": "ofl/montserrat/Montserrat%5Bwght%5D.ttf",
    "bangers": "ofl/bangers/Bangers-Regular.ttf",
    "pressstart": "ofl/pressstart2p/PressStart2P-Regular.ttf",
    "orbitron": "ofl/orbitron/Orbitron%5Bwght%5D.ttf",
    "specialelite": "apache/specialelite/SpecialElite-Regular.ttf",
    "poppins": "ofl/poppins/Poppins-Bold.ttf",
    "nunito": "ofl/nunito/Nunito%5Bwght%5D.ttf",
    "playfair": "ofl/playfairdisplay/PlayfairDisplay%5Bwght%5D.ttf",
    "jetbrains": "ofl/jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf",
    "notodeva": "ofl/notosansdevanagari/NotoSansDevanagari%5Bwdth,wght%5D.ttf",
}


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


BASE = dict(
    font="montserrat", wt=900, size=86, up=True, gmax=3,
    fill=(255, 255, 255), act=_rgb("FFDE00"), stroke=9, sc=(0, 0, 0), scale=1.12,
    box=None, actbox=None, shadow=True, punct=False,
    hbg=(255, 255, 255, 255), hfg=(12, 12, 12), hsize=64, gap=0.45,
)
STYLES: dict[str, dict[str, Any]] = {
    "hype": dict(desc="loud, high-energy: gaming, rage, big wins, hype"),
    "comic": dict(desc="funny: fails, memes, trolling", font="bangers", wt=None, size=104, act=_rgb("FF3B7F"), stroke=8, scale=1.1, hsize=72, hbg=(255, 230, 0, 255)),
    "arcade": dict(desc="retro, pixel, indie, speedrun", font="pressstart", wt=None, size=50, act=_rgb("39FF14"), stroke=6, scale=1.1, hsize=36, hbg=(20, 20, 44, 255), hfg=_rgb("39FF14")),
    "scifi": dict(desc="sci-fi, space, cyber, esports", font="orbitron", wt=800, size=72, fill=_rgb("E8F7FF"), act=_rgb("00E5FF"), stroke=7, sc=(0, 20, 40), hbg=(8, 24, 48, 255), hfg=_rgb("00E5FF")),
    "horror": dict(desc="horror, dark, spooky, thriller", font="specialelite", wt=None, size=76, fill=_rgb("EEEEEE"), act=_rgb("E10600"), stroke=7, hbg=(22, 0, 0, 255), hfg=_rgb("EEEEEE")),
    "clean": dict(desc="interviews, general talk, lifestyle, story", font="poppins", wt=None, size=66, up=False, gmax=3, act=_rgb("FFD84D"), stroke=6, scale=1.06, punct=True, hsize=52, hfg=(20, 20, 20)),
    "warm": dict(desc="casual, comedy, relationships, friendly", font="nunito", wt=900, size=70, up=False, gmax=3, act=_rgb("FF8FA3"), stroke=6, scale=1.06, punct=True, hsize=54, hbg=(255, 244, 230, 255), hfg=(60, 30, 20)),
    "business": dict(desc="business, finance, motivation (highlight box)", font="montserrat", wt=800, size=68, act=(17, 17, 17), actbox=_rgb("2ECC71"), stroke=7, scale=1.0, hsize=56, hbg=(16, 24, 40, 255), hfg=(255, 255, 255)),
    "serious": dict(desc="news, politics, true crime, health, grief, heavy topics", font="playfair", wt=700, size=60, up=False, gmax=3, act=_rgb("E8C766"), stroke=0, shadow=False, scale=1.0, box=(0, 0, 0, 175), punct=True, hsize=52, hbg=(18, 18, 18, 255), hfg=(255, 255, 255)),
    "tech": dict(desc="tech, AI, science, dev, startups", font="jetbrains", wt=700, size=54, up=False, gmax=3, act=_rgb("4DD0FF"), stroke=0, shadow=False, scale=1.0, box=(10, 16, 26, 205), punct=True, hsize=46, hbg=(10, 16, 26, 255), hfg=_rgb("4DD0FF")),
}
STYLES = {k: {**BASE, **v} for k, v in STYLES.items()}


def _posix(p: str | Path) -> str:
    return os.path.abspath(str(p)).replace("\\", "/")


def _ff(args: list[str]) -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", "-y"] + [str(x) for x in args], capture_output=True).stdout


@lru_cache(None)
def has_nvenc() -> bool:
    """Check whether ffmpeg can actually initialize NVIDIA h264_nvenc at runtime."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
             "-c:v", "h264_nvenc", "-pix_fmt", "yuv420p", "-f", "null", "-"],
            capture_output=True, text=True, timeout=10,
        )
        return r.returncode == 0
    except Exception:
        return False


def _slug(s: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", EMOJI_RE.sub("", s or "").lower()).strip("-")[:n] or "clip"


_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ॲ": "a",
}
_MATRAS = {
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}
_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f", "य़": "y",
}
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def deva_to_hinglish(text: str) -> str:
    """Convert Devanagari text to readable Hinglish (Romanized Hindi) with basic schwa deletion."""
    if not text or not any("\u0900" <= ch <= "\u097F" for ch in text):
        return text
    text = text.translate(_DIGITS).replace("।", ".")

    def conv_word(w: str) -> str:
        # Tokenize consonant + optional nukta into base glyphs + marks
        tokens: list[tuple[str, str]] = []  # (kind: C|V|M|H|N|O, val)
        i = 0
        while i < len(w):
            ch = w[i]
            if ch == "\u093C":  # standalone nukta
                i += 1
                continue
            if i + 1 < len(w) and w[i + 1] == "\u093C" and (ch + "\u093C") in _CONS:
                tokens.append(("C", _CONS[ch + "\u093C"]))
                i += 2
                continue
            if ch in _CONS:
                tokens.append(("C", _CONS[ch]))
            elif ch in _VOWELS:
                tokens.append(("V", _VOWELS[ch]))
            elif ch in _MATRAS:
                tokens.append(("M", _MATRAS[ch]))
            elif ch == "्":
                tokens.append(("H", ""))
            elif ch in ("ं", "ँ"):
                tokens.append(("N", ch))
            elif ch == "ः":
                tokens.append(("O", "h"))
            else:
                tokens.append(("O", ch))
            i += 1

        out: list[str] = []
        n = len(tokens)
        for idx, (k, v) in enumerate(tokens):
            if k == "C":
                out.append(v)
                nxt = tokens[idx + 1] if idx + 1 < n else None
                if nxt and nxt[0] in ("M", "H"):
                    continue
                # Suppress trailing schwa at word end (unless single consonant)
                if idx == n - 1 or (nxt and nxt[0] == "O" and idx + 1 == n - 1):
                    if idx > 0:
                        continue
                # Basic medial schwa deletion: C + a + C + (M/C) when preceded by vowel/matra
                prev = tokens[idx - 1] if idx > 0 else None
                if prev and prev[0] in ("V", "M") and nxt and nxt[0] == "C":
                    nxt2 = tokens[idx + 2] if idx + 2 < n else None
                    if nxt2 and nxt2[0] in ("M", "V", "N") or idx + 1 == n - 1:
                        continue
                out.append("a")
            elif k in ("V", "M", "O"):
                out.append(v)
            elif k == "N":
                nxt = tokens[idx + 1] if idx + 1 < n else None
                if nxt and nxt[0] == "C" and nxt[1] in ("p", "ph", "b", "bh", "m"):
                    out.append("m")
                else:
                    out.append("n")
        return "".join(out)

    return re.sub(r"[\u0900-\u097F]+", lambda m: conv_word(m.group(0)), text)


def fontpath(key: str, dl: bool = True) -> Optional[str]:
    if key not in FONTS:
        return None
    p = HOME / "fonts" / f"{key}.ttf"
    if p.exists():
        return str(p)
    if not dl:
        return None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(FB + FONTS[key], p)
        return str(p)
    except Exception:
        return None


@lru_cache(None)
def _font(key: str, wt: Optional[int], size: int):
    from PIL import ImageFont
    cands = [
        fontpath(key),
        os.environ.get("CLIP_FONT"),
        "C:/Windows/Fonts/arialbd.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for p in cands:
        if p and os.path.exists(p):
            f = ImageFont.truetype(p, size)
            try:
                if wt:
                    f.set_variation_by_axes([wt if (a["name"] in (b"Weight", "Weight")) else a["default"] for a in f.get_variation_axes()])
            except Exception:
                pass
            return f
    return ImageFont.load_default(size)


def _tw(d, s: str, f) -> int:
    b = d.textbbox((0, 0), s, font=f)
    return b[2] - b[0]


def _cap_png(words: list[str], act: int, path: str, st: dict[str, Any], size: Optional[int] = None) -> None:
    from PIL import Image, ImageDraw, ImageFilter
    size = size or st["size"]
    im = Image.new("RGBA", (W, 260), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f = _font(st["font"], st["wt"], size)
    fa = _font(st["font"], st["wt"], int(size * st["scale"]))
    sp = int(size * 0.28) + (24 if st["actbox"] else 0)
    ws = [_tw(d, x, fa if i == act else f) for i, x in enumerate(words)]
    tot = sum(ws) + sp * (len(words) - 1)
    if tot > W - 100:
        _cap_png(words, act, path, st, int(size * (W - 100) / max(tot, 1)))
        return
    x = (W - tot) // 2
    if st["box"]:
        d.rounded_rectangle([x - 34, 120 - int(size * 0.7), x + tot + 34, 120 + int(size * 0.92)], 22, fill=st["box"])
    for i, t in enumerate(words):
        ft = fa if i == act else f
        y = 120 - ft.size // 2 - (6 if i == act and st["scale"] > 1 else 0)
        if i == act and st["actbox"]:
            bb = d.textbbox((x, y), t, font=ft)
            d.rounded_rectangle([bb[0] - 16, bb[1] - 10, bb[2] + 16, bb[3] + 10], 16, fill=st["actbox"])
        elif st["shadow"]:
            sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
            ImageDraw.Draw(sh).text((x + 4, y + 8), t, font=ft, fill=(0, 0, 0, 170), stroke_width=st["stroke"] + 1, stroke_fill=(0, 0, 0, 170))
            im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(6)))
        d.text(
            (x, y), t, font=ft,
            fill=st["act"] if i == act else st["fill"],
            stroke_width=0 if (i == act and st["actbox"]) else st["stroke"],
            stroke_fill=st["sc"],
        )
        x += ws[i] + sp
    im.save(path)


def _hook_png(text: str, path: str, st: dict[str, Any]) -> None:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, features
    if any(ord(ch) > 127 for ch in text) and not features.check("raqm"):
        fontpath("notodeva", dl=True)
        bg = st["hbg"][:3]
        fg = st["hfg"]
        sz = st["hsize"]
        lines, cur = [], ""
        for w in text.split():
            t = (cur + " " + w).strip()
            if len(t) > 24 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = t
        if cur:
            lines.append(cur)
        body = "\\N".join(lines)
        fc = lambda c: f"&H00{c[2]:02X}{c[1]:02X}{c[0]:02X}"
        fn = "Noto Sans Devanagari" if any("\u0900" <= ch <= "\u097F" for ch in text) else st["font"]
        ass = (
            f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: 420\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: H,{fn},{sz},{fc(fg)},{fc(fg)},{fc(bg)},{fc(bg)},1,0,0,0,100,100,0,0,1,0,0,5,20,20,20,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            f"Dialogue: 0,0:00:00.00,0:00:05.00,H,,0,0,0,,{{\\an5\\pos({W // 2},210)}}{body}\n"
        )
        ap = path + ".ass"
        tp = path + ".raw.png"
        Path(ap).write_text(ass, encoding="utf-8")
        esc = lambda p: _posix(p).replace(":", "\\\\:")
        fdir = esc(HOME / "fonts")
        _ff(["-f", "lavfi", "-i", f"color=c=0x{bg[0]:02X}{bg[1]:02X}{bg[2]:02X}:s={W}x420", "-vf", f"ass={esc(ap)}:fontsdir={fdir}", "-frames:v", "1", tp])
        raw = Image.open(tp).convert("RGB")
        solid = Image.new("RGB", raw.size, bg)
        bb = ImageChops.difference(raw, solid).getbbox() or (100, 140, W - 100, 280)
        tw_, th_ = bb[2] - bb[0], bb[3] - bb[1]
        bw = min(W - 60, tw_ + 76)
        bh = min(340, th_ + 52)
        x0 = (W - bw) // 2
        im = Image.new("RGBA", (W, 420), (0, 0, 0, 0))
        sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle([x0 + 6, 52, x0 + bw + 6, 52 + bh], 26, fill=(0, 0, 0, 140))
        im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)))
        ImageDraw.Draw(im).rounded_rectangle([x0, 40, x0 + bw, 40 + bh], 26, fill=st["hbg"])
        im.paste(raw.crop(bb).convert("RGBA"), ((W - tw_) // 2, 40 + (bh - th_) // 2))
        im.save(path)
        for tmp in (ap, tp):
            if os.path.exists(tmp):
                os.remove(tmp)
        return

    im = Image.new("RGBA", (W, 420), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f = _font(st["font"], st["wt"], st["hsize"])
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if _tw(d, t, f) > 880 and cur:
            lines.append(cur)
            cur = w
        else:
            cur = t
    lines.append(cur)
    lh = int(st["hsize"] * 1.25)
    bw = max(_tw(d, l, f) for l in lines) + 70
    bh = lh * len(lines) + 46
    x0 = (W - bw) // 2
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([x0 + 6, 52, x0 + bw + 6, 52 + bh], 26, fill=(0, 0, 0, 140))
    im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)))
    d.rounded_rectangle([x0, 40, x0 + bw, 40 + bh], 26, fill=st["hbg"])
    for i, l in enumerate(lines):
        d.text(((W - _tw(d, l, f)) // 2, 56 + i * lh), l, font=f, fill=st["hfg"])
    im.save(path)


def _groups(ws: list[dict[str, Any]], gmax: int, gap: float) -> list[list[dict[str, Any]]]:
    g, cur = [], []
    for w in ws:
        if cur and (len(cur) >= gmax or w["s"] - cur[-1]["e"] > gap or cur[-1]["end"]):
            g.append(cur)
            cur = []
        cur.append(w)
    return g + ([cur] if cur else [])


def _write_ass(ws: list[dict[str, Any]], st: dict[str, Any], Wd: int, Ht: int, cy_mid: int, dur: float, path: str) -> None:
    def ac(c, a=0):
        return f"&H{a:02X}{c[2]:02X}{c[1]:02X}{c[0]:02X}"

    def at(t: float):
        cs = max(0, int(round(t * 100)))
        s, cc = divmod(cs, 100)
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{s:02d}.{cc:02d}"

    fontpath(st["font"], dl=True)
    fn = "Noto Sans Devanagari" if st["font"] == "notodeva" else st["font"]
    sc_pct = int(round(st["scale"] * 100))
    bord = max(1, round(st["stroke"] * 0.7)) if not st["box"] else 14
    bstyle = 3 if st["box"] else 1
    oc = ac(st["box"][:3], 255 - st["box"][3]) if st["box"] else ac(st["sc"])
    bc = "&HB0000000" if st["shadow"] else "&H00000000"
    lines = [
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: {Wd}\nPlayResY: {Ht}\n\n",
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n",
        f"Style: Cap,{fn},{st['size']},{ac(st['fill'])},{ac(st['act'])},{oc},{bc},1,0,0,0,100,100,0,0,{bstyle},{bord},{4 if st['shadow'] else 0},5,40,40,20,1\n\n",
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n",
    ]
    c_fill, c_act = ac(st["fill"]), ac(st["act"])
    for g in _groups(ws, st["gmax"], st["gap"]):
        tot_chars = sum(len(x["w"]) for x in g) + len(g) - 1
        fs_tag = f"\\fs{int(st['size'] * min(1.0, 18 / max(tot_chars, 1)))}" if tot_chars > 18 else ""
        for i, w in enumerate(g):
            end = g[i + 1]["s"] if i + 1 < len(g) else min(g[-1]["e"] + 0.25, dur)
            end = max(end, w["s"] + 0.08)
            parts = []
            for j, x in enumerate(g):
                txt = x["w"].replace("{", "(").replace("}", ")")
                if j == i:
                    parts.append(f"{{\\c{c_act}\\fscx{sc_pct}\\fscy{sc_pct}}}{txt}{{\\c{c_fill}\\fscx100\\fscy100}}")
                else:
                    parts.append(txt)
            lines.append(f"Dialogue: 0,{at(w['s'])},{at(end)},Cap,,0,0,0,,{{\\an5\\pos({Wd // 2},{cy_mid}){fs_tag}}}{' '.join(parts)}\n")
    Path(path).write_text("".join(lines), encoding="utf-8")


def render_clip(
    meta: dict[str, Any],
    transcript_obj: dict[str, Any],
    plan_obj: dict[str, Any],
    clip: dict[str, Any],
    opts: dict[str, Any],
) -> tuple[str, str, str]:
    """Render one clip to MP4 and generate its QA contact sheet. Returns (mp4_path, sheet_path, encoder_used)."""
    from PIL import Image, features

    src = meta["file"]
    sw, sh_ = int(meta.get("width", 0) or 0), int(meta.get("height", 0) or 0)
    total_dur = float(meta.get("duration") or 1e9)
    asp = opts.get("aspect", "9:16")
    Wd, Ht = ASPECTS[asp]
    t0 = float(clip["start"])
    t1 = min(float(clip["end"]), total_dur)
    dur = max(0.5, t1 - t0)

    sty = clip.get("style") or plan_obj.get("style") or "clean"
    st = dict(STYLES.get(sty if sty in STYLES else "clean"))
    st["gmax"] = int(opts.get("words", 3))
    if opts.get("font_size"):
        try:
            fs = int(opts["font_size"])
            if 24 <= fs <= 160:
                st["size"] = fs
        except (TypeError, ValueError):
            pass

    sub_script = (opts.get("subtitle_script") or plan_obj.get("subtitle_script") or "hinglish").lower()
    raw_slice = [w for w in (transcript_obj.get("words") or []) if t0 - 0.05 <= w["s"] < t1]
    raw = []
    in_bracket = False
    in_paren = False
    for r in raw_slice:
        tok = r["w"]
        if in_bracket:
            if "]" in tok:
                in_bracket = False
            continue
        if in_paren:
            if ")" in tok:
                in_paren = False
            continue
        if tok.startswith("[") and "]" not in tok:
            in_bracket = True
            continue
        if SOLO_PAREN_MUSIC_RE.match(tok) and ")" not in tok:
            in_paren = True
            continue
        cleaned_tok = NON_SPEECH_RE.sub("", tok).strip()
        if cleaned_tok:
            raw.append({**r, "w": cleaned_tok})
    has_deva = (sub_script != "hinglish") and any("\u0900" <= ch <= "\u097F" for r in raw for ch in r["w"])
    if has_deva:
        st.update(font="notodeva", wt=700, up=False)
    fontpath(st["font"], dl=True)

    fix = {k.upper(): v for k, v in (plan_obj.get("fix") or {}).items()}

    def keepc(w: str, extra: str) -> str:
        return "".join(ch for ch in w if unicodedata.category(ch)[0] in "LMN" or ch in extra)

    def clean(w: str) -> str:
        core = keepc(w, "'’")
        w = fix.get(core.upper(), w)
        if sub_script == "hinglish":
            w = deva_to_hinglish(w)
        w = keepc(w, "'’!?*,.-।%$" if st["punct"] else "'’!?*-%$")
        if opts.get("censor", True) and SWEAR_RE.match(core) and len(w) > 1:
            w = w[0] + "*" * (len(core) - 1)
        return w.upper() if st["up"] else w

    ws = [dict(w, s=w["s"] - t0, e=min(w["e"] - t0, dur), end=bool(END_RE.search(w["w"])), w=clean(w["w"])) for w in raw]
    ws = [w for w in ws if w["w"]]

    out_dir = Path(opts["out"])
    out_dir.mkdir(parents=True, exist_ok=True)
    out = str(out_dir / f"{int(clip['n']):02d}_{_slug(clip.get('title') or clip.get('hook'))}.mp4")
    wk = out + "_work"
    os.makedirs(wk, exist_ok=True)

    use_ass = has_deva and not features.check("raqm")
    cy = int(Ht * CAPY[asp]) - 120
    hy = int(Ht * 0.12)
    inp = ["-ss", f"{t0:.3f}", "-t", f"{dur:.3f}", "-i", src]
    n = 1
    hk = None

    if use_ass:
        ass_p = f"{wk}/caps.ass"
        _write_ass(ws, st, Wd, Ht, cy + 120, dur, ass_p)
    else:
        blank = f"{wk}/blank.png"
        Image.new("RGBA", (W, 260), (0, 0, 0, 0)).save(blank)
        seq, k, seen = [], 0, {}
        for g in _groups(ws, st["gmax"], st["gap"]):
            for i, w in enumerate(g):
                key = (tuple(x["w"] for x in g), i)
                if key not in seen:
                    seen[key] = f"{wk}/c{k:04d}.png"
                    k += 1
                    _cap_png(list(key[0]), i, seen[key], st)
                end = g[i + 1]["s"] if i + 1 < len(g) else min(g[-1]["e"] + 0.25, dur)
                seq.append((seen[key], w["s"], max(end, w["s"] + 0.08)))
        lst, t = [], 0.0
        for p, s, e in seq:
            if s > t + 0.01:
                lst.append((blank, s - t))
            s = max(s, t)
            if e > s:
                lst.append((p, e - s))
                t = e
        if dur > t or not lst:
            lst.append((blank, max(0.1, dur - t)))
        with open(f"{wk}/caps.txt", "w", encoding="utf-8") as f:
            for p, d in lst:
                f.write(f"file '{_posix(p)}'\nduration {d:.4f}\n")
            f.write(f"file '{_posix(lst[-1][0])}'\n")
        _ff(["-f", "concat", "-safe", "0", "-i", f"{wk}/caps.txt", "-vf", "fps=30,format=rgba", "-c:v", "qtrle", "-t", f"{dur:.3f}", f"{wk}/caps.mov"])
        inp += ["-i", f"{wk}/caps.mov"]
        n += 1

    if opts.get("hook") and clip.get("hook"):
        hk_txt = EMOJI_RE.sub("", clip["hook"]).strip()
        if sub_script == "hinglish":
            hk_txt = deva_to_hinglish(hk_txt)
        _hook_png(hk_txt, f"{wk}/hook.png", st)
        inp += ["-loop", "1", "-t", f"{dur:.3f}", "-i", f"{wk}/hook.png"]
        hk = n
        n += 1

    if sw:
        if opts.get("fit") == "blur":
            bw, bh = (Wd // 4) // 2 * 2, (Ht // 4) // 2 * 2
            vid = (
                f"[0:v]fps=30,format=yuv420p,split=2[a][b];[a]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},boxblur=10:3,scale={Wd}:{Ht}:flags=bilinear[bg];"
                f"[b]scale={Wd}:{Ht}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[s];"
            )
        else:
            ar = Wd / Ht
            if sw / sh_ >= ar:
                ch = sh_
                cw = min(sw, round(sh_ * ar))
                cx = int(min(max(float(opts.get("focus", 0.5)) * sw - cw / 2, 0), sw - cw))
                cyy = 0
            else:
                cw = sw
                ch = min(sh_, round(sw / ar))
                cx = 0
                cyy = (sh_ - ch) // 2
            vid = f"[0:v]fps=30,crop={cw // 2 * 2}:{ch // 2 * 2}:{cx}:{cyy},scale={Wd}:{Ht}:flags=lanczos,setsar=1[s];"
        aud = "[0:a]"
    else:
        inp += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", f"color=c={opts.get('bgcolor', '0x101820')}:s={Wd}x{Ht}:r=30"]
        vid = (
            f"[{n}:v]format=yuv420p,setsar=1[s0];[wv]showwaves=s=1000x280:mode=cline:rate=30:colors=white,colorkey=0x000000:0.25:0.1,format=rgba[wf];"
            f"[s0][wf]overlay=40:{int(Ht * 0.8)}[s];"
        )
        n += 1
        aud = "[0:a]"

    if use_ass:
        esc = lambda p: _posix(p).replace(":", "\\\\:")
        fc = vid + f"[s]ass={esc(ass_p)}:fontsdir={esc(HOME / 'fonts')}[s3];"
    else:
        fc = vid + f"[s][1:v]overlay=0:{cy}[s3];"

    fc += (
        f"[{hk}:v]format=rgba,fade=t=out:st=2.95:d=0.25:alpha=1[hkk];[s3][hkk]overlay=0:{hy}:enable='lte(t,3.2)',format=yuv420p[v];"
        if hk else "[s3]format=yuv420p[v];"
    )
    fade = f"afade=t=in:d=0.08,afade=t=out:st={max(0.1, dur - 0.25):.3f}:d=0.25,loudnorm=I=-14:TP=-1.2:LRA=11[a]"
    fc += f"{aud}asplit=2[ao][wv];[ao]{fade}" if not sw else f"{aud}{fade}"

    fast = opts.get("quality", "high") == "fast"
    rdev = opts.get("render_device", "auto")
    if rdev == "gpu" and not has_nvenc():
        raise RuntimeError("GPU rendering (h264_nvenc) requested, but NVENC is not available on this machine.")

    nvenc_args = ["-c:v", "h264_nvenc", "-preset", "p2" if fast else "p5", "-rc", "vbr", "-cq", "22" if fast else "19"]
    x264_args = ["-c:v", "libx264", "-preset", "veryfast" if fast else "medium", "-crf", "21" if fast else "18"]
    if rdev == "gpu":
        attempts = [("h264_nvenc", nvenc_args, True), ("h264_nvenc", nvenc_args, False)]
    elif rdev == "cpu":
        attempts = [("libx264", x264_args, False)]
    else:
        attempts = (
            [("h264_nvenc", nvenc_args, True), ("h264_nvenc", nvenc_args, False), ("libx264", x264_args, False)]
            if has_nvenc()
            else [("libx264", x264_args, False)]
        )

    encoder_used = "libx264"
    last_err = ""
    for enc_name, v_args, use_hwdec in attempts:
        run_inp = (["-hwaccel", "cuda"] + inp) if (use_hwdec and sw) else inp
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-y"] + run_inp + [
                "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                *v_args, "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", "-t", f"{dur:.3f}", out,
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if r.returncode == 0:
            encoder_used = enc_name
            break
        last_err = r.stderr[-500:]
    else:
        raise RuntimeError("ffmpeg failed: " + last_err)

    shutil.rmtree(wk, ignore_errors=True)

    sheet = out + ".sheet.jpg"
    _ff(["-i", out, "-vf", f"fps={8 / max(dur, 1):.5f},scale=216:-1,tile=4x2", "-frames:v", 1, "-q:v", 4, sheet])
    return out, sheet, encoder_used
