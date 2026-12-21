"""Bộ kiểm thử hồi quy và kịch bản biên mở rộng cho Auth OTP, SessionStore và HTTP Server.

Bao phủ 14 kịch bản:
- TC-01..TC-04: Đồng nhất khóa u_<uid>_<sid>, xóa sạch không rò dòng ghost, cô lập khi trùng id, chặn fake 200 OK.
- TC-05..TC-07: Ký tự lạ/ID > 300 ký tự, JSON hỏng/mảng/UTF-8/Content-Length âm đều trả 400, kiểm tra 401.
- TC-08..TC-11: Hội thoại đa lượt 2 user trùng id, token hết hạn 30 ngày, race condition OTP, rollback khi SMTP lỗi.
- TC-12..TC-14: Thiếu SMTP trả 503, path traversal 403, rate limit 429, CORS OPTIONS 204, static / và /admin.

Chạy:
    python test_nodes/test_auth_otp/test_regression_edge_cases.py
"""

import os

# Giới hạn luồng OpenBLAS tránh lỗi cấp phát bộ nhớ trên Windows
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from pathlib import Path
from typing import Any
from unittest import mock
import http.client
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

import server as srv
from auth_service import AuthService, SmtpMailer
from session_store import SessionStore, make_user_thread_id, strip_user_thread_prefix


