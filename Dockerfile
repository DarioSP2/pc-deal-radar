FROM python:3.12-slim

WORKDIR /app
COPY . /app

# Esegue lo scan in loop ogni 20 minuti (alternativa self-hosted su NAS/Docker)
ENV PYTHONUNBUFFERED=1
CMD ["sh", "-c", "while true; do python -m radar.runner; sleep 1200; done"]
