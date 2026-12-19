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
UPDATE_CHUNK_TEST_DIR = TEST_DIR / "test_agent_update_chunk"
sys.path.append(str(TEST_DIR))

# Lưu tạm cờ hủy (request_id -> threading.Event) chỉ trong RAM, xóa ngay khi request kết thúc
_CANCEL_LOCK = threading.Lock()
_ACTIVE_REQUESTS: dict[str, threading.Event] = {}

# Lưu các phiên LangGraph interrupt() đang chờ Human duyệt cho form test_agent_update_chunk (chỉ trong RAM)
_UPDATE_SESSIONS_LOCK = threading.Lock()
_UPDATE_SESSIONS: dict[str, dict] = {}
_UPDATE_TESTER_CACHE = None


def _load_update_chunk_tester():
    """Nạp và cache AgentUpdateChunkTester (đọc sẵn 77 văn bản vào RAM một lần)."""
    global _UPDATE_TESTER_CACHE
    if _UPDATE_TESTER_CACHE is not None:
        return _UPDATE_TESTER_CACHE
    test_py = UPDATE_CHUNK_TEST_DIR / "test_agent_update_chunk.py"
    spec = importlib.util.spec_from_file_location("update_chunk_tester_mod", test_py)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _UPDATE_TESTER_CACHE = module.AgentUpdateChunkTester()
    return _UPDATE_TESTER_CACHE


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

        # Phục vụ trực tiếp form HTML kiểm duyệt hàng loạt của agent_update_chunk (Mock RAM)
        if self.path in ("/agent_update_chunk", "/test_agent_update_chunk.html"):
            html_path = UPDATE_CHUNK_TEST_DIR / "test_agent_update_chunk.html"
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

            # --- Các endpoint kiểm thử agent_update_chunk (100% Mock RAM, KHÔNG ghi Qdrant thật) ---
            if self.path == "/test/agent_update_chunk/start":
                import time as _time
                import uuid as _uuid
                from langgraph.checkpoint.memory import MemorySaver

                upd_tester = _load_update_chunk_tester()
                node_mod = upd_tester.load_target_node()
                scenario = str(body.get("scenario") or "TC03_99_2026_COMBO")
                store, input_state, _ = upd_tester.build_scenario(scenario)
                if body.get("today_iso"):
                    input_state["today_iso"] = str(body["today_iso"]).strip()

                session_id = f"sess-{_uuid.uuid4().hex[:8]}"  # Lấy 8 ký tự hex đầu làm mã phiên gọn
                app = node_mod.build_update_chunk_graph(store=store, checkpointer=MemorySaver(), enable_interrupt=True)
                cfg_thread = {"configurable": {"thread_id": session_id}}

                t0 = _time.perf_counter()
                paused = app.invoke(input_state, config=cfg_thread)
                elapsed_ms = float(f"{(_time.perf_counter() - t0) * 1000:.1f}")
                intr = (paused.get("__interrupt__") or [None])[0]
                if intr is None:
                    self._send_json(500, {"status": "FAIL", "error": "Graph không dừng tại interrupt()."})
                    return

                with _UPDATE_SESSIONS_LOCK:
                    _UPDATE_SESSIONS[session_id] = {"app": app, "store": store, "cfg": cfg_thread}

                self._send_json(
                    200,
                    {
                        "status": "PAUSED_FOR_REVIEW",
                        "session_id": session_id,
                        "elapsed_ms": elapsed_ms,
                        "is_mock_store": True,
                        "review_batch": intr.value["review_batch"],
                        "validation_errors": intr.value["validation_errors"],
                        "tool_call_history": store.call_history,
                        "audit_logs": paused.get("audit_logs", []),
                    },
                )
                return

            if self.path == "/test/agent_update_chunk/resume":
                from langgraph.types import Command

                session_id = str(body.get("session_id") or "")
                with _UPDATE_SESSIONS_LOCK:
                    sess = _UPDATE_SESSIONS.get(session_id)
                if sess is None:
                    self._send_json(404, {"status": "FAIL", "error": f"Không tìm thấy phiên review: {session_id}"})
                    return

                res = sess["app"].invoke(Command(resume=body), config=sess["cfg"])
                self._send_json(
                    200,
                    {
                        "status": "DONE",
                        "approval_status": res.get("approval_status"),
                        "applied_summary": res.get("applied_summary"),
                        "audit_logs": res.get("audit_logs", []),
                        "mock_store_counts": {
                            "parents": len(sess["store"].parents),
                            "semantics": len(sess["store"].semantics),
                            "pending_expiries": len(sess["store"].memory_pending_expiries),
                        },
                    },
                )
                return

            if self.path == "/test/agent_update_chunk/rollback":
                from agent_update_chunk.qdrant_applier import rollback_batch

                session_id = str(body.get("session_id") or "")
                batch_id = str(body.get("batch_id") or "")
                with _UPDATE_SESSIONS_LOCK:
                    sess = _UPDATE_SESSIONS.get(session_id)
                if sess is None:
                    self._send_json(404, {"status": "FAIL", "error": f"Không tìm thấy phiên review: {session_id}"})
                    return

                rb_report = rollback_batch(batch_id=batch_id, store=sess["store"])
                self._send_json(200, {"status": "ROLLED_BACK", "rollback_report": rb_report})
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
