# Simple Clipper — Full Pipeline Server (Local & Kaggle)

Two-stage web studio + SQLite-backed backend implementing `MASTER_PROMPT.md`:

1. **Step 1 — Source & Transcript Setup (Persisted in SQLite)**:
   - Enter a URL (YouTube, Twitch, Kick, podcast) or upload a local file, choose Whisper model/device (`auto`/`cuda`/`cpu`) and language, and click **Download & Create Transcript**.
   - Registered in `clipper_jobs/clipper.db` with cached `meta.json`, downloaded media, and `transcript.json`.
   - **No redundant downloads**: If a step fails (`Retry (Keep Downloaded Source)`) or you submit the same YouTube video/source again, it reuses the cached media & transcript on disk.
   - **Left Sidebar**: Lists all registered sources with the **Source Title** and **`job_id`** subheading so you can switch between projects anytime (even across server restarts).
2. **Step 2 — Clip Creation Settings & AI Planner (Unlocks After Step 1)**:
   - Configure all `MASTER_PROMPT.md` settings (clip count, `9:16`/`1:1`/`4:5`, 10 typography styles + `auto`, clip length min/max, `crop`/`blur` + `left`/`center`/`right` focus, hook card, 2/3 words per line, review gate, render quality).
   - Pick **Local Ollama** (auto-detects installed models or shows install/pull suggestions), **Google Gemini API** Free Tier (`gemini-4-hydrogen`, `gemini-3.8-flash`, `gemini-3.5-flash-lite`), or **Heuristic** fallback.
3. **Step 3 & 4 — Plan Review, FFmpeg Render & QA**:
   - Edit timestamps, hooks, titles, styles, captions, and word spelling fixes (`fix`), or click **+ Generate More Clips**.
   - Renders clips via `ffmpeg` (with HarfBuzz/`libass` Devanagari shaping), generates QA contact sheets, and shows inline video players + downloads.

## Run Locally
```bash
cd C:\Users\deepa\.gemini\antigravity\scratch\simple-clipper-server
python setup.py          # checks & installs all Python, CUDA 12 GPU Whisper, and font deps
# python setup.py --check  # check-only mode

uvicorn server:app --host 0.0.0.0 --port 8000
```
Open http://localhost:8000 (Studio UI) or http://localhost:8000/docs (Swagger API).

## Run on Kaggle
1. Create a Kaggle Notebook with **Accelerator: GPU** and **Internet: On**.
2. Upload `server.py`, `db.py`, `llm_planner.py`, `renderer.py`, and `kaggle_server.py` to `/kaggle/working/` (or attach as a Dataset).
3. Optional environment variables:
   - `GEMINI_API_KEY=...`
   - `INSTALL_OLLAMA=1` and `OLLAMA_MODEL=qwen2.5:7b`
4. Run:
   ```python
   !python /kaggle/working/kaggle_server.py
   ```
5. Open the printed `https://*.trycloudflare.com` URL.
