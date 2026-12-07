"""Minimal OpenAI-compatible TTS server for the lightweight KittenTTS 2 models.

KittenML's official speech server only serves the 1.7B `kitten-tts-2` model through vLLM
(6 GB+ VRAM, Linux, driver 580+). The small models (`kitten-tts-2-nano` 17M, `kitten-tts-2-mini`
82M) ship only as a Python library, so this wraps one of them in `POST /v1/audio/speech`.
The LiveKit agent then talks to it through the stock `openai.TTS` plugin, the same way it
talks to the Parakeet STT server.

Run:  uvicorn server:app --host 0.0.0.0 --port 8890
"""

import io
import logging
import os
import re
import threading

import numpy as np
import soundfile as sf
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("kitten-tts-server")

MODEL_ID = os.getenv("KITTEN_MODEL", "KittenML/kitten-tts-2-mini")
# "torch" runs the float32 weights on `KITTEN_DEVICE`; "onnx" runs the int8 ONNX graphs.
BACKEND = os.getenv("KITTEN_BACKEND", "torch")
LANGUAGE = os.getenv("KITTEN_LANGUAGE", "en")
DEFAULT_VOICE = os.getenv("KITTEN_VOICE") or None  # None = the language's first voice


def _pick_device() -> str:
    explicit = os.getenv("KITTEN_DEVICE")
    if explicit:
        return explicit
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"


DEVICE = _pick_device()

from kittenml import KittenTTS  # noqa: E402  (imported after env parsing for clearer startup logs)

logger.info(f"Loading {MODEL_ID} (backend={BACKEND}, device={DEVICE}, language={LANGUAGE})...")
model = KittenTTS(MODEL_ID, backend=BACKEND, device=DEVICE)
SAMPLE_RATE = int(model.sample_rate)
# The model is not safe to call from several threads at once; requests take turns.
_model_lock = threading.Lock()

app = FastAPI(title="KittenTTS OpenAI-compatible server")


class SpeechRequest(BaseModel):
    # Extra OpenAI fields (stream_format, instructions, ...) are accepted and ignored.
    model_config = ConfigDict(extra="ignore")

    input: str
    model: str | None = None
    voice: str | None = None
    response_format: str = "pcm"
    speed: float = 1.0


_MARKDOWN = re.compile(r"[*_#`>~]|\[(.*?)\]\(.*?\)")


def _clean(text: str) -> str:
    """Strip markdown an LLM may emit so it is not read aloud, and collapse whitespace."""
    text = _MARKDOWN.sub(lambda m: m.group(1) or "", text)
    return re.sub(r"\s+", " ", text).strip()


def _resolve_voice(voice: str | None) -> str | None:
    if not voice or voice.lower() in {"default", "alloy"}:
        return DEFAULT_VOICE
    return voice


def _to_pcm16(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def _validate_voice(voice: str | None) -> None:
    try:
        model.resolve_voice(voice, LANGUAGE)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.on_event("startup")
def _warmup() -> None:
    # The first call loads the per-language graph and phonemizer; do it before traffic arrives.
    with _model_lock:
        model.generate("Hello.", voice=DEFAULT_VOICE, language=LANGUAGE)
    voices = model.available_voices.get(LANGUAGE, [])
    logger.info(f"KittenTTS ready at {SAMPLE_RATE} Hz. {LANGUAGE} voices: {voices}")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model": MODEL_ID,
        "backend": BACKEND,
        "device": DEVICE,
        "sample_rate": SAMPLE_RATE,
        "language": LANGUAGE,
        "default_voice": DEFAULT_VOICE,
    }


@app.get("/v1/voices")
def voices():
    return {"voices": model.voices(LANGUAGE)}


@app.post("/v1/audio/speech")
def speech(req: SpeechRequest):
    fmt = req.response_format.lower()
    if fmt not in {"pcm", "wav"}:
        raise HTTPException(
            status_code=400, detail=f"Unsupported response_format {fmt!r}; use 'pcm' or 'wav'"
        )
    text = _clean(req.input)
    voice = _resolve_voice(req.voice)
    _validate_voice(voice)
    headers = {"X-Sample-Rate": str(SAMPLE_RATE)}

    if not text:
        return Response(b"", media_type=f"audio/{fmt}", headers=headers)

    if fmt == "wav":
        with _model_lock:
            audio = model.generate(text, voice=voice, language=LANGUAGE, speed=req.speed)
        buf = io.BytesIO()
        sf.write(buf, audio, SAMPLE_RATE, format="WAV", subtype="PCM_16")
        return Response(buf.getvalue(), media_type="audio/wav", headers=headers)

    # Raw 16-bit mono PCM, streamed sentence by sentence so playback starts on the first chunk.
    # A short pause between sentences, matching what `model.generate` inserts.
    gap = _to_pcm16(np.zeros(int(0.15 * SAMPLE_RATE), dtype=np.float32))

    def pcm_chunks():
        with _model_lock:
            for i, chunk in enumerate(
                model.generate_stream(text, voice=voice, language=LANGUAGE, speed=req.speed)
            ):
                yield (gap if i else b"") + _to_pcm16(chunk)

    return StreamingResponse(pcm_chunks(), media_type="audio/pcm", headers=headers)
