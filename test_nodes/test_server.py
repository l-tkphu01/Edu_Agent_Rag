"""Server HTTP test cục bộ (127.0.0.1:8010) tách riêng hoàn toàn khỏi backend chính.

Hỗ trợ xử lý đồng thời (ThreadingHTTPServer) để UI React có thể gọi endpoint
/test/1_nodeQueryRewrite/cancel nhằm ngắt ngay truy vấn đang chờ và không lưu dữ liệu.

Chạy:
    python test_nodes/test_server.py
Sau đó mở:
    http://127.0.0.1:8010/
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import importlib.util
import json
import os
import queue
import sys
import threading

TEST_DIR = Path(__file__).resolve().parent
NODE1_TEST_DIR = TEST_DIR / "1_testQueryRewrite"
sys.path.append(str(TEST_DIR))

# Lưu tạm cờ hủy (request_id -> threading.Event) chỉ trong RAM, xóa ngay khi request kết thúc
_CANCEL_LOCK = threading.Lock()
_ACTIVE_REQUESTS: dict[str, threading.Event] = {}


def _load_node1_tester():
    """Nạp class QueryRewriteNodeTester từ file test của Node 1."""
    test_py = NODE1_TEST_DIR / "1_testQueryRewrite.py"
    spec = importlib.util.spec_from_file_location("node1_tester_mod", test_py)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.QueryRewriteNodeTester()


def _demo_mock_llm_runner(role, cfg, messages, max_tokens):
    """Mock LLM trả về câu hỏi giữ đủ ngữ cảnh (không dùng tag) để test HTML khi chưa có API key."""
    human_text = messages[-1][1]
    query_text = human_text.replace("<user_query>", "").replace("</user_query>", "").strip()
    payload = {
        "context_anchor": query_text,
        "items": [
            {"text": f"Quy định áp dụng cho: {query_text}"},
            {"text": f"Điều kiện và trường hợp liên quan đến: {query_text}"},
        ],
    }
    return {
        "content": json.dumps(payload, ensure_ascii=False),
        "response_metadata": {"finish_reason": "stop"},
    }


def _dang_ky_request(request_id: str) -> threading.Event:
    """Đăng ký một Event hủy cho request đang chạy."""
    event = threading.Event()
    if request_id:
        with _CANCEL_LOCK:
            _ACTIVE_REQUESTS[request_id] = event
    return event


def _huy_request(request_id: str) -> bool:
    """Bật cờ hủy để ngắt ngay request đang xử lý (không lưu kết quả)."""
    if not request_id:
        return False
    with _CANCEL_LOCK:
        event = _ACTIVE_REQUESTS.get(request_id)
        if event is None:
            return False
        event.set()
        return True


def _xoa_request(request_id: str, event: threading.Event) -> None:
    """Dọn sạch Event khỏi bộ nhớ ngay khi request hoàn tất hoặc bị hủy."""
    if not request_id:
        return
    with _CANCEL_LOCK:
        if _ACTIVE_REQUESTS.get(request_id) is event:
            _ACTIVE_REQUESTS.pop(request_id, None)


def _chay_co_the_huy(fn, cancel_event: threading.Event):
    """Chạy Node 1 trên daemon thread và dừng chờ ngay khi cancel_event được kích hoạt."""
    hop: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            hop.put((True, fn()))
        except BaseException as err:
            hop.put((False, err))

    threading.Thread(target=_worker, daemon=True).start()
    while True:
        # Kiểm tra cờ hủy mỗi 50ms để phản hồi nút Tạm dừng tức thì
        if cancel_event.is_set():
            return (True, None)
        try:
            thanh_cong, du_lieu = hop.get(timeout=0.05)
            if thanh_cong:
                return (False, du_lieu)
            raise du_lieu
        except queue.Empty:
            continue


class TestRequestHandler(BaseHTTPRequestHandler):
    """Xử lý các endpoint kiểm thử Node 1 (hỗ trợ CORS và hủy request đang chạy)."""

    def _send_json(self, code: int, data: dict) -> None:
        try:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            # Client đã chủ động ngắt kết nối (AbortController) — bỏ qua im lặng, không lưu gì
            pass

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

        if self.path == "/health":
            self._send_json(200, {"status": "ok"})
            return

        self._send_json(404, {"error": "Không tìm thấy đường dẫn"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")

        try:
            # Endpoint hủy ngay request Node 1 đang chạy (không lưu lại bất kỳ dữ liệu nào)
            if self.path == "/test/1_nodeQueryRewrite/cancel":
                request_id = str(body.get("request_id") or "").strip()
                cancelled = _huy_request(request_id)
                self._send_json(200, {"status": "cancelled" if cancelled else "not_found", "request_id": request_id})
                return

            tester = _load_node1_tester()

            # Endpoint chạy thử Node 1 qua LangGraph StateGraph thật (có hỗ trợ hủy qua request_id)
            if self.path == "/test/1_nodeQueryRewrite":
                use_mock = bool(body.pop("_use_mock", True))
                request_id = str(body.pop("request_id", "") or "").strip()
                # Toán tử if/else rút gọn: dùng mock runner khi người dùng chọn mock
                runner = _demo_mock_llm_runner if use_mock else None
                cancel_event = _dang_ky_request(request_id)
                try:
                    da_huy, result = _chay_co_the_huy(
                        lambda: tester.run_test(custom_input=body, llm_runner=runner),
                        cancel_event,
                    )
                finally:
                    _xoa_request(request_id, cancel_event)

                if da_huy:
                    self._send_json(200, {"status": "CANCELLED", "saved": False, "request_id": request_id})
                    return

                # Gắn cờ rõ ràng để không bao giờ nhầm kết quả mock với kết quả AI thật
                result["is_mock"] = use_mock
                self._send_json(200, result)
                return

            # Endpoint kiểm tra nút OK / Hủy truy vấn / thêm sửa xóa List của Node 1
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
    server = ThreadingHTTPServer((host, port), TestRequestHandler)
    print(f"Test server (đa luồng, hỗ trợ /cancel) đang chạy tại http://{host}:{port}/ (Ctrl+C để dừng)")
    server.serve_forever()
