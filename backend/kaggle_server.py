#!/usr/bin/env python3
"""
Kaggle Notebook Launcher for Simple Clipper Full Pipeline Server.

Usage in a Kaggle Notebook (enable GPU + Internet in Notebook Settings):
  1. Upload `server.py`, `db.py`, `llm_planner.py`, `renderer.py`, and `kaggle_server.py` to `/kaggle/working/`
     (or attach them as a Kaggle Dataset).
  2. Optional: Set `GEMINI_API_KEY` in Kaggle Secrets/env, OR set `INSTALL_OLLAMA=1` to auto-install Ollama locally on Kaggle.
  3. Run: `!python /kaggle/working/kaggle_server.py`
  4. Open the printed `https://*.trycloudflare.com` URL.
"""

from __future__ import annotations

import os
import re
import shutil
import site
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

PORT = int(os.environ.get("PORT", "8000"))
WORK_DIR = Path(os.environ.get("CLIPPER_WORK_DIR", "/kaggle/working/clipper_jobs"))
CLOUDFLARED_BIN = Path("/tmp/cloudflared")
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    print(">>", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=check, text=True)


def ensure_system_deps() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        if shutil.which("apt-get"):
            run(["apt-get", "update", "-qq"], check=False)
            run(["apt-get", "install", "-y", "-qq", "ffmpeg"], check=False)
    pkgs = [
        "fastapi", "uvicorn[standard]", "python-multipart",
        "yt-dlp", "faster-whisper", "av<17", "pillow", "numpy",
    ]
    if shutil.which("nvidia-smi"):
        run(["nvidia-smi", "-L"], check=False)
        pkgs += ["nvidia-cublas-cu12", "nvidia-cudnn-cu12"]
    run([sys.executable, "-m", "pip", "install", "-q", "-U", *pkgs])

    if os.environ.get("INSTALL_OLLAMA") == "1" and not shutil.which("ollama"):
        run(["bash", "-c", "curl -fsSL https://ollama.com/install.sh | sh"], check=False)
        subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(3)
        pull_model = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
        run(["ollama", "pull", pull_model], check=False)


def collect_nvidia_lib_dirs() -> list[str]:
    dirs: list[str] = []
    for root in dict.fromkeys([*site.getsitepackages(), site.getusersitepackages()]):
        nv = Path(root) / "nvidia"
        if not nv.is_dir():
            continue
        for sub in nv.iterdir():
            for leaf in ("lib", "bin"):
                d = sub / leaf
                if d.is_dir():
                    dirs.append(str(d))
    return dirs


def locate_server_dir() -> Path:
    candidates = [
        Path.cwd() / "server.py",
        Path("/kaggle/working/server.py"),
        *Path("/kaggle/input").glob("*/server.py"),
        *Path("/kaggle/input").glob("*/*/server.py"),
    ]
    for c in candidates:
        if c.exists():
            return c.parent.resolve()
    raise FileNotFoundError(
        "server.py not found. Place server.py in /kaggle/working/ (or attach it via /kaggle/input/)."
    )


def ensure_cloudflared() -> Path:
    if shutil.which("cloudflared"):
        return Path(shutil.which("cloudflared"))  # type: ignore[arg-type]
    if not CLOUDFLARED_BIN.exists():
        print("Downloading cloudflared...", flush=True)
        urllib.request.urlretrieve(CLOUDFLARED_URL, CLOUDFLARED_BIN)
        CLOUDFLARED_BIN.chmod(0o755)
    return CLOUDFLARED_BIN


def start_ngrok(port: int) -> str:
    run([sys.executable, "-m", "pip", "install", "-q", "pyngrok"])
    from pyngrok import ngrok
    ngrok.set_auth_token(os.environ["NGROK_AUTHTOKEN"])
    tunnel = ngrok.connect(port, "http")
    return tunnel.public_url


def main() -> None:
    ensure_system_deps()
    server_dir = locate_server_dir()
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["CLIPPER_WORK_DIR"] = str(WORK_DIR)
    env["PYTHONUNBUFFERED"] = "1"
    nv_dirs = collect_nvidia_lib_dirs()
    if nv_dirs:
        existing_ld = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = os.pathsep.join(nv_dirs + ([existing_ld] if existing_ld else []))

    print(f"Starting FastAPI server from {server_dir} on port {PORT}...", flush=True)
    srv_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", str(PORT)],
        cwd=str(server_dir),
        env=env,
    )

    # Wait until local server responds
    url_health = f"http://127.0.0.1:{PORT}/health"
    for _ in range(30):
        try:
            with urllib.request.urlopen(url_health, timeout=2) as resp:
                print("Health check:", resp.read().decode("utf-8"), flush=True)
                break
        except Exception:
            time.sleep(1)

    tunnel_proc = None
    try:
        if os.environ.get("NGROK_AUTHTOKEN"):
            pub_url = start_ngrok(PORT)
            print(f"\n=== PUBLIC URL ===\nUI:   {pub_url}\nDocs: {pub_url}/docs\n", flush=True)
            srv_proc.wait()
        # else:
        #     cf = ensure_cloudflared()
        #     tunnel_proc = subprocess.Popen(
        #         [str(cf), "tunnel", "--url", f"http://127.0.0.1:{PORT}", "--no-autoupdate"],
        #         stdout=subprocess.PIPE,
        #         stderr=subprocess.STDOUT,
        #         text=True,
        #         bufsize=1,
        #     )
        #     pub_url = None
        #     assert tunnel_proc.stdout is not None
        #     for line in tunnel_proc.stdout:
        #         m = re.search(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", line)
        #         if m and not pub_url:
        #             pub_url = m.group(0)
        #             print(f"\n=== KAGGLE PUBLIC URL ===\nUI:   {pub_url}\nDocs: {pub_url}/docs\n", flush=True)
        #         if srv_proc.poll() is not None:
        #             break
    except KeyboardInterrupt:
        print("\nShutting down...", flush=True)
    finally:
        if tunnel_proc:
            tunnel_proc.terminate()
        srv_proc.terminate()


if __name__ == "__main__":
    main()
