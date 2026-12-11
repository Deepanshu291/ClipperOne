# Simple Clipper — Separated Python Backend + Next.js Studio

Full-stack AI video clipping studio separated into:
- **`backend/`**: Pure Python FastAPI + GPU Whisper + Ollama/Gemini + FFmpeg (`h264_nvenc` / `libx264` + HarfBuzz `libass`) REST API (runs locally or on Kaggle).
- **`frontend/`**: Next.js App Router (Server Components + API BFF Route Handlers + Client Studio UI) using **Tailwind CSS**, **shadcn/ui (Radix)**, **Lucide**, and **Zod** validation.

---

## 1. Run Python Backend (Locally)
```powershell
cd C:\Users\deepa\.gemini\antigravity\scratch\simple-clipper-server
.\.venv\Scripts\python.exe backend\setup.py
.\.venv\Scripts\uvicorn.exe --app-dir backend server:app --host 0.0.0.0 --port 8000
```
API docs: http://127.0.0.1:8000/docs

## 2. Or Run Python Backend on Kaggle
1. Enable **GPU** + **Internet** in your Kaggle Notebook.
2. Upload `backend/server.py`, `backend/db.py`, `backend/llm_planner.py`, `backend/renderer.py`, and `backend/kaggle_server.py` to `/kaggle/working/`.
3. Run:
   ```python
   !python /kaggle/working/kaggle_server.py
   ```
4. Copy the printed `https://*.trycloudflare.com` URL and click **Switch** in the Next.js sidebar to connect your local Next.js Studio directly to Kaggle!

## 3. Run Next.js Frontend
```powershell
cd C:\Users\deepa\.gemini\antigravity\scratch\simple-clipper-server\frontend
# Optional: set PYTHON_BACKEND_URL=http://127.0.0.1:8000 in .env.local
npm run dev
```
Open http://localhost:3000.
