FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py .
# one worker, so the transcode queue and restart cleanup stay correct
CMD gunicorn -w 1 --threads 8 --timeout 600 -b 0.0.0.0:${PORT:-8000} server:app
