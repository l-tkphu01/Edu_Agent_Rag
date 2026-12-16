FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TEST_SERVER_HOST=0.0.0.0 \
    TEST_SERVER_PORT=8010

WORKDIR /app

# Cài thư viện dùng chung cho toàn bộ source root (dễ thêm package khi làm Node 2..10c)
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Copy toàn bộ mã nguồn backend & test (đã chặn .env, .git, __pycache__ qua .dockerignore)
COPY agent_node /app/agent_node
COPY test_nodes /app/test_nodes

RUN useradd --create-home --shell /usr/sbin/nologin appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/', timeout=3)" || exit 1

CMD ["python", "test_nodes/test_server.py"]
