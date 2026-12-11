#!/usr/bin/env python3
"""
Dependency Checker & Installer for Simple Clipper Server (Local & Kaggle).

Usage:
  python setup.py           # Check and install/fix all Python, GPU CUDA 12, and font dependencies
  python setup.py --check   # Check only (no installs); exits 1 if required items are missing
"""

from __future__ import annotations

import argparse
import ctypes
import importlib.metadata
import os
import shutil
import site
import subprocess
import sys
from pathlib import Path

REQUIRED_PACKAGES = [
    ("fastapi", "fastapi>=0.115.0"),
    ("uvicorn", "uvicorn[standard]>=0.30.0"),
    ("python-multipart", "python-multipart>=0.0.9"),
    ("yt-dlp", "yt-dlp>=2025.1.0"),
    ("faster-whisper", "faster-whisper>=1.1.0"),
    ("av", "av<17"),
    ("pillow", "pillow>=10.0.0"),
    ("numpy", "numpy>=1.26.0"),
]

GPU_PACKAGES = [
    ("nvidia-cublas-cu12", "nvidia-cublas-cu12"),
    ("nvidia-cudnn-cu12", "nvidia-cudnn-cu12"),
]


def _pkg_version(dist_name: str) -> str | None:
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _av_compatible() -> tuple[bool, str | None]:
    ver = _pkg_version("av")
    if not ver:
        return False, None
    try:
        major = int(ver.split(".")[0])
        return major < 17, ver
    except ValueError:
        return True, ver


def _register_cuda_libs() -> list[Path]:
    roots = list(dict.fromkeys([*site.getsitepackages(), site.getusersitepackages()]))
    dirs: list[Path] = []
    for root in roots:
        nv = Path(root) / "nvidia"
        if not nv.is_dir():
            continue
        for sub in nv.iterdir():
            for leaf in ("bin", "lib"):
                d = sub / leaf
                if d.is_dir():
                    dirs.append(d)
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
                        for pat in ("libcublasLt.so*", "libcublas.so*", "libcudnn*.so*"):
                            for so in sorted(d.glob(pat)):
                                try:
                                    ctypes.CDLL(str(so), mode=rtld_global)
                                except OSError:
                                    pass
    return dirs


def _check_ffmpeg() -> dict[str, bool]:
    ffmpeg = bool(shutil.which("ffmpeg"))
    ffprobe = bool(shutil.which("ffprobe"))
    nvenc = False
    libass = False
    if ffmpeg:
        r_ver = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True)
        libass = "--enable-libass" in r_ver.stdout
        r_nv = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
             "-c:v", "h264_nvenc", "-pix_fmt", "yuv420p", "-f", "null", "-"],
            capture_output=True, text=True,
        )
        nvenc = r_nv.returncode == 0
    return {"ffmpeg": ffmpeg, "ffprobe": ffprobe, "libass": libass, "h264_nvenc": nvenc}


def _check_gpu_whisper() -> dict[str, object]:
    _register_cuda_libs()
    has_nvidia_smi = bool(shutil.which("nvidia-smi"))
    gpu_name = None
    if has_nvidia_smi:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            gpu_name = r.stdout.strip().splitlines()[0].strip()

    ct2_gpus = 0
    cublas_ok = False
    try:
        import ctranslate2
        ct2_gpus = ctranslate2.get_cuda_device_count()
        if ct2_gpus > 0:
            # Verify CUDA 12 cublas/cudnn can actually load
            lib_name = "cublas64_12.dll" if os.name == "nt" else "libcublas.so.12"
            try:
                ctypes.CDLL(lib_name)
                cublas_ok = True
            except OSError:
                cublas_ok = False
    except Exception:
        pass

    return {
        "nvidia_smi": has_nvidia_smi,
        "gpu_name": gpu_name,
        "ct2_cuda_gpus": ct2_gpus,
        "cuda12_cublas_loadable": cublas_ok,
    }


