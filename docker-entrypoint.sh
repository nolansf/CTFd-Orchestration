#!/bin/bash
set -e

# Run CTFd database migrations first (same as the base image does)
python manage.py db upgrade

exec gunicorn \
    --bind 0.0.0.0:8000 \
    --worker-class geventwebsocket.gunicorn.worker.GeventWebSocketWorker \
    --workers 1 \
    --timeout 120 \
    --log-level info \
    "CTFd:create_app()"