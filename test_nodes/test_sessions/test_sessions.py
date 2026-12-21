"""Kiểm thử cô lập phiên LangGraph, tự động xóa 30 ngày, chế độ Khách vs Supabase Postgres.

Chạy:
    python test_nodes/test_sessions/test_sessions.py
"""

import os

# Giới hạn luồng OpenBLAS tránh lỗi cấp phát bộ nhớ trên Windows
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from pathlib import Path
from typing import Any
from unittest import mock
import http.server
import json
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "agent_node"))
sys.path.insert(0, str(PROJECT_ROOT / "admin_api"))

import edu_rag_pipeline as rag_pipeline
from session_store import SessionStore, SupabaseAuthClient, sanitize_thread_id


def test_tc01_sanitize_thread_id() -> None:
    """TC-01: thread_id luôn an toàn và <= 255 ký tự (đúng yêu cầu LangGraph PostgresSaver)."""
    short_id = sanitize_thread_id("u_abc/123?x=1")
    assert "/" not in short_id and "?" not in short_id
    long_raw = "session-" + ("a" * 400)
    safe_long = sanitize_thread_id(long_raw)
    assert len(safe_long) <= 255
    assert safe_long == sanitize_thread_id(long_raw)
    assert safe_long != sanitize_thread_id(long_raw + "b")


