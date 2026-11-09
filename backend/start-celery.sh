#!/bin/bash
# Start Celery Worker in WSL / Linux
cd "$(dirname "$0")"
if [ -d "venv" ]; then
    source venv/bin/activate
fi

echo "========================================================"
echo " Starting Celery Worker for AI Interview Evaluation"
echo " Broker: Redis (localhost:6379)"
echo "========================================================"

celery -A tasks.celery_app worker --loglevel=info --concurrency=2
