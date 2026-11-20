import os
import json
import uuid
import asyncio
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from livekit import api

from session_store import RedisSessionStore
from pdf_service import extract_pdf_pages, PDFExtractionError
from resume_service import generate_consolidated_assessment

# Load environment variables from .env
load_dotenv()

app = FastAPI(title="LiveKit Voice Agent Token Server")

# Allow requests from React frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

LIVEKIT_URL = os.getenv("LIVEKIT_URL")
LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY")
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET")
EVALUATIONS_DIR = os.path.join(os.path.dirname(__file__), "evaluations")


@app.get("/")
def health_check():
    has_keys = bool(LIVEKIT_API_KEY and LIVEKIT_API_SECRET and LIVEKIT_URL)
    store = RedisSessionStore()
    return {
        "status": "online",
        "service": "LiveKit Voice Agent Backend",
        "livekit_configured": has_keys,
        "livekit_url": LIVEKIT_URL if has_keys else "Not configured in .env",
        "redis_connected": store.is_available,
    }


@app.post("/api/resume/generate-questions")
async def generate_resume_questions(
    file: UploadFile = File(...),
    candidate_id: Optional[str] = Form(None),
):
    """
    Upload candidate resume (PDF) and generate exactly 3 personalized, validated interview questions:
    1. Situational
    2. Behavioural
    3. Technical
    Uses Gemini 3.1 Flash-Lite with structured output.
    Persists questions to session storage for the Voice Agent.
    """
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file format. Please upload a PDF document (.pdf).",
        )

    MAX_SIZE = 10 * 1024 * 1024  # 10MB
    try:
        content = await file.read()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read uploaded file: {str(e)}")

    if len(content) > MAX_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of 10MB (Received: {len(content) / (1024 * 1024):.2f}MB).",
        )

    # Stage 1: Extract text page by page with PyMuPDF (fitz)
    try:
        pages_data = extract_pdf_pages(content)
    except PDFExtractionError as pe:
        raise HTTPException(status_code=422, detail=str(pe))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"PDF extraction error: {str(e)}")

    # Stage 2-5: Generate Candidate Profile, 3 Questions, and Validate
    try:
        result = await asyncio.to_thread(generate_consolidated_assessment, pages_data)
        
        # Generate a unique session identifier
        session_id = f"session_{uuid.uuid4().hex[:8]}"

        # Infer role title from candidate profile
        profile = result.get("profile", {})
        domains = profile.get("domains", [])
        role_title = domains[0] if domains else "Technical Candidate"

        # Bridge: Store personalized questions for the Voice Agent to load
        store = RedisSessionStore()
        store.save_custom_questions(session_id, result["questions"], role_title=role_title)
        if candidate_id:
            store.save_custom_questions(candidate_id, result["questions"], role_title=role_title)

        return {
            "success": True,
            "session_id": session_id,
            "candidate_id": candidate_id or session_id,
            "role_title": role_title,
            "filename": file.filename,
            "page_count": len(pages_data),
            "profile": profile,
            "questions": result["questions"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Question generation failed: {str(e)}")


@app.get("/api/session/{session_id}/questions")
def get_session_questions(session_id: str):
    """Retrieves custom interview questions associated with a session or candidate ID."""
    store = RedisSessionStore()
    custom_data = store.load_custom_questions(session_id)
    if not custom_data:
        raise HTTPException(status_code=404, detail=f"No custom questions found for session: {session_id}")
    return {
        "session_id": session_id,
        "role_title": custom_data.get("role_title", "Senior Machine Learning Engineer"),
        "questions": [q.model_dump() for q in custom_data.get("questions", [])],
    }


@app.get("/api/token")
def create_token(
    room_name: str = Query(..., description="The room name to join"),
    identity: str = Query(..., description="Unique participant identity"),
    name: str = Query(None, description="Optional participant display name"),
    session_id: str = Query(None, description="Optional session ID linked to resume questions"),
):
    if not LIVEKIT_API_KEY or not LIVEKIT_API_SECRET or not LIVEKIT_URL:
        raise HTTPException(
            status_code=500,
            detail="LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET must be configured in backend/.env",
        )

    # Check if custom questions exist for session_id or identity
    store = RedisSessionStore()
    has_custom = False
    target_id = session_id or identity
    custom_data = store.load_custom_questions(target_id)
    if custom_data:
        has_custom = True
        # Also associate with identity if different from session_id
        if session_id and session_id != identity:
            store.save_custom_questions(identity, custom_data["questions"], role_title=custom_data.get("role_title"))

    # Generate participant JWT access token with metadata payload
    metadata_payload = json.dumps({
        "session_id": session_id or identity,
        "has_custom_questions": has_custom,
    })

    token = (
        api.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(identity)
        .with_name(name or identity)
        .with_metadata(metadata_payload)
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
    )

    return {
        "token": token.to_jwt(),
        "server_url": LIVEKIT_URL,
        "room_name": room_name,
        "identity": identity,
        "session_id": session_id or identity,
        "custom_questions_loaded": has_custom,
    }


@app.get("/api/evaluations/status/{candidate_id}")
def get_evaluation_status(candidate_id: str, since: Optional[float] = None):
    """
    Checks the real-time processing status of a candidate's evaluation
    via disk reports and Redis session state.
    If 'since' timestamp is provided, only reports created/modified at or after 'since' are returned.
    """
    # 1. Check if finalized report exists on disk
    if os.path.exists(EVALUATIONS_DIR):
        matching_files = [
            f for f in os.listdir(EVALUATIONS_DIR)
            if f.startswith(f"{candidate_id}_") and f.endswith(".json")
        ]
        if matching_files:
            matching_files.sort(
                key=lambda f: os.path.getmtime(os.path.join(EVALUATIONS_DIR, f)),
                reverse=True,
            )
            latest_file = matching_files[0]
            latest_mtime = os.path.getmtime(os.path.join(EVALUATIONS_DIR, latest_file))

            # Only return as completed if generated during/after this specific interview session
            if since is None or latest_mtime >= (since - 2.0):
                return {
                    "candidate_id": candidate_id,
                    "status": "COMPLETED",
                    "filename": latest_file,
                }

    # 2. Check Redis session state if available
    store = RedisSessionStore()
    if store.is_available:
        saved = store.load_session(candidate_id)
        if saved:
            return {
                "candidate_id": candidate_id,
                "status": saved.get("status", "IN_PROGRESS"),
                "current_idx": saved.get("current_idx", 0),
                "probe_count": saved.get("probe_count", 0),
                "turns_count": len(saved.get("transcript", [])),
            }

    return {"candidate_id": candidate_id, "status": "IN_PROGRESS"}


@app.get("/api/evaluations/events")
async def evaluation_events_stream():
    """
    Server-Sent Events (SSE) endpoint streaming real-time evaluation events from Redis Pub/Sub.
    Enables zero-polling instant UI updates when Celery completes the evaluation.
    """
    store = RedisSessionStore()

    if not store.is_available:
        async def fallback_stream():
            yield "data: {\"event\": \"connected\", \"redis_active\": false}\n\n"
        return StreamingResponse(
            fallback_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    async def event_generator():
        pubsub = store.client.pubsub()
        pubsub.subscribe("interview:eval_events")
        yield "data: {\"event\": \"connected\", \"redis_active\": true}\n\n"
        try:
            while True:
                msg = await asyncio.to_thread(pubsub.get_message, timeout=1.0)
                if msg and msg["type"] == "message":
                    yield f"data: {msg['data']}\n\n"
                else:
                    yield ": ping\n\n"
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            pubsub.unsubscribe("interview:eval_events")
            pubsub.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/evaluations")
def list_evaluations():
    """Lists all available candidate evaluation reports."""
    if not os.path.exists(EVALUATIONS_DIR):
        return []

    reports = []
    files = [f for f in os.listdir(EVALUATIONS_DIR) if f.endswith(".json")]
    files.sort(
        key=lambda f: os.path.getmtime(os.path.join(EVALUATIONS_DIR, f)),
        reverse=True,
    )

    for filename in files:
        filepath = os.path.join(EVALUATIONS_DIR, filename)
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
                reports.append({
                    "filename": filename,
                    "candidate_id": data.get("candidate_id", "Unknown"),
                    "role_title": data.get("role_title", "Unknown"),
                    "overall_score": data.get("overall_score", 0),
                    "recommendation": data.get("recommendation", "N/A"),
                    "timestamp": os.path.getmtime(filepath),
                })
        except Exception:
            continue
    return reports


@app.get("/api/evaluations/latest")
def get_latest_evaluation():
    """Retrieves the most recent candidate evaluation report."""
    if not os.path.exists(EVALUATIONS_DIR):
        raise HTTPException(status_code=404, detail="No evaluations directory found.")

    files = [f for f in os.listdir(EVALUATIONS_DIR) if f.endswith(".json")]
    if not files:
        raise HTTPException(status_code=404, detail="No evaluation reports found yet.")

    files.sort(
        key=lambda f: os.path.getmtime(os.path.join(EVALUATIONS_DIR, f)),
        reverse=True,
    )
    latest_file = files[0]
    with open(os.path.join(EVALUATIONS_DIR, latest_file), "r", encoding="utf-8") as f:
        data = json.load(f)
    return {"filename": latest_file, "report": data}


@app.get("/api/evaluations/{filename}")
def get_evaluation_by_filename(filename: str):
    """Retrieves a specific candidate evaluation report by filename."""
    clean_filename = os.path.basename(filename)
    filepath = os.path.join(EVALUATIONS_DIR, clean_filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail=f"Report {filename} not found.")

    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {"filename": clean_filename, "report": data}


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", "8080"))
    print(f"Starting LiveKit Token Server on http://localhost:{port} ...")
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=True)
