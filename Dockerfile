# Kursalarm: small image, non-root, dependencies installed from hash-locked requirements.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    DB_PATH=/data/kursalarm.db

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt \
    && useradd --uid 10001 --no-create-home bot \
    && mkdir /data && chown bot /data

COPY src ./src
USER bot
CMD ["python", "-m", "kursalarm"]
