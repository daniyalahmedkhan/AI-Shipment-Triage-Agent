# Shipment Triage API image (Week 4). Build context = repo root.
#   docker build -t shipment-triage .
# Railway builds this file automatically because it sits at the repo root.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 1) Dependencies first: code changes don't re-run pip (layer cache)
COPY week4-deploy/requirements.txt week4-deploy/requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries 10 -r week4-deploy/requirements.txt

# 2) Only the code the API needs (no tests, no SDK/CrewAI builds, no secrets)
COPY week1/python week1/python
COPY week2/graph week2/graph
COPY fixtures fixtures
COPY tests/*.json tests/
COPY week4-deploy/app week4-deploy/app

# 3) Code is root-owned and read-only for the app user: it can read and run it, never change it.
#    (a+rX also fixes files that arrive with owner-only permissions, e.g. rw-------)
RUN chmod -R a+rX /app && useradd --create-home --uid 10001 appuser
USER appuser

WORKDIR /app/week4-deploy
ENV PORT=8000
EXPOSE 8000
# Platforms like Railway inject their own PORT; locally it stays 8000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