def _pip_install(specs: list[str]) -> bool:
    cmd = [sys.executable, "-m", "pip", "install", "-U", *specs]
    print(">>", " ".join(cmd), flush=True)
    r = subprocess.run(cmd)
    if r.returncode != 0 and os.name != "nt":
        r = subprocess.run([*cmd, "--break-system-packages"])
    return r.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Check & install all Simple Clipper Server dependencies.")
    ap.add_argument("--check", action="store_true", help="Check only; do not install anything.")
    ap.add_argument("--no-fonts", action="store_true", help="Skip downloading Google Fonts.")
    args = ap.parse_args()

    print(f"Python: {sys.version.split()[0]} ({sys.executable})")
    if sys.version_info < (3, 9):
        print("ERROR: Python 3.9+ is required.")
        return 1

    # 1. Check / install ffmpeg on Linux if missing
    ff = _check_ffmpeg()
    if not (ff["ffmpeg"] and ff["ffprobe"]):
        if not args.check and shutil.which("apt-get"):
            print("Installing ffmpeg via apt-get...")
            subprocess.run(["apt-get", "update", "-qq"], check=False)
            subprocess.run(["apt-get", "install", "-y", "-qq", "ffmpeg"], check=False)
            ff = _check_ffmpeg()

    # 2. Check Python packages
    missing_specs: list[str] = []
    print("\n--- Python Packages ---")
    for dist_name, spec in REQUIRED_PACKAGES:
        if dist_name == "av":
            ok, ver = _av_compatible()
            status = f"OK ({ver})" if ok else (f"INCOMPATIBLE ({ver}, need <17)" if ver else "MISSING")
            print(f"  {dist_name:18} {status}")
            if not ok:
                missing_specs.append(spec)
        else:
            ver = _pkg_version(dist_name)
            print(f"  {dist_name:18} {'OK (' + ver + ')' if ver else 'MISSING'}")
            if not ver:
                missing_specs.append(spec)

    # 3. Check GPU / CUDA 12 runtime packages
    has_gpu = bool(shutil.which("nvidia-smi"))
    if has_gpu:
        print("\n--- GPU / CUDA 12 Runtime ---")
        for dist_name, spec in GPU_PACKAGES:
            ver = _pkg_version(dist_name)
            print(f"  {dist_name:18} {'OK (' + ver + ')' if ver else 'MISSING'}")
            if not ver:
                missing_specs.append(spec)

    if missing_specs and not args.check:
        print("\nInstalling/fixing Python packages...")
        if not _pip_install(missing_specs):
            print("ERROR: pip install failed.")
            return 1

    # Re-check after install
    ff = _check_ffmpeg()
    gpu = _check_gpu_whisper()

    print("\n--- System & Media Tools ---")
    print(f"  ffmpeg             {'OK' if ff['ffmpeg'] else 'MISSING (install: winget install Gyan.FFmpeg)'}")
    print(f"  ffprobe            {'OK' if ff['ffprobe'] else 'MISSING'}")
    print(f"  ffmpeg libass      {'OK' if ff['libass'] else 'MISSING (needed for Devanagari ASS subtitles)'}")
    print(f"  ffmpeg h264_nvenc  {'OK' if ff['h264_nvenc'] else 'UNAVAILABLE (CPU libx264 fallback)'}")

    print("\n--- Whisper GPU Status ---")
    print(f"  GPU detected       {gpu['gpu_name'] or 'None'}")
    print(f"  ctranslate2 CUDA   {gpu['ct2_cuda_gpus']} device(s)")
    print(f"  CUDA 12 cublas     {'OK' if gpu['cuda12_cublas_loadable'] else 'MISSING (CPU fallback)'}")

    # 4. Download Google Fonts
    if not args.no_fonts and not args.check:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import renderer
            print("\n--- Subtitle Fonts ---")
            ok_fonts = sum(bool(renderer.fontpath(k, dl=True)) for k in renderer.FONTS)
            print(f"  Fonts ready: {ok_fonts}/{len(renderer.FONTS)} in {renderer.HOME / 'fonts'}")
        except Exception as exc:
            print(f"  Font setup warning: {exc}")

    # 5. LLM status summary
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import llm_planner
        ol = llm_planner.detect_ollama()
        print("\n--- AI Planners ---")
        print(f"  Ollama             {'RUNNING models=' + str(ol['models']) if ol['running'] else ('CLI installed, server not running' if ol['installed_cli'] else 'Not installed')}")
        print(f"  GEMINI_API_KEY     {'SET in env' if os.environ.get('GEMINI_API_KEY') else 'Not in env (can enter in web UI)'}")
    except Exception:
        pass

    # Determine pass/fail
    pkgs_ok = all(
        (_av_compatible()[0] if d == "av" else _pkg_version(d) is not None)
        for d, _ in REQUIRED_PACKAGES
    )
    gpu_ok = (not has_gpu) or (
        all(_pkg_version(d) is not None for d, _ in GPU_PACKAGES) and bool(gpu["cuda12_cublas_loadable"])
    )
    all_ok = pkgs_ok and ff["ffmpeg"] and ff["ffprobe"] and gpu_ok
    print("\nSummary:", "ALL READY" if all_ok else "MISSING / NEEDS ATTENTION")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
