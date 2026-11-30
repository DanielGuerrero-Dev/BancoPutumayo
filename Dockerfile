# Imagen compartida para los 5 servicios. Cada servicio arranca con su propio
# "command" definido en docker-compose.yml.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY common/ ./common/
COPY state_backup/ ./state_backup/
COPY worker/ ./worker/
COPY gateway/ ./gateway/
COPY monitor_atam/ ./monitor_atam/

RUN mkdir -p /data /results
