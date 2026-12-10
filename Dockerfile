# ---- frontend build
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- runtime
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HOME=/tmp/hf
RUN useradd -m -u 1000 app
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY backend/ backend/
COPY eval/scenarios.yaml eval/scenarios.yaml
COPY --from=ui /ui/dist frontend/dist
# Fetch the ONNX encoders at build time so the first request is fast.
RUN cd backend && python -c "from app.rag.encoders import BiEncoder, CrossEncoder; BiEncoder(); CrossEncoder()" \
 && mkdir -p app/data/outputs && chown -R app:app /app /tmp/hf
USER app
WORKDIR /app/backend
EXPOSE 7860
# Hosts such as Render pass the port in $PORT; 7860 otherwise (Hugging Face Spaces, local Docker).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