def test_tc02_shared_graph_isolated_sessions() -> None:
    """TC-02: Mọi phiên chạy CHUNG 1 graph compile sẵn nhưng context tách biệt tuyệt đối theo thread_id."""
    seen_ctx: dict[str, list[str]] = {"sess-A": [], "sess-B": []}

    def _n1_mock(role, cfg, messages, max_tokens):
        """Giả lập Node 1 giữ nhãn CHO-A/CHO-B và ghi nhận thẻ <conversation_context>."""
        human = messages[1][1]
        if "CHO-A" in human:
            seen_ctx["sess-A"].append(human)
            q_out = "CHO-A: Sinh viên sư phạm?"
        else:
            seen_ctx["sess-B"].append(human)
            q_out = "CHO-B: Sinh viên sư phạm?"
        return {
            "content": json.dumps({"context_anchor": "test", "items": [{"text": q_out}]}, ensure_ascii=False),
            "response_metadata": {"finish_reason": "stop"},
        }

    def _n2_mock(role, cfg, messages, max_tokens):
        """Giả lập Node 2."""
        return {"content": json.dumps({"status": "ok", "q_policy": "Chính sách SV sư phạm"}), "response_metadata": {"finish_reason": "stop"}}

    def _n6_mock(role, cfg, messages, max_tokens):
        """Giả lập Node 6 Main và Verifier."""
        if "bạn là **agent kiểm duyệt trích dẫn pháp luật việt nam**" in messages[0][1].lower():
            return {"content": json.dumps({"verdict": "pass", "cleaned_answer_text": "", "issues": [], "rewrite_instruction": "", "unsupported_claims": []}), "response_metadata": {"finish_reason": "stop"}}
        return {
            "content": json.dumps(
                {
                    "answer_status": "sufficient",
                    "answer_text": "Sinh viên sư phạm được hỗ trợ học phí theo Điều 85.",
                    "citations": [{"chunk_id": "d85-parent", "quote_snippet": "Học sinh, sinh viên sư phạm được hỗ trợ học phí."}],
                    "missing_info_note": "",
                },
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    def _n10a_mock(role, cfg, messages, max_tokens):
        """Giả lập Node 10a sinh bản tóm tắt riêng theo từng phiên."""
        human = messages[1][1]
        # Toán tử if/else gắn nhãn phân biệt phiên A hay B
        tag = "CTX-RIENG-A" if "CHO-A" in human else "CTX-RIENG-B"
        return {"content": json.dumps({"conversation_summary": tag}), "response_metadata": {"finish_reason": "stop"}}

    class _MockPoint:
        """Điểm dữ liệu Qdrant giả lập."""

        def __init__(self, idx: int):
            """Khởi tạo 1 trong 7 Parent giả lập có vector đơn vị 1024 chiều."""
            self.id = f"p-{idx}"
            self.score = 1.0 - idx * 0.05
            # List comprehension tạo vector đơn vị 1024 chiều chuẩn BGE-M3
            self.vector = {"dense": [1.0 if j == idx else 0.0 for j in range(1024)]}
            self.payload = {
                # Toán tử if/else gán Điều 85 cho mục đầu và điều phụ cho các mục còn lại
                "chunk_id": "d85-parent" if idx == 0 else f"d{idx}-parent",
                "original_law_name": "Luật Giáo dục (72/VBHN-VPQH)",
                # Toán tử if/else gán Điều 85 cho mục đầu và số điều phụ cho các mục sau
                "law_clause_title": f"Điều {85 if idx == 0 else idx}",
                "status": "active",
                "issue_date": "2019-06-14",
                "public_source_path": "/public/laws/test.pdf",
                "source_url": "https://vbpl.vn",
                "updated_at": "2026-01-01",
                "law_references": [],
                "replaced_by_chunk_id": None,
                "char_start": 0,
                "content_sha256": f"sha-{idx}",
                # Toán tử if/else đặt văn bản Điều 85 cho mục đầu và văn bản phụ cho các mục sau
                "text": "Học sinh, sinh viên sư phạm được hỗ trợ học phí." if idx == 0 else f"Quy định bổ trợ {idx}.",
            }

    class _MockQdrant:
        """Mock Qdrant cung cấp đủ 7 Parent cho Node 3."""

        def _ds(self):
            """Trả danh sách 7 Parent giả lập."""
            # List comprehension sinh 7 điểm giả lập
            return [_MockPoint(i) for i in range(7)]

        def query_points(self, **kwargs):
            """Trả về 7 điểm giả lập."""
            return type("Resp", (), {"points": self._ds()})()

        def retrieve(self, **kwargs):
            """Tra cứu theo id."""
            # Dict comprehension lập bảng tra nhanh id -> điểm
            mp = {pt.id: pt for pt in self._ds()}
            # List comprehension trả đúng điểm khớp hoặc điểm đầu tiên
            return [mp.get(i, self._ds()[0]) for i in (kwargs.get("ids") or [])]

        def scroll(self, **kwargs):
            """Trả danh sách 7 điểm cho bước Cosine."""
            return (self._ds(), None)

        def close(self) -> None:
            """Không cần đóng tài nguyên."""
            return None

    def _embed(texts, cfg):
        """Trả vector 1024 chiều giả lập."""
        # List comprehension tạo vector đơn vị 1024 chiều cho mỗi chuỗi đầu vào
        return [[1.0 if j == 0 else 0.0 for j in range(1024)] for _ in texts]

    shared_app = rag_pipeline.build_edu_rag_graph(
        node1_llm_runner=_n1_mock,
        node2_llm_runner=_n2_mock,
        node3_qdrant_client=_MockQdrant(),
        node3_embed_fn=_embed,
        node6_llm_runner=_n6_mock,
        node10a_llm_runner=_n10a_mock,
    )

    # Cùng 1 object graph `shared_app`, nhưng 2 thread_id khác nhau hoàn toàn
    st_a1 = rag_pipeline.chay_luot_hoi(shared_app, "CHO-A luot 1", thread_id="sess-A")
    st_b1 = rag_pipeline.chay_luot_hoi(shared_app, "CHO-B luot 1", thread_id="sess-B")
    assert st_a1["conversation_summary"] == "CTX-RIENG-A", f"A1={st_a1.get('conversation_summary')!r} meta={st_a1.get('conversation_summary_meta')}"
    assert st_b1["conversation_summary"] == "CTX-RIENG-B", f"B1={st_b1.get('conversation_summary')!r} meta={st_b1.get('conversation_summary_meta')}"

    rag_pipeline.chay_luot_hoi(shared_app, "CHO-A luot 2", thread_id="sess-A")
    rag_pipeline.chay_luot_hoi(shared_app, "CHO-B luot 2", thread_id="sess-B")

    # Phiên A lượt 2 chỉ thấy CTX-RIENG-A (không rò CTX-RIENG-B); Phiên B lượt 2 chỉ thấy CTX-RIENG-B
    assert "CTX-RIENG-A" in seen_ctx["sess-A"][1] and "CTX-RIENG-B" not in seen_ctx["sess-A"][1]
    assert "CTX-RIENG-B" in seen_ctx["sess-B"][1] and "CTX-RIENG-A" not in seen_ctx["sess-B"][1]
    # Lượt 1 của cả 2 phiên đều có context sạch hoàn toàn
    assert "<conversation_context>" not in seen_ctx["sess-A"][0]
    assert "<conversation_context>" not in seen_ctx["sess-B"][0]


def test_tc03_ttl_30_days_and_user_isolation() -> None:
    """TC-03: Tự động xóa phiên quá 30 ngày không hoạt động và cô lập tuyệt đối theo user_id."""
    with tempfile.TemporaryDirectory() as tmp:
        db_file = Path(tmp) / "sessions.sqlite3"
        # Tắt tạm biến SUPABASE_DB_URL để TC-03 kiểm chứng trên SQLite cục bộ, không đụng DB thật
        with mock.patch.dict(os.environ, {"SUPABASE_DB_URL": "", "DATABASE_URL": ""}, clear=False):
            store = SessionStore(db_url="", sqlite_path=db_file, ttl_days=30)
        assert store.ttl_days == 30
        assert store.status_info()["retention_days"] == 30

        # Lưu 2 phiên cho user-A và 1 phiên cho user-B
        store.upsert_session("s-old", "user-A", {"title": "Phiên cũ 31 ngày", "conversation_summary": "OLD"})
        store.upsert_session("s-keep", "user-A", {"title": "Phiên 29 ngày", "conversation_summary": "KEEP"})
        store.upsert_session("s-other", "user-B", {"title": "Phiên user B", "conversation_summary": "B-SECRET"})

        # Tua lùi updated_ts: s-old = 31 ngày trước, s-keep = 29 ngày trước (đóng handle ngay sau khi ghi)
        now_ts = time.time()
        conn = sqlite3.connect(str(db_file))
        try:
            conn.execute("UPDATE chat_sessions SET updated_ts = ? WHERE session_id = ?", (now_ts - 31 * 86400, "s-old"))
            conn.execute("UPDATE chat_sessions SET updated_ts = ? WHERE session_id = ?", (now_ts - 29 * 86400, "s-keep"))
            conn.commit()
        finally:
            conn.close()

        deleted_count = store.cleanup_expired_sessions(force=True)
        assert deleted_count == 1, f"Phải xóa đúng 1 phiên quá 30 ngày, thực tế={deleted_count}"

        list_a = store.list_sessions("user-A")
        # List comprehension lấy danh sách id phiên còn sống của user-A
        ids_a = [item["id"] for item in list_a]
        assert ids_a == ["s-keep"], ids_a
        assert store.get_context("s-other", user_id="user-A")["conversation_summary"] == ""
        assert store.delete_session("s-other", user_id="user-A") is False
        assert store.get_context("s-other", user_id="user-B")["conversation_summary"] == "B-SECRET"


def test_tc04_http_guest_no_db_write_and_auth_401() -> None:
    """TC-04: Khách (is_guest=True) không ghi vào DB server; endpoint /sessions chặn 401 khi chưa đăng nhập."""
    import server as srv

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), srv.EduRagRequestHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def _req(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        """Gửi request HTTP JSON tới server thử nghiệm."""
        data = json.dumps(body).encode("utf-8") if body is not None else None  # Toán tử if/else chỉ mã hóa khi có body
        req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return (resp.status, json.loads(resp.read().decode("utf-8")))
        except urllib.error.HTTPError as err:
            return (err.code, json.loads(err.read().decode("utf-8")))

    try:
        # 1. Storage status báo đúng 30 ngày
        c_st, d_st = _req("GET", "/api/chat/storage-status")
        assert c_st == 200 and d_st["retention_days"] == 30, d_st

        # 2. Chưa đăng nhập gọi /api/sessions phải bị 401
        c_l, _ = _req("GET", "/api/sessions")
        c_p, _ = _req("PUT", "/api/sessions/abc", {"title": "x"})
        c_d, _ = _req("DELETE", "/api/sessions/abc")
        assert (c_l, c_p, c_d) == (401, 401, 401), (c_l, c_p, c_d)

        # 3. Khách (is_guest=True) truyền guest_conversation_summary -> dùng được nhưng KHÔNG lưu xuống server DB
        guest_sid = f"guest-zero-db-{int(time.time())}"
        c_g1, d_g1 = _req(
            "POST",
            "/api/chat/rewrite",
            {
                "session_id": guest_sid,
                "user_query": "Vậy sau 02 năm?",
                "is_guest": True,
                "guest_conversation_summary": "Đã hỏi về sinh viên sư phạm.",
                "_use_mock": True,
            },
        )
        assert c_g1 == 200 and d_g1["is_guest"] is True
        assert d_g1["output"]["node1_meta"]["conversation_summary_used"] is True

        c_g2, d_g2 = _req(
            "POST",
            "/api/chat/execute",
            {
                "session_id": guest_sid,
                "user_query": "Sinh viên sư phạm?",
                "ai_items": [{"id": "q1", "text": "Sinh viên sư phạm?"}],
                "items": [{"id": "q1", "text": "Sinh viên sư phạm?"}],
                "is_guest": True,
                "_use_mock": True,
            },
        )
        assert c_g2 == 200 and d_g2["storage_backend"] == "local_storage_guest", d_g2
        # Đảm bảo tuyệt đối 0 dòng của guest_sid lọt vào DB server
        assert srv._SESSION_STORE.get_context(guest_sid, user_id="__local__")["conversation_summary"] == ""
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_tc05_supabase_guard_and_sql_file() -> None:
    """TC-05: SupabaseAuthClient chặn URL không an toàn, báo lỗi thiếu .env, kiểm tra file migration SQL & PostgresSaver."""
    from langgraph.checkpoint.postgres import PostgresSaver  # noqa: F401 — xác nhận đã cài đặt chính thức

    raised_url = False
    try:
        SupabaseAuthClient(supabase_url="http://evil.example.com", anon_key="dummy")
    except ValueError:
        raised_url = True
    assert raised_url, "Phải chặn SUPABASE_URL dùng http:// không phải localhost"

    client_unconf = SupabaseAuthClient(supabase_url="", anon_key="")
    if not client_unconf.configured:
        raised_cfg = False
        try:
            client_unconf.login("a@b.com", "123456")
        except RuntimeError:
            raised_cfg = True
        assert raised_cfg

    sql_path = PROJECT_ROOT / "admin_api" / "migrations" / "001_supabase_chat_sessions.sql"
    sql_txt = sql_path.read_text(encoding="utf-8")
    assert "cleanup_inactive_chat_sessions" in sql_txt
    assert "checkpoint_writes" in sql_txt
    assert "ENABLE ROW LEVEL SECURITY" in sql_txt
    assert "30" in sql_txt


def main() -> int:
    """Điểm vào CLI chạy toàn bộ test cô lập phiên & Supabase TTL 30 ngày."""
    cases = [
        ("TC-01", "sanitize_thread_id <= 255 ký tự (PostgresSaver)", test_tc01_sanitize_thread_id),
        ("TC-02", "Shared LangGraph graph cô lập context theo thread_id", test_tc02_shared_graph_isolated_sessions),
        ("TC-03", "Tự động xóa phiên quá 30 ngày & cô lập theo user_id", test_tc03_ttl_30_days_and_user_isolation),
        ("TC-04", "HTTP Guest không ghi DB server & /sessions chặn 401", test_tc04_http_guest_no_db_write_and_auth_401),
        ("TC-05", "SupabaseAuthClient guard + migration SQL + PostgresSaver", test_tc05_supabase_guard_and_sql_file),
    ]
    failed = 0
    for code, desc, fn in cases:
        try:
            fn()
            print(f"[PASS] {code} — {desc}")
        except Exception as err:
            failed += 1
            print(f"[FAIL] {code} — {desc}: {err}")
    print(f"\nTổng kết: {len(cases) - failed}/{len(cases)} PASS")
    # Toán tử if/else trả mã thoát 0 nếu toàn bộ test PASS
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
