#!/usr/bin/env bash
# KittenTTS 2 server, OpenAI-compatible at http://localhost:8890/v1
set -euo pipefail
cd "$(dirname "$0")/kitten"

export KITTEN_MODEL="${KITTEN_MODEL:-KittenML/kitten-tts-2-mini}"   # or KittenML/kitten-tts-2-nano
export KITTEN_BACKEND="${KITTEN_BACKEND:-torch}"                    # torch (GPU) or onnx (CPU int8)

exec "${SPEECH_VENV_ROOT:-$HOME/.venvs/livekit-speech}/kitten/bin/uvicorn" server:app --host 0.0.0.0 --port "${KITTEN_PORT:-8890}"