class _TestEnv:
    """Bối cảnh server HTTP + SQLite tạm thời cô lập cho từng nhóm kịch bản kiểm thử."""

    def __init__(self, tmp_dir: str) -> None:
        """Khởi tạo SessionStore, AuthService giả lập mailer và ThreadingHTTPServer cổng ngẫu nhiên."""
        self.sent: list[tuple[str, str]] = []
        self.db_file = Path(tmp_dir) / "regression.sqlite3"
        # Cô lập bộ test hồi quy trên SQLite tạm để không ghi dữ liệu thử vào Supabase thật
        with mock.patch.dict(os.environ, {"SUPABASE_DB_URL": "", "DATABASE_URL": ""}, clear=False):
            self.store = SessionStore(db_url="", sqlite_path=self.db_file, ttl_days=30)

        def _mailer(email: str, full_name: str, otp_code: str, purpose: str) -> None:
            """Ghi lại mã OTP vừa gửi để kiểm thử xác thực."""
            self.sent.append((email, otp_code))

        self.auth = AuthService(session_store=self.store, mailer_fn=_mailer, otp_secret="reg-secret")
        self._old_store = srv._SESSION_STORE
        self._old_auth = srv._AUTH_SERVICE
        srv._SESSION_STORE = self.store
        srv._AUTH_SERVICE = self.auth
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), srv.EduRagRequestHandler)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        """Tắt server thử nghiệm và khôi phục store/auth ban đầu."""
        self.httpd.shutdown()
        self.httpd.server_close()
        srv._SESSION_STORE = self._old_store
        srv._AUTH_SERVICE = self._old_auth

    def req(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        token: str = "",
        raw_bytes: bytes | None = None,
    ) -> tuple[int, str]:
        """Gửi HTTP request JSON hoặc bytes thô và trả về cặp (status_code, body_text)."""
        headers = {"Content-Type": "application/json"}
        # Đính kèm Bearer token khi test endpoint cần xác thực
        if token:
            headers["Authorization"] = f"Bearer {token}"
        # Toán tử if/else ưu tiên raw_bytes để test body lỗi UTF-8 hoặc JSON hỏng
        data = raw_bytes if raw_bytes is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        # Bắt HTTPError để kiểm chứng đúng mã trạng thái 400/401/403/429/503
        try:
            with urllib.request.urlopen(request, timeout=15) as resp:
                return (resp.status, resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return (err.code, err.read().decode("utf-8"))

    def register_and_login(self, full_name: str, username: str, email: str, password: str) -> str:
        """Tiện ích đăng ký và xác thực OTP để lấy access_token thật."""
        c1, b1 = self.req(
            "POST",
            "/api/auth/register",
            {"full_name": full_name, "username": username, "email": email, "password": password},
        )
        assert c1 == 200, f"Register fail: {c1} {b1}"
        otp = self.sent[-1][1]
        c2, b2 = self.req("POST", "/api/auth/verify-otp", {"email": email, "otp_code": otp})
        assert c2 == 200, f"Verify fail: {c2} {b2}"
        return json.loads(b2)["access_token"]


def _chay_tat_ca() -> int:
    """Thực thi tuần tự 14 kịch bản hồi quy và biên mở rộng."""
    passed = 0
    failed = 0

    def _run(code: str, title: str, fn) -> None:
        """Chạy 1 ca kiểm thử, in kết quả PASS/FAIL và cộng bộ đếm."""
        nonlocal passed, failed
        # Bắt mọi ngoại lệ để vẫn chạy hết các ca còn lại trong bộ test
        try:
            fn()
            passed += 1
            print(f"[PASS] {code} — {title}")
        except Exception as err:
            failed += 1
            print(f"[FAIL] {code} — {title}: {err}")

    with tempfile.TemporaryDirectory() as tmp:
        env = _TestEnv(tmp)
        # Luôn đóng HTTP server tạm khi thoát khối dù có lỗi
        try:
            tok_a = env.register_and_login("Nguyễn Văn A", "usera", "a@t.vn", "Password1")
            tok_b = env.register_and_login("Trần Thị B", "userb", "b@t.vn", "Password2")

            def tc01() -> None:
                """TC-01: /chat/execute + PUT /sessions gộp đúng 1 dòng duy nhất và giữ summary."""
                c_ex, b_ex = env.req(
                    "POST",
                    "/api/chat/execute",
                    {
                        "session_id": "s-unified",
                        "user_query": "Sinh viên sư phạm?",
                        "ai_items": [{"id": "q1", "text": "Sinh viên sư phạm?"}],
                        "items": [{"id": "q1", "text": "Sinh viên sư phạm?"}],
                        "is_guest": False,
                        "_use_mock": True,
                    },
                    token=tok_a,
                )
                assert c_ex == 200, b_ex
                c_put, _ = env.req(
                    "PUT",
                    "/api/sessions/s-unified",
                    {"title": "Học phí sư phạm", "messages": [{"id": "m1", "text": "hi"}]},
                    token=tok_a,
                )
                assert c_put == 200
                rows = json.loads(env.req("GET", "/api/sessions", token=tok_a)[1])["items"]
                assert len(rows) == 1, f"Kỳ vọng đúng 1 dòng, thực tế={len(rows)} ({rows})"
                assert rows[0]["id"] == "s-unified" and rows[0]["title"] == "Học phí sư phạm"
                assert rows[0]["conversationSummary"] != "", "PUT không gửi summary phải giữ nguyên bản tóm tắt backend"

            def tc02() -> None:
                """TC-02: DELETE /sessions xóa sạch dòng duy nhất và làm mới context lượt hỏi kế."""
                c_del, b_del = env.req("DELETE", "/api/sessions/s-unified", token=tok_a)
                assert c_del == 200 and json.loads(b_del)["deleted"] is True
                rows = json.loads(env.req("GET", "/api/sessions", token=tok_a)[1])["items"]
                assert len(rows) == 0, f"Vẫn còn dòng ghost sau khi xóa: {rows}"
                c_rw, b_rw = env.req(
                    "POST",
                    "/api/chat/rewrite",
                    {"session_id": "s-unified", "user_query": "Hỏi lại?", "is_guest": False, "_use_mock": True},
                    token=tok_a,
                )
                assert c_rw == 200
                assert json.loads(b_rw)["output"]["node1_meta"]["conversation_summary_used"] is False

            def tc03() -> None:
                """TC-03: 2 người dùng trùng session_id='s-col' vẫn cô lập tuyệt đối cả PUT/GET/DELETE."""
                env.req("PUT", "/api/sessions/s-col", {"title": "Phiên A"}, token=tok_a)
                c_b, _ = env.req("PUT", "/api/sessions/s-col", {"title": "Phiên B"}, token=tok_b)
                assert c_b == 200
                la = json.loads(env.req("GET", "/api/sessions", token=tok_a)[1])["items"]
                lb = json.loads(env.req("GET", "/api/sessions", token=tok_b)[1])["items"]
                assert len(la) == 1 and la[0]["title"] == "Phiên A" and la[0]["id"] == "s-col"
                assert len(lb) == 1 and lb[0]["title"] == "Phiên B" and lb[0]["id"] == "s-col"
                env.req("DELETE", "/api/sessions/s-col", token=tok_b)
                la2 = json.loads(env.req("GET", "/api/sessions", token=tok_a)[1])["items"]
                assert len(la2) == 1 and la2[0]["title"] == "Phiên A"

            def tc04() -> None:
                """TC-04: Ghi đè trực tiếp khóa chính khác user trên SessionStore phải raise PermissionError."""
                env.store.upsert_session("raw-pk-1", "owner-A", {"title": "Gốc A"})
                raised = False
                # Xác nhận SessionStore không còn trả thành công giả khi xung đột owner
                try:
                    env.store.upsert_session("raw-pk-1", "owner-B", {"title": "Giả mạo B"})
                except PermissionError:
                    raised = True
                assert raised is True, "Phải raise PermissionError khi user B ghi đè phiên raw-pk-1 của user A"

            def tc05() -> None:
                """TC-05: make_user_thread_id & strip_user_thread_prefix xử lý ký tự lạ và ID > 300 ký tự."""
                tid = make_user_thread_id("u/1", "s?a#b")
                assert "/" not in tid and "?" not in tid and "#" not in tid
                assert strip_user_thread_prefix("u/1", tid) == "s_a_b"
                long_tid = make_user_thread_id("user-123", "x" * 350)
                assert len(long_tid) <= 255 and long_tid == make_user_thread_id("user-123", "x" * 350)

            def tc06() -> None:
                """TC-06: JSON hỏng, mảng JSON, UTF-8 sai và Content-Length âm đều trả HTTP 400 sạch."""
                c1, _ = env.req("POST", "/api/auth/login", raw_bytes=b"{not-json")
                c2, _ = env.req("POST", "/api/auth/register", raw_bytes=b"[1,2,3]")
                c3, _ = env.req("PUT", "/api/sessions/s-col", raw_bytes=b"\xff\xfe", token=tok_a)
                c4, _ = env.req("POST", "/api/sessions", raw_bytes=b'"plain-string"', token=tok_a)
                assert (c1, c2, c3, c4) == (400, 400, 400, 400), (c1, c2, c3, c4)

                # Kiểm tra Content-Length âm qua http.client trực tiếp
                conn = http.client.HTTPConnection("127.0.0.1", env.port, timeout=10)
                # Đóng socket kết nối thử nghiệm trong finally
                try:
                    conn.request("POST", "/api/auth/login", body=b"", headers={"Content-Length": "-5"})
                    resp = conn.getresponse()
                    resp.read()
                    assert resp.status == 400, resp.status
                finally:
                    conn.close()

            def tc07() -> None:
                """TC-07: POST /sessions, PUT thiếu session_id và các API thiếu token trả đúng 200/400/401."""
                c_unauth = env.req("POST", "/api/sessions", {"id": "s-new", "title": "NoAuth"})[0]
                assert c_unauth == 401
                c_empty = env.req("PUT", "/api/sessions/", {"title": "Empty"}, token=tok_a)[0]
                assert c_empty == 400
                c_post, b_post = env.req("POST", "/api/sessions", {"id": "s-post", "title": "Tạo qua POST"}, token=tok_a)
                assert c_post == 200 and json.loads(b_post)["session"]["session_id"] == "s-post"
                env.req("DELETE", "/api/sessions/s-post", token=tok_a)

            def tc08() -> None:
                """TC-08: Hội thoại 2 lượt cho A và B dùng cùng session_id='same-ui' nhưng context cô lập."""
                # Chạy lượt 1 cho từng user với cùng mã phiên giao diện 'same-ui'
                for tok, label in ((tok_a, "A"), (tok_b, "B")):
                    env.req(
                        "POST",
                        "/api/chat/execute",
                        {
                            "session_id": "same-ui",
                            "user_query": f"Câu hỏi {label}",
                            "ai_items": [{"id": "q1", "text": f"Câu hỏi {label}"}],
                            "items": [{"id": "q1", "text": f"Câu hỏi {label}"}],
                            "is_guest": False,
                            "_use_mock": True,
                        },
                        token=tok,
                    )
                rw_a = json.loads(
                    env.req("POST", "/api/chat/rewrite", {"session_id": "same-ui", "user_query": "Hỏi tiếp", "is_guest": False, "_use_mock": True}, token=tok_a)[1]
                )
                rw_b = json.loads(
                    env.req("POST", "/api/chat/rewrite", {"session_id": "same-ui", "user_query": "Hỏi tiếp", "is_guest": False, "_use_mock": True}, token=tok_b)[1]
                )
                assert rw_a["output"]["node1_meta"]["conversation_summary_used"] is True
                assert rw_b["output"]["node1_meta"]["conversation_summary_used"] is True
                assert rw_a["is_guest"] is False and rw_b["is_guest"] is False

            def tc09() -> None:
                """TC-09: Token quá hạn 30 ngày bị từ chối 401 ở /auth/me và /sessions."""
                tok_exp = env.register_and_login("Lê Hết Hạn", "hethan", "exp@t.vn", "Password3")
                conn = sqlite3.connect(str(env.db_file))
                # Tua lùi expires_ts về quá khứ rồi đóng handle SQLite
                try:
                    conn.execute("UPDATE user_auth_sessions SET expires_ts = ?", (time.time() - 60,))
                    conn.commit()
                finally:
                    conn.close()
                assert env.req("GET", "/api/auth/me", token=tok_exp)[0] == 401
                assert env.req("GET", "/api/sessions", token=tok_exp)[0] == 401

            def tc10() -> None:
                """TC-10: Race condition gửi cùng 1 OTP hợp lệ từ 2 luồng -> đúng 1 thắng, 1 thua."""
                env.req("POST", "/api/auth/register", {"full_name": "Song Song", "username": "raceuser", "email": "race@t.vn", "password": "Password4"})
                otp_code = env.sent[-1][1]
                results: list[int] = []
                lock = threading.Lock()

                def _worker() -> None:
                    """Gọi verify-otp đồng thời từ luồng phụ."""
                    code, _ = env.req("POST", "/api/auth/verify-otp", {"email": "race@t.vn", "otp_code": otp_code})
                    with lock:
                        results.append(code)

                t1 = threading.Thread(target=_worker)
                t2 = threading.Thread(target=_worker)
                t1.start()
                t2.start()
                t1.join()
                t2.join()
                assert sorted(results) == [200, 400], f"Kỳ vọng đúng 1 luồng 200 và 1 luồng 400, thực tế={results}"

            def tc11() -> None:
                """TC-11: SMTP lỗi giữa chừng phải xóa OTP mồ côi để thử lại ngay không dính cooldown."""
                old_fn = env.auth.mailer_fn

                def _fail_once(e: str, n: str, c: str, p: str) -> None:
                    """Giả lập lỗi mạng SMTP."""
                    raise RuntimeError("SMTP connection refused")

                env.auth.mailer_fn = _fail_once
                c_fail, _ = env.req("POST", "/api/auth/register", {"full_name": "Lỗi Mail", "username": "mailerr", "email": "err@t.vn", "password": "Password5"})
                assert c_fail == 503
                # Khôi phục mailer thật (mock) -> gọi resend ngay phải thành công (không bị cooldown 60s)
                env.auth.mailer_fn = old_fn
                c_ok, _ = env.req("POST", "/api/auth/resend-otp", {"email": "err@t.vn"})
                assert c_ok == 200, f"Resend sau lỗi SMTP phải không dính cooldown, thực tế={c_ok}"

            def tc12() -> None:
                """TC-12: Thiếu cấu hình SMTP trả 503 và không tạo user rác trong DB."""
                old_fn, old_mailer = env.auth.mailer_fn, env.auth.mailer
                env.auth.mailer_fn = None
                saved_env = (os.environ.get("SMTP_HOST"), os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD"))
                os.environ["SMTP_HOST"] = ""
                os.environ["SMTP_USER"] = ""
                os.environ["SMTP_PASSWORD"] = ""
                env.auth.mailer = SmtpMailer()
                # Khôi phục cấu hình mailer ngay cả khi assert lỗi
                try:
                    c_503, _ = env.req("POST", "/api/auth/register", {"full_name": "No Smtp", "username": "nosmtp2", "email": "no2@t.vn", "password": "Password6"})
                    assert c_503 == 503
                    conn = sqlite3.connect(str(env.db_file))
                    # Đóng handle SQLite sau khi kiểm tra số dòng
                    try:
                        cnt = conn.execute("SELECT COUNT(*) FROM app_users WHERE email='no2@t.vn'").fetchone()[0]
                    finally:
                        conn.close()
                    assert cnt == 0
                finally:
                    env.auth.mailer_fn, env.auth.mailer = old_fn, old_mailer
                    # Khôi phục lần lượt 3 biến môi trường SMTP về giá trị ban đầu
                    for k, v in zip(("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"), saved_env):
                        # Toán tử if/else khôi phục hoặc xóa biến môi trường ban đầu
                        os.environ[k] = v if v is not None else ""

            def tc13() -> None:
                """TC-13: Bảo mật path traversal 403, OTP sai định dạng 400, OPTIONS 204, rate limit 429."""
                assert env.req("GET", "/public/laws/../../.env")[0] == 403
                # Thử các định dạng OTP sai chuẩn (thiếu số, chứa chữ, dư số, rỗng)
                for bad_code in ("12345", "abcdef", "1234567", ""):
                    assert env.req("POST", "/api/auth/verify-otp", {"email": "a@t.vn", "otp_code": bad_code})[0] == 400
                conn = http.client.HTTPConnection("127.0.0.1", env.port, timeout=10)
                # Đóng socket thử nghiệm CORS OPTIONS
                try:
                    conn.request("OPTIONS", "/api/auth/login")
                    resp = conn.getresponse()
                    resp.read()
                    assert resp.status == 204
                finally:
                    conn.close()
                # Reset bucket của localhost để kiểm chứng chính xác ngưỡng rate limit
                srv._RATE_BUCKETS.pop("127.0.0.1", None)
                codes = []
                # Gửi vượt ngưỡng CHAT_RATE_LIMIT_PER_MIN thêm 3 request
                for _ in range(srv.CHAT_RATE_LIMIT_PER_MIN + 3):
                    codes.append(env.req("POST", "/api/auth/login", {"identifier": "nobody", "password": "wrongpassword"})[0])
                assert codes.count(429) == 3, f"Kỳ vọng đúng 3 lượt bị 429, thực tế={codes.count(429)}"

            def tc14() -> None:
                """TC-14: Static UI đã build phục vụ HTTP 200 ở cả / và /admin."""
                c1, b1 = env.req("GET", "/")
                c2, b2 = env.req("GET", "/admin")
                assert c1 == 200 and 'id="root"' in b1
                assert c2 == 200 and 'id="root"' in b2

            # Chạy tuần tự toàn bộ 14 ca hồi quy mở rộng
            for code, title, fn in (
                ("TC-01", "Gộp khóa u_<uid>_<sid>: execute + PUT đúng 1 dòng & giữ summary", tc01),
                ("TC-02", "DELETE xóa sạch 1 dòng duy nhất, không rò dòng ghost", tc02),
                ("TC-03", "2 user trùng session_id='s-col' vẫn cô lập hoàn toàn", tc03),
                ("TC-04", "SessionStore chặn ghi đè khác owner bằng PermissionError", tc04),
                ("TC-05", "make_user_thread_id/strip prefix xử lý ký tự lạ & ID > 300", tc05),
                ("TC-06", "JSON hỏng/mảng/UTF-8 sai/Content-Length âm đều trả 400", tc06),
                ("TC-07", "POST /sessions, PUT id rỗng & chặn 401 chưa đăng nhập", tc07),
                ("TC-08", "Đa lượt 2 user trùng id='same-ui' cô lập context", tc08),
                ("TC-09", "Token quá hạn 30 ngày bị từ chối 401", tc09),
                ("TC-10", "Race condition 2 luồng gửi cùng OTP: đúng 1 thắng 1 thua", tc10),
                ("TC-11", "Rollback OTP mồ côi khi SMTP lỗi (không dính cooldown)", tc11),
                ("TC-12", "Thiếu SMTP trả 503 và không tạo user rác", tc12),
                ("TC-13", "Path traversal 403, OTP bẩn 400, OPTIONS 204, rate limit 429", tc13),
                ("TC-14", "Static UI / và /admin trả 200 chứa #root", tc14),
            ):
                _run(code, title, fn)
        finally:
            env.close()

    print(f"\nTổng kết hồi quy mở rộng: {passed}/{passed + failed} PASS")
    # Toán tử if/else trả mã thoát 0 khi toàn bộ 14 ca đều PASS
    return 0 if failed == 0 else 1


# Chạy CLI khi thực thi trực tiếp file kiểm thử
if __name__ == "__main__":
    sys.exit(_chay_tat_ca())
