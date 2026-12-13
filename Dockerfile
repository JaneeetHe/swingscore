# SwingScore: one image that serves the API and the built frontend.
#
# Build:  docker build -t swingscore .
# Run:    docker run --rm -p 8000:8000 -v "${PWD}/docker_data:/data" swingscore
#
# The analysis runs on whatever this image contains, so this image IS the
# measurement environment. The reference and every calibrated threshold in
# config.py must be produced inside it, not on a developer's Windows machine:
# a Dec 13 dry run showed a Windows-built reference used on Linux inflates the
# contact noise floors 2-3.5x (DEVLOG, deploy plan).

# ---- Stage 1: frontend ----------------------------------------------------
FROM node:22-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- Stage 2: runtime -----------------------------------------------------
# Pinned to bookworm: the unsuffixed slim tag follows the newest Debian, where
# libglib2.0-0 is renamed and this build would break without any change here.
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg: OpenCV's own H.264 writer fails on Linux, and overlay.py re-encodes
#         through ffmpeg so the clips play in a browser. Without it every
#         overlay is flagged NOT BROWSER PLAYABLE.
# libgl1, libglib2.0-0: mediapipe 1.0.0 requires opencv-contrib-python, the
#         non-headless build, which needs these at import time.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Requirements first, so code changes do not reinstall every package.
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend/ backend/
# config.FRONTEND_DIST_DIR is <project root>/frontend/dist, and the project
# root here is /app.
COPY --from=frontend /app/frontend/dist frontend/dist

# Every runtime file (uploads, outputs, landmarks, SQLite) goes under /data.
# On Railway a volume is mounted there, so a redeploy keeps them.
ENV SWINGSCORE_DATA_DIR=/data

# Flat imports (`import config`) need backend/ as the working directory.
WORKDIR /app/backend
EXPOSE 8000

# One process, no --reload, no extra workers: the analysis lock in
# pipeline.py only holds within one process, and BackgroundTasks run in it.
# Railway supplies PORT; locally it defaults to 8000.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
