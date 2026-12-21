"""Kiểm thử bảo mật cổng Admin tách biệt (scrypt password + scrypt secret key + SHA-256 token + khóa toàn bộ API).

Chạy:
    python test_nodes/test_admin_auth/test_admin_auth.py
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
import urllib.error
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "agent_node"))
sys.path.insert(0, str(PROJECT_ROOT / "admin_api"))

import server as srv
from admin_auth_service import AdminAuthService
from auth_service import AuthService, hash_token
from session_store import SessionStore


def _make_sqlite_store(tmp_dir: str, name: str) -> tuple[SessionStore, Path]:
    """Khởi tạo SQLite tạm (tắt tạm biến SUPABASE_DB_URL để không ghi vào DB thật)."""
    db_file = Path(tmp_dir) / name
    # Cô lập khỏi SUPABASE_DB_URL thật trong .env
    with mock.patch.dict(os.environ, {"SUPABASE_DB_URL": "", "DATABASE_URL": ""}, clear=False):
        store = SessionStore(db_url="", sqlite_path=db_file, ttl_days=30)
    return (store, db_file)


def test_tc01_scrypt_no_plaintext_in_db() -> None:
    """TC-01: password_hash, secret_key_hash dùng scrypt và token_hash dùng SHA-256 (0 plaintext)."""
    with tempfile.TemporaryDirectory() as tmp:
        store, db_file = _make_sqlite_store(tmp, "adm1.sqlite3")
        adm = AdminAuthService(session_store=store, auto_sync_env=False)
        pw = "SuperStrong#Pass2026"
        sec = "UltraSecretKey_998877665544332211"
        adm.upsert_admin("boss_admin", pw, sec)
        res = adm.login("boss_admin", pw, sec, client_ip="127.0.0.1")
        tok = res["access_token"]
        assert len(tok) >= 60 and res["admin"]["username"] == "boss_admin"

        conn = sqlite3.connect(str(db_file))
        # Đóng handle SQLite an toàn trong finally để Windows xóa được thư mục tạm
        try:
            row = conn.execute("SELECT password_hash, secret_key_hash FROM admin_accounts WHERE username='boss_admin'").fetchone()
            t_hash = conn.execute("SELECT token_hash FROM admin_sessions").fetchone()[0]
        finally:
            conn.close()
        assert row[0].startswith("scrypt$") and pw not in row[0]
        assert row[1].startswith("scrypt$") and sec not in row[1]
        assert t_hash != tok and t_hash == hash_token(tok)


def test_tc02_no_default_admin_and_strength_check() -> None:
    """TC-02: Thiếu hoặc yếu ADMIN_* trong .env -> KHÔNG tạo tài khoản mặc định, trả configured=False."""
    with tempfile.TemporaryDirectory() as tmp:
        store, _ = _make_sqlite_store(tmp, "adm2.sqlite3")
        with mock.patch.dict(os.environ, {"ADMIN_USERNAME": "", "ADMIN_PASSWORD": "", "ADMIN_SECRET_KEY": ""}, clear=False):
            adm = AdminAuthService(session_store=store, auto_sync_env=True)
            assert adm.configured is False
            raised_503 = False
            # Phải ném RuntimeError khi chưa có tài khoản Admin nào
            try:
                adm.login("admin", "admin", "admin")
            except RuntimeError:
                raised_503 = True
            assert raised_503 is True

        # Mật khẩu hoặc Secret Key quá ngắn phải bị từ chối
        with mock.patch.dict(
            os.environ,
            {"ADMIN_USERNAME": "boss", "ADMIN_PASSWORD": "short", "ADMIN_SECRET_KEY": "too-short"},
            clear=False,
        ):
            assert adm.sync_from_env() is False


def test_tc03_dual_factor_and_bruteforce_lockout() -> None:
    """TC-03: Sai mật khẩu hoặc sai Secret Key đều bị từ chối; sai 5 lần khóa 15 phút kể cả nhập đúng."""
    with tempfile.TemporaryDirectory() as tmp:
        store, _ = _make_sqlite_store(tmp, "adm3.sqlite3")
        adm = AdminAuthService(session_store=store, auto_sync_env=False)
        pw = "VeryStrongPass!99"
        sec = "VeryLongAdminSecretKey_1234567890"
        adm.upsert_admin("root_adm", pw, sec)

        # Sai secret key -> ValueError
        for bad_pw, bad_sec in ((pw, "wrong-secret-key"), ("wrong-pass", sec)):
            raised = False
            # Xác nhận thiếu 1 trong 2 yếu tố bí mật đều thất bại
            try:
                adm.login("root_adm", bad_pw, bad_sec, client_ip="10.0.0.1")
            except ValueError:
                raised = True
            assert raised is True

        # Nhập sai thêm 3 lần nữa -> đủ 5 lần sai trong 15 phút
        for _ in range(3):
            # Bỏ qua ValueError mong đợi để tích lũy đủ 5 lần sai
            try:
                adm.login("root_adm", "bad", "bad", client_ip="10.0.0.1")
            except ValueError:
                pass

        # Lần thứ 6 dù đúng cả 3 yếu tố vẫn phải bị khóa PermissionError
        locked = False
        # Bắt PermissionError xác nhận cơ chế khóa brute-force
        try:
            adm.login("root_adm", pw, sec, client_ip="10.0.0.1")
        except PermissionError:
            locked = True
        assert locked is True


def test_tc04_http_lock_all_routes_and_user_isolation() -> None:
    """TC-04: Mọi API GET/POST /admin/* chặn 401 với khách lẫn user thường; token Admin hợp lệ dùng được và logout thu hồi."""
    with tempfile.TemporaryDirectory() as tmp:
        store, _ = _make_sqlite_store(tmp, "adm4.sqlite3")
        sent: list[str] = []
        # lambda giả lập gửi mail OTP khi kiểm thử phân tách quyền user vs admin
        user_auth = AuthService(session_store=store, mailer_fn=lambda e, n, c, p: sent.append(c), otp_secret="u-sec")
        adm_auth = AdminAuthService(session_store=store, auto_sync_env=False)
        pw = "AdminPass#2026!"
        sec = "AdminSecretKey_2026_ABCDEFGH"
        adm_auth.upsert_admin("secadmin", pw, sec)

        old_store, old_user, old_adm = srv._SESSION_STORE, srv._AUTH_SERVICE, srv._ADMIN_AUTH
        srv._SESSION_STORE, srv._AUTH_SERVICE, srv._ADMIN_AUTH = store, user_auth, adm_auth
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), srv.EduRagRequestHandler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"

        def _req(method: str, path: str, body: dict[str, Any] | None = None, token: str = "") -> tuple[int, str]:
            """Gửi HTTP request JSON tới server tạm."""
            headers = {"Content-Type": "application/json"}
            # Gắn Bearer token khi cần kiểm tra xác thực
            if token:
                headers["Authorization"] = f"Bearer {token}"
            # Toán tử if/else chỉ encode body khi caller truyền dict
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urllib.request.Request(base + path, data=data, headers=headers, method=method)
            # Trả cả mã thành công lẫn mã HTTPError (401/429/503)
            try:
                with urllib.request.urlopen(r, timeout=15) as resp:
                    return (resp.status, resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return (err.code, err.read().decode("utf-8"))

        # Luôn tắt server tạm và khôi phục biến toàn cục sau khi test
        try:
            # 1. Tạo 1 user thường hợp lệ
            _req("POST", "/api/auth/register", {"full_name": "User Thường", "username": "normalu", "email": "u@t.vn", "password": "UserPass123"})
            user_tok = json.loads(_req("POST", "/api/auth/verify-otp", {"email": "u@t.vn", "otp_code": sent[-1]})[1])["access_token"]

            protected_gets = [
                "/api/admin/auth/me",
                "/api/admin/overview",
                "/api/admin/chunks",
                "/api/admin/pending-reviews",
                "/api/admin/pending-reviews/rev-123",
                "/api/admin/logs",
                "/api/admin/scheduled-expiries",
            ]
            protected_posts = [
                "/api/admin/ingest/analyze",
                "/api/admin/ingest/decision",
                "/api/admin/rollback",
                "/api/admin/scheduled-expiries/run",
            ]

            # 2. Chưa đăng nhập lẫn dùng token user thường đều PHẢI bị chặn 401
            for tok in ("", user_tok):
                # Kiểm tra toàn bộ endpoint GET Admin
                for gp in protected_gets:
                    assert _req("GET", gp, token=tok)[0] == 401, f"GET {gp} không chặn 401!"
                # Kiểm tra toàn bộ endpoint POST Admin
                for pp in protected_posts:
                    assert _req("POST", pp, {}, token=tok)[0] == 401, f"POST {pp} không chặn 401!"

            # 3. Đăng nhập Admin đủ 3 yếu tố -> mở khóa & đọc được API
            c_ok, b_ok = _req("POST", "/api/admin/auth/login", {"username": "secadmin", "password": pw, "secret_key": sec})
            assert c_ok == 200, (c_ok, b_ok)
            adm_tok = json.loads(b_ok)["access_token"]
            assert _req("GET", "/api/admin/auth/me", token=adm_tok)[0] == 200
            assert _req("GET", "/api/admin/pending-reviews", token=adm_tok)[0] == 200
            assert _req("GET", "/api/admin/logs", token=adm_tok)[0] == 200
            assert _req("GET", "/api/admin/scheduled-expiries", token=adm_tok)[0] == 200

            # 4. Đăng xuất -> token thu hồi ngay lập tức
            assert _req("POST", "/api/admin/auth/logout", {}, token=adm_tok)[0] == 200
            assert _req("GET", "/api/admin/auth/me", token=adm_tok)[0] == 401

            # 5. Trang SPA /admin và /admin/ vẫn trả HTTP 200 HTML bình thường
            assert _req("GET", "/admin")[0] == 200
            assert _req("GET", "/admin/")[0] == 200
        finally:
            httpd.shutdown()
            httpd.server_close()
            srv._SESSION_STORE, srv._AUTH_SERVICE, srv._ADMIN_AUTH = old_store, old_user, old_adm


def test_tc05_ui_hidden_sql_and_generator() -> None:
    """TC-05: Ẩn hoàn toàn nút Admin khỏi Chat UI; kiểm tra file SQL 003 và bootstrap_admin --generate."""
    sidebar = (PROJECT_ROOT / "frontend" / "src" / "components" / "Sidebar.jsx").read_text(encoding="utf-8")
    chat_app = (PROJECT_ROOT / "frontend" / "src" / "components" / "LawChatApp.jsx").read_text(encoding="utf-8")
    assert "Quản trị Chunking" not in sidebar and "onOpenAdmin" not in sidebar
    assert "onOpenAdmin" not in chat_app and "/admin" not in chat_app

    sql_txt = (PROJECT_ROOT / "admin_api" / "migrations" / "003_supabase_admin_auth.sql").read_text(encoding="utf-8")
    # Kiểm tra đủ bảng, khóa băm scrypt, RLS và hàm dọn dẹp
    for kw in ("admin_accounts", "admin_sessions", "secret_key_hash", "ENABLE ROW LEVEL SECURITY", "cleanup_expired_admin_sessions"):
        assert kw in sql_txt, f"Thiếu {kw} trong 003_supabase_admin_auth.sql"

    from bootstrap_admin import generate_env_snippet

    snippet = generate_env_snippet()
    assert "ADMIN_USERNAME=" in snippet and "ADMIN_PASSWORD=" in snippet and "ADMIN_SECRET_KEY=" in snippet


def main() -> int:
    """Chạy toàn bộ 5 ca kiểm thử bảo mật Admin."""
    cases = [
        ("TC-01", "Mật khẩu & Secret Key băm scrypt, token SHA-256 (0 plaintext)", test_tc01_scrypt_no_plaintext_in_db),
        ("TC-02", "Không có tài khoản mặc định & kiểm tra độ mạnh env", test_tc02_no_default_admin_and_strength_check),
        ("TC-03", "Kiểm tra đủ 3 yếu tố & khóa brute-force 5 lần / 15 phút", test_tc03_dual_factor_and_bruteforce_lockout),
        ("TC-04", "Khóa toàn bộ GET/POST /admin/* (401 khách & user thường, 200 admin)", test_tc04_http_lock_all_routes_and_user_isolation),
        ("TC-05", "Ẩn hoàn toàn khỏi UI chính, SQL 003 & CLI generate", test_tc05_ui_hidden_sql_and_generator),
    ]
    failed = 0
    # Lần lượt chạy từng ca kiểm thử bảo mật Admin
    for code, desc, fn in cases:
        # Bắt ngoại lệ để chạy hết cả 5 ca trước khi báo tổng kết
        try:
            fn()
            print(f"[PASS] {code} — {desc}")
        except Exception as err:
            failed += 1
            print(f"[FAIL] {code} — {desc}: {err}")
    print(f"\nTổng kết bảo mật Admin: {len(cases) - failed}/{len(cases)} PASS")
    # Toán tử if/else trả mã thoát 0 khi toàn bộ PASS
    return 0 if failed == 0 else 1


# Chạy CLI khi thực thi trực tiếp file kiểm thử
if __name__ == "__main__":
    sys.exit(main())
