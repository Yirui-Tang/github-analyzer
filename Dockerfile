FROM python:3.11-slim

WORKDIR /app

COPY github_backend/requirements.txt ./github_backend/requirements.txt
RUN pip install --no-cache-dir -r github_backend/requirements.txt

COPY github_backend/ ./github_backend/
COPY fronted/ ./fronted/

WORKDIR /app/github_backend

ENV PYTHONUNBUFFERED=1

EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
