#!/usr/bin/env bash
# One-time setup of the self-hosted TTS server (run inside WSL/Linux with an NVIDIA GPU).
#   TTS: KittenTTS 2 (mini/nano) wrapper -> speech/kitten (port 8890)
# STT is Moonshine streaming, which runs inside the agent process (backend/moonshine_stt.py).
set -euo pipefail
cd "$(dirname "$0")"

# Venvs live on WSL's own ext4 disk: installing/importing torch from /mnt/c is many times slower.
VENV_ROOT="${SPEECH_VENV_ROOT:-$HOME/.venvs/livekit-speech}"
TTS_VENV="$VENV_ROOT/kitten"
mkdir -p "$VENV_ROOT"

echo "==> KittenTTS server"
python3 -m venv "$TTS_VENV"
"$TTS_VENV"/bin/pip install --upgrade pip -q
"$TTS_VENV"/bin/pip install -r kitten/requirements.txt
# espeak-ng is used by the phonemizer for English text normalisation.
if ! command -v espeak-ng >/dev/null 2>&1; then
  echo "NOTE: if KittenTTS fails to phonemize, install espeak-ng: sudo apt-get install -y espeak-ng"
fi

echo "Done. Start with: speech/start-tts.sh"
