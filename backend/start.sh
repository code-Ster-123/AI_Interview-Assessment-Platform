#!/usr/bin/env bash
set -e

echo "Starting LiveKit Agent Worker in background..."
python agent.py start &
AGENT_PID=$!

echo "Starting FastAPI Token Server on port ${PORT:-8080}..."
python -m uvicorn server:app --host 0.0.0.0 --port ${PORT:-8080} &
SERVER_PID=$!

cleanup() {
    echo "Received termination signal. Gracefully shutting down services..."
    kill -TERM $AGENT_PID $SERVER_PID 2>/dev/null || true
    wait $AGENT_PID $SERVER_PID 2>/dev/null || true
    exit 0
}

trap cleanup SIGINT SIGTERM

# Wait for whichever process exits first
wait -n $AGENT_PID $SERVER_PID
EXIT_CODE=$?

echo "A service exited with code $EXIT_CODE. Container exiting..."
kill -TERM $AGENT_PID $SERVER_PID 2>/dev/null || true
exit $EXIT_CODE
