# LiveKit AI Technical Interview Suite

A state-orchestrated technical interviewing platform combining **LiveKit full-duplex speech-to-speech**, **Google Gemini 3.8 Live**, **Gemini 3.1 Flash-Lite**, **Gemini 2.5 Flash**, **Celery + Redis**, and **React**.

---

## 🌟 Key Features

1. **Resume-Based Personalized Question Generator:**
   - Upload any candidate resume (PDF).
   - Extracts page-by-page text via **PyMuPDF (`fitz`)** with scanned/image PDF detection.
   - Synthesizes a structured `CandidateProfile` with verified evidence and page citations.
   - Generates exactly three targeted questions (**Situational**, **Behavioural**, and **Technical**) using **Gemini 3.1 Flash-Lite**.
   - Automated programmatic question validation with targeted single-question repair.

2. **Full-Duplex Live Voice Technical Interviewer:**
   - Real-time speech-to-speech streaming with **Gemini 3.8 Live** over WebRTC.
   - 3-Phase State Machine (`Resume Validation` ➔ `Core Technical` ➔ `Situational Bottleneck`).
   - Adaptive mandate probing counter (`max_probes=2`), natural interruption handling, and adversarial jailbreak deflection.
   - **Echo Shield (Speaker Mode):** Client-side DSP auto-gating and push-to-interrupt spacebar mode for laptop speakers.

3. **Executive Hiring Evaluation Dashboard:**
   - Post-interview structured evaluation report generated via **Gemini 2.5 Flash**.
   - Scoring calibration (1–5), recommendation badges (`STRONG HIRE` to `NO HIRE`), technical depth/communication KPIs, verbatim candidate quote evidence, and PDF export.

4. **Production Fault Tolerance & Resilience:**
   - **Redis Session Store & Write-Ahead Log (WAL):** Preserves turns and state machine coordinates; seamless session resumption upon disconnect.
   - **Decoupled Celery Worker:** Offloads heavy LLM evaluations from WebRTC workers with exponential retry backoff.
   - **Graceful Fallbacks:** Runs smoothly in-memory if Redis or Celery are not running.

---

## 🏗️ System Architecture

```mermaid
flowchart TD
    subgraph Client
        Browser["React 18 + Vite (Port 3000)"]
    end

    subgraph Backend Services
        FastAPI["FastAPI Token & API Server (Port 8080)"]
        LiveKitWorker["LiveKit Agent Worker (agent.py)"]
        CeleryWorker["Celery Worker (tasks.py)"]
    end

    subgraph In-Memory / Broker
        RedisStore[("Redis: State WAL & Celery Queue")]
    end

    subgraph Google GenAI Models
        GeminiLive["Gemini 3.8 Live (Duplex Voice)"]
        GeminiFlashLite["Gemini 3.1 Flash-Lite (Resume Assessment)"]
        GeminiFlash["Gemini 2.5 Flash (Hiring Evaluation)"]
    end

    Browser <-->|WebRTC Voice| LiveKitWorker
    Browser <-->|REST & SSE| FastAPI
    LiveKitWorker <-->|Duplex Audio Stream| GeminiLive
    FastAPI -->|Extract & Generate| GeminiFlashLite
    LiveKitWorker -->|State WAL & Enqueue Eval| RedisStore
    RedisStore --> CeleryWorker
    CeleryWorker -->|Structured Assessment| GeminiFlash
```

---

## 📁 Project Structure

```
livekit-voice-agent/
├── backend/
│   ├── .env.example             <-- Environment configuration template
│   ├── requirements.txt         <-- Python backend dependencies
│   ├── server.py                <-- FastAPI API & Token server (port 8080)
│   ├── agent.py                 <-- LiveKit Gemini 3.8 Live agent worker
│   ├── orchestrator.py          <-- State machine, question bank & session persistence
│   ├── prompts.py               <-- System directives, probing limits & jailbreak deflection
│   ├── pdf_service.py           <-- PyMuPDF page-by-page extractor & scanned PDF detector
│   ├── resume_schemas.py        <-- Pydantic models (CandidateProfile, InterviewQuestion)
│   ├── resume_service.py        <-- Consolidated resume parsing & single-question repair
│   ├── validation_service.py    <-- Programmatic question grounding & distinctness checks
│   ├── evaluator.py             <-- Gemini 2.5 Flash structured evaluation engine
│   ├── session_store.py         <-- Redis session store & Write-Ahead Log (WAL)
│   ├── tasks.py                 <-- Celery background evaluation task with backoff
│   ├── start-celery.sh          <-- Celery launcher (WSL/Linux)
│   └── start-celery.bat         <-- Celery launcher with solo pool (Windows)
├── frontend/
│   ├── package.json             <-- React, LiveKit, Lucide-React
│   ├── vite.config.js           <-- Vite dev configuration
│   └── src/
│       ├── App.jsx              <-- Main app shell with navigation tabs
│       ├── App.css              <-- Glassmorphism styling, responsive layout
│       └── components/
│           ├── ResumeQuestionGenerator.jsx <-- Resume upload, stages & question cards
│           ├── VoiceRoom.jsx               <-- Voice room with Echo Shield & orb
│           ├── EvaluationReportView.jsx    <-- Executive report dashboard & PDF export
│           └── AudioVisualizer.jsx         <-- Real-time audio waveform visualizer
├── start-all.bat                <-- Master launch script
├── start-token-server.bat       <-- Launches FastAPI server
├── start-agent.bat              <-- Launches LiveKit worker
├── start-frontend.bat           <-- Launches Vite React app
└── README.md
```

---

## ⚙️ Quick Start

### 1. Configure Environment
Copy `backend/.env.example` to `backend/.env` and insert your credentials:

```ini
# LiveKit Cloud Credentials (from https://cloud.livekit.io)
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=your_livekit_api_key
LIVEKIT_API_SECRET=your_livekit_api_secret

# Google Gemini Settings (from https://aistudio.google.com)
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.8-live
GEMINI_VOICE=Aoede

# Interviewer Configuration
INTERVIEW_LOCALE=en-US
ROLE_TITLE=Senior Machine Learning Engineer
RESUME_MODEL=gemini-3.1-flash-lite
RESUME_FALLBACK_MODEL=gemini-2.5-flash

# Optional: Redis & Celery Fault Tolerance
REDIS_URL=redis://localhost:6379/0
CELERY_BROKER_URL=redis://localhost:6379/0
CELERY_RESULT_BACKEND=redis://localhost:6379/1
```

### 2. Backend Setup
```bash
cd backend
python -m venv venv

# On Linux/WSL:
source venv/bin/activate
# On Windows:
# .\venv\Scripts\activate

pip install -r requirements.txt
python server.py
```

### 3. Agent Worker
```bash
cd backend
python agent.py dev
```

### 4. Frontend Setup
```bash
cd frontend
npm install
npm run dev
```
Open **`http://localhost:3000`** in your browser.

---

## 🔒 Security & Safe Practices
* `.env` and all secrets are strictly excluded via `.gitignore`.
* Never commit candidate resume files, private keys, or API tokens.
* All external credentials must be provided via environment variables.

---

## 📄 License
MIT License.
