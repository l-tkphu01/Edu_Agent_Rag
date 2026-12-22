FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TEST_SERVER_HOST=0.0.0.0 \
    TEST_SERVER_PORT=8010

WORKDIR /app

# Cài các thư viện runtime nhẹ cho server & Qdrant (không kéo onnxruntime/pymupdf 2.x gây tràn RAM Docker)
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir langgraph langgraph-checkpoint-postgres "psycopg[binary,pool]" pyyaml langchain-openrouter langchain-deepseek requests qdrant-client pypdf

# Copy mã nguồn backend, agent cập nhật chunk, pipeline chunking, test và giao diện đã build
# (Dữ liệu lớn raw_data_chunk/, output/, public/laws/ được mount qua volume trong docker-compose.yml)
COPY admin_api /app/admin_api
COPY agent_node /app/agent_node
COPY agent_update_chunk /app/agent_update_chunk
COPY ingestion_chunk /app/ingestion_chunk
COPY test_nodes /app/test_nodes
COPY frontend/dist /app/frontend/dist

RUN mkdir -p /app/ingestion_chunk/output /app/public/laws \
    && useradd --create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/health', timeout=3)" || exit 1

CMD ["python", "admin_api/server.py"]
