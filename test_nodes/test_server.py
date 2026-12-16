"""Server HTTP test cục bộ (127.0.0.1:8010) tách riêng hoàn toàn khỏi backend chính.

Chạy:
    python test_nodes/test_server.py
Sau đó mở:
    http://127.0.0.1:8010/
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import importlib.util
import json
import os
import sys

TEST_DIR = Path(__file__).resolve().parent
NODE1_TEST_DIR = TEST_DIR / "1_testQueryRewrite"
sys.path.append(str(TEST_DIR))


def _load_node1_tester():
    """Nạp class QueryRewriteNodeTester từ file test của Node 1."""
    test_py = NODE1_TEST_DIR / "1_testQueryRewrite.py"
    spec = importlib.util.spec_from_file_location("node1_tester_mod", test_py)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.QueryRewriteNodeTester()


def _demo_mock_llm_runner(role, cfg, messages, max_tokens):
    """Mock LLM trả về câu hỏi giữ đủ ngữ cảnh (không dùng tag) để test HTML khi chưa có API key."""
    # Lấy nội dung câu hỏi cuối cùng từ tin nhắn human
    human_text = messages[-1][1]
    query_text = human_text.replace("<user_query>", "").replace("</user_query>", "").strip()
    payload = {
        "context_anchor": query_text,
        "items": [
            {"text": f"Xác định quy định áp dụng và mức hỗ trợ đối với: {query_text}"},
            {"text": f"Điều kiện bồi hoàn và thủ tục giải quyết liên quan đến: {query_text}"},
        ],
    }
    return {
        "content": json.dumps(payload, ensure_ascii=False),
        "response_metadata": {"finish_reason": "stop"},
    }


class TestRequestHandler(BaseHTTPRequestHandler):
    """Xử lý các endpoint kiểm thử Node 1 (chỉ bind 127.0.0.1)."""

    def _send_json(self, code: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        # Phục vụ trực tiếp form HTML basic của Node 1
        if self.path in ("/", "/1_testQueryRewrite.html"):
            html_path = NODE1_TEST_DIR / "1_testQueryRewrite.html"
            raw = html_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        self._send_json(404, {"error": "Không tìm thấy đường dẫn"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        tester = _load_node1_tester()

        try:
            # Endpoint chạy thử Node 1 qua LangGraph StateGraph thật
            if self.path == "/test/1_nodeQueryRewrite":
                use_mock = bool(body.pop("_use_mock", True))
                # Toán tử if/else rút gọn: dùng mock runner khi người dùng tick "Chạy bằng mock"
                runner = _demo_mock_llm_runner if use_mock else None
                result = tester.run_test(custom_input=body, llm_runner=runner)
                # Gắn cờ rõ ràng để không bao giờ nhầm kết quả mock với kết quả AI thật
                result["is_mock"] = use_mock
                self._send_json(200, result)
                return

            # Endpoint kiểm tra nút OK / Hủy truy vấn / sửa trực tiếp List của Node 1
            if self.path == "/test/1_nodeQueryRewrite/review":
                node_module = tester.load_target_node()
                ai_items = body.get("ai_items") or []
                result = node_module.ap_dung_chinh_sua_nguoi_dung(ai_items=ai_items, user_payload=body)
                self._send_json(200, {"status": "PASS", "review_result": result})
                return

            self._send_json(404, {"error": "Không tìm thấy endpoint test"})
        except Exception as err:
            self._send_json(400, {"status": "FAIL", "error": str(err)})


if __name__ == "__main__":
    # Mặc định bind 127.0.0.1 khi chạy local; bên trong Docker đặt TEST_SERVER_HOST=0.0.0.0
    host = os.getenv("TEST_SERVER_HOST", "127.0.0.1")
    port = int(os.getenv("TEST_SERVER_PORT", "8010"))
    server = HTTPServer((host, port), TestRequestHandler)
    print(f"Test server đang chạy tại http://{host}:{port}/ (Ctrl+C để dừng)")
    server.serve_forever()
