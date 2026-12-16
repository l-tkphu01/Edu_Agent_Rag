FROM python:3.12-slim

# Không tạo file .pyc và in log Python ngay lập tức (dễ theo dõi docker logs)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TEST_SERVER_HOST=0.0.0.0 \
    TEST_SERVER_PORT=8010

WORKDIR /app

# Cài thư viện tối thiểu riêng cho Node 1 trước để tận dụng Docker layer cache
COPY agent_node/1_nodeQueryRewrite/requirements.txt /app/agent_node/1_nodeQueryRewrite/requirements.txt
RUN pip install --no-cache-dir -r /app/agent_node/1_nodeQueryRewrite/requirements.txt

# Chỉ COPY đúng các file cần thiết của Node 1 và test_nodes (TUYỆT ĐỐI không COPY .env hay .git)
COPY agent_node/1_nodeQueryRewrite/1_nodeQueryRewrite.py /app/agent_node/1_nodeQueryRewrite/
COPY agent_node/1_nodeQueryRewrite/1_nodeQueryRewrite.config.yaml /app/agent_node/1_nodeQueryRewrite/
COPY agent_node/1_nodeQueryRewrite/1_nodeQueryRewrite.prompt.md /app/agent_node/1_nodeQueryRewrite/
COPY agent_node/1_nodeQueryRewrite/1_nodeQueryRewrite.info.md /app/agent_node/1_nodeQueryRewrite/

COPY test_nodes/_base_node_tester.py /app/test_nodes/
COPY test_nodes/test_server.py /app/test_nodes/
COPY test_nodes/1_testQueryRewrite/1_testQueryRewrite.py /app/test_nodes/1_testQueryRewrite/
COPY test_nodes/1_testQueryRewrite/1_testQueryRewrite.html /app/test_nodes/1_testQueryRewrite/
COPY test_nodes/1_testQueryRewrite/mock_input.json /app/test_nodes/1_testQueryRewrite/

# Chạy bằng user không có quyền root để tăng an toàn container
RUN useradd --create-home --shell /usr/sbin/nologin appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/', timeout=3)" || exit 1

CMD ["python", "test_nodes/test_server.py"]
