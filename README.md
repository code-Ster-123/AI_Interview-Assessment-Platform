# LiveKit AI Interview Suite

A role-agnostic interviewing platform (engineering, healthcare, sales, design, operations, or any other role) combining a **LiveKit voice pipeline** with **self-hosted GPU speech models** (**Moonshine Medium Streaming** for STT, in-process on CPU; **KittenTTS 2** for TTS on GPU), **Google Gemini 3.1 Flash-Lite** as the only cloud model (LLM), and **React**.

The engineering decisions behind this design, with the evidence for each one, are in the [decision log](docs/DECISION_LOG.md).

---

## 🌟 Key Features

1. **Resume-Based Personalized Question Generator:**
   - Upload any candidate resume (PDF).
   - Extracts page-by-page text via **PyMuPDF (`fitz`)** with scanned/image PDF detection.
   - Synthesizes a structured `CandidateProfile` with verified evidence and page citations.
   - Generates exactly three targeted questions (**Situational**, **Behavioural**, and **Role-specific**) using **Gemini 3.1 Flash-Lite**.
   - Enter the role you're hiring for, or leave it empty and the role is inferred from the resume.
   - Automated programmatic question validation with targeted single-question repair.

2. **Live Voice Interviewer (any role):**
   - WebRTC voice pipeline: Silero VAD ➔ **Moonshine streaming STT** (in-process, live captions) ➔ **Gemini 3.1 Flash-Lite** (LLM) ➔ **KittenTTS** (local GPU).
   - Speech never leaves your machine; only transcript text is sent to Gemini.
   - 3-question flow (`Situational` ➔ `Behavioural` ➔ `Role-specific`), from the resume or from a general bank tailored to the role entered when joining.
   - Role resolution: resume session ➔ role entered in the UI ➔ `ROLE_TITLE` ➔ general interview.
   - Adaptive mandate probing counter (`max_probes=2`), natural interruption handling, and adversarial jailbreak deflection.
   - **Echo Shield (Speaker Mode):** Client-side DSP auto-gating and push-to-interrupt spacebar mode for laptop speakers.

3. **Executive Hiring Evaluation Dashboard:**
   - Post-interview structured evaluation report generated via **Gemini 3.1 Flash-Lite**, run in-process when the interview ends.
   - Scoring calibration (1–5), recommendation badges (`STRONG HIRE` to `NO HIRE`), role expertise/communication KPIs, verbatim candidate quote evidence, and PDF export.

4. **Simple to run:**
   - No queue or database: interview state lives in memory, personalised question banks and reports are saved to disk.
   - Gemini calls retry once on failure.

---

## 🏗️ System Architecture

```mermaid

flowchart TD
    subgraph Client["Client"]
        Browser["React 18 + Vite (Port 3000)"]
    end

    subgraph Backend["Backend Services"]
        FastAPI["FastAPI Token & API Server (Port 8080)"]
        LiveKitWorker["LiveKit Agent Worker (agent.py)"]
    end

    subgraph Speech["Self-hosted Speech (GPU, WSL)"]
        MoonshineSTT["Moonshine Medium Streaming STT"]
        KittenTTS["KittenTTS 2 mini TTS (Port 8890)"]
    end

    subgraph GenAI["Google GenAI Models"]
        GeminiLLM["Gemini 3.1 Flash-Lite"]
    end

    Browser <-->|WebRTC Voice| LiveKitWorker
    Browser <-->|REST & SSE| FastAPI

    LiveKitWorker -->|Candidate audio| MoonshineSTT
    LiveKitWorker <-->|Transcript / Reply text| GeminiLLM
    LiveKitWorker -->|Reply text| KittenTTS

    FastAPI -->|Resume questions request| GeminiLLM
    LiveKitWorker -->|Evaluation request| GeminiLLM
    GeminiLLM -->|Evaluation report| LiveKitWorker

```

---

## ⏱️ Latency

Response latency is the time from when the candidate stops speaking to the interviewer's first audio. The figures are from one interview on the current build (5 replies, measured from the trace).

| Stage | p50 | p90 |
|---|---:|---:|
| Silence gate: 2 s after the last speech, plus waiting for the STT to finish | 2.00 s | 2.23 s |
| Gemini time to first token (runs during the gate) | 0.98 s | 1.22 s |
| Wait for Gemini after the gate opens | 0.78 s | 1.27 s |
| Decision to first audio (KittenTTS on local GPU, plus playout) | 0.60 s | 0.64 s |
| **Candidate stops → interviewer speaks** | **3.39 s** | **4.12 s** |

The 2 s gate is deliberate. It lets the candidate pause mid-answer without being cut off, and Gemini evaluates the answer during that wait. The [decision log](docs/DECISION_LOG.md) explains the design (decisions 10 and 11).

To reproduce the table from your own interviews, run this from `backend/`:

```bash
python latency_report.py
```

The script reads every gated trace in `backend/traces/`.

---

## 📁 Project Structure

```
livekit-voice-agent/
├── backend/
│   ├── .env.example             <-- Environment configuration template
│   ├── requirements.txt         <-- Python backend dependencies
│   ├── server.py                <-- FastAPI API & Token server (port 8080)
│   ├── agent.py                 <-- LiveKit STT/LLM/TTS pipeline agent worker
│   ├── orchestrator.py          <-- State machine, question bank & session persistence
│   ├── prompts.py               <-- System directives, probing limits & jailbreak deflection
│   ├── pdf_service.py           <-- PyMuPDF page-by-page extractor & scanned PDF detector
│   ├── resume_schemas.py        <-- Pydantic models (CandidateProfile, InterviewQuestion)
│   ├── resume_service.py        <-- Consolidated resume parsing & single-question repair
│   ├── validation_service.py    <-- Programmatic question grounding & distinctness checks
│   ├── evaluator.py             <-- Gemini structured evaluation engine
│   └── session_store.py         <-- Disk store for personalised question banks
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
├── speech/
│   ├── setup.sh                 <-- One-time install of both speech servers (WSL/Linux)
│   ├── start-tts.sh             <-- KittenTTS server
│   └── kitten/server.py         <-- OpenAI-compatible wrapper for KittenTTS 2 nano/mini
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
LLM_MODEL=gemini-3.1-flash-lite

# Self-hosted speech servers
MOONSHINE_MODEL=medium   # tiny | small | medium
TTS_BASE_URL=http://localhost:8890/v1
TTS_MODEL=kitten-tts-2-mini
TTS_VOICE=default

# Interviewer Configuration
INTERVIEW_LOCALE=en-US
ROLE_TITLE=            # optional fallback; leave empty for a general interview
RESUME_MODEL=gemini-3.1-flash-lite
EVALUATION_MODEL=gemini-3.1-flash-lite
```

### 2. Self-hosted Speech Servers (GPU)
Run inside WSL/Linux with an NVIDIA GPU (tested target: RTX 3050 6 GB).

```bash
bash speech/setup.sh      # one-time: creates the KittenTTS venv
bash speech/start-tts.sh  # KittenTTS on :8890
```
Check TTS with `curl localhost:8890/health`, or `GET /api/debug/speech-health` on the token server.
KittenTTS voices are listed at `http://localhost:8890/v1/voices`; set one with `TTS_VOICE`.
To save VRAM use `KITTEN_MODEL=KittenML/kitten-tts-2-nano`, or run TTS on CPU with `KITTEN_BACKEND=onnx`.

### 3. Backend Setup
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

### 4. Agent Worker
```bash
cd backend
python agent.py dev
```

### 5. Frontend Setup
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
