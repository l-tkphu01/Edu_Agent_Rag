"""Kiểm thử toàn diện đăng ký, đăng nhập, OTP Email SMTP và cô lập phiên trên HTTP API.

Chạy:
    python test_nodes/test_auth_otp/test_auth_otp.py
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

from auth_service import AuthService, SmtpMailer, hash_password, hash_token, verify_password
from session_store import SessionStore


def _tao_dich_vu_test(tmp_dir: str, sent_mails: list[dict[str, str]]) -> tuple[SessionStore, AuthService, Path]:
    """Khởi tạo SessionStore SQLite tạm và AuthService dùng mock mailer_fn ghi lại OTP."""
    db_file = Path(tmp_dir) / "auth_test.sqlite3"
    # Tắt tạm biến SUPABASE_DB_URL để test đơn vị luôn chạy trên SQLite tạm, không ghi đè DB thật
    with mock.patch.dict(os.environ, {"SUPABASE_DB_URL": "", "DATABASE_URL": ""}, clear=False):
        store = SessionStore(db_url="", sqlite_path=db_file, ttl_days=30)

    def _mock_mailer(to_email: str, full_name: str, otp_code: str, purpose: str) -> None:
        """Lưu lại email OTP giả lập để test đối chiếu mã thật."""
        sent_mails.append(
            {"to": to_email, "full_name": full_name, "otp": otp_code, "purpose": purpose}
        )

    auth = AuthService(session_store=store, mailer_fn=_mock_mailer, otp_secret="test-secret-key")
    return (store, auth, db_file)


def test_tc01_hash_validation_and_smtp_guard() -> None:
    """TC-01: Băm mật khẩu scrypt, SHA-256 token, validate 4 trường và chặn sớm khi thiếu SMTP."""
    pw_hash = hash_password("MatKhau@123")
    assert pw_hash.startswith("scrypt$") and "MatKhau@123" not in pw_hash
    assert verify_password("MatKhau@123", pw_hash) is True
    assert verify_password("SaiMatKhau", pw_hash) is False
    assert verify_password("x", "invalid-format") is False
    assert len(hash_token("raw-tok")) == 64 and hash_token("raw-tok") != "raw-tok"

    with tempfile.TemporaryDirectory() as tmp:
        db_file = Path(tmp) / "no_smtp.sqlite3"
        # Cô lập test khỏi SUPABASE_DB_URL thật trong .env
        with mock.patch.dict(os.environ, {"SUPABASE_DB_URL": "", "DATABASE_URL": ""}, clear=False):
            store = SessionStore(db_url="", sqlite_path=db_file)
        # Dùng SmtpMailer rỗng để mô phỏng chưa cấu hình SMTP trong .env
        with mock.patch.dict(os.environ, {"SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASSWORD": ""}, clear=False):
            auth = AuthService(session_store=store, mailer=SmtpMailer(), otp_secret="k")
        assert auth.smtp_configured is False

        # Bắt buộc báo lỗi RuntimeError sớm và KHÔNG để lại user rác trong DB
        raised_smtp = False
        # Bắt ngoại lệ RuntimeError mong đợi khi thiếu SMTP
        try:
            auth.register("Nguyễn Văn A", "nguyenvana", "a@example.com", "MatKhau123")
        except RuntimeError:
            raised_smtp = True
        assert raised_smtp is True

        conn = sqlite3.connect(str(db_file))
        # Luôn đóng kết nối SQLite sau khi truy vấn để Windows xóa được thư mục tạm
        try:
            cnt = conn.execute("SELECT COUNT(*) FROM app_users").fetchone()[0]
        finally:
            conn.close()
        assert cnt == 0, f"Không được tạo user rác khi thiếu SMTP, thực tế={cnt}"

        # Kiểm tra validate từng trường đầu vào
        sent: list[dict[str, str]] = []
        _, auth_ok, _ = _tao_dich_vu_test(tmp, sent)
        bad_inputs = [
            ("A", "gooduser", "a@b.com", "123456"),
            ("Nguyễn Văn A", "TenCoHoa!", "a@b.com", "123456"),
            ("Nguyễn Văn A", "ab", "a@b.com", "123456"),
            ("Nguyễn Văn A", "gooduser", "not-an-email", "123456"),
            ("Nguyễn Văn A", "gooduser", "a@b.com", "12345"),
        ]
        # Duyệt từng bộ dữ liệu sai để bảo đảm hàm validate chặn đủ
        for fn, un, em, pw in bad_inputs:
            raised_val = False
            # Xác nhận ngoại lệ ValueError phát sinh cho đầu vào sai
            try:
                auth_ok.register(fn, un, em, pw)
            except ValueError:
                raised_val = True
            assert raised_val is True, f"Phải chặn đầu vào không hợp lệ: {(fn, un, em)}"


def test_tc02_register_hashing_duplicates_and_reregister() -> None:
    """TC-02: Mật khẩu/OTP không lưu plaintext; chặn trùng 1 hoặc 2 dòng; đăng ký lại tôn trọng cooldown."""
    sent: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory() as tmp:
        _, auth, db_file = _tao_dich_vu_test(tmp, sent)
        res = auth.register("Nguyễn Văn A", "Nguyen.A", "A@Example.com", "MatKhauAnToan1")
        assert res["status"] == "OTP_SENT" and res["email"] == "a@example.com" and res["username"] == "nguyen.a"
        assert len(sent) == 1 and len(sent[0]["otp"]) == 6 and sent[0]["otp"].isdigit()

        # Kiểm tra tuyệt đối không lưu plaintext password hoặc OTP trong SQLite
        conn = sqlite3.connect(str(db_file))
        # Đóng kết nối an toàn trong khối finally
        try:
            u_pw = conn.execute("SELECT password_hash FROM app_users WHERE email='a@example.com'").fetchone()[0]
            o_hash = conn.execute("SELECT code_hash FROM email_otps WHERE email='a@example.com'").fetchone()[0]
        finally:
            conn.close()
        assert "MatKhauAnToan1" not in u_pw and u_pw.startswith("scrypt$")
        assert sent[0]["otp"] != o_hash and len(o_hash) == 64

        # Trùng username với email khác -> báo lỗi
        raised_u = False
        # Bắt lỗi ValueError khi trùng tên đăng nhập
        try:
            auth.register("Người Khác", "nguyen.a", "other@example.com", "MatKhauKhac1")
        except ValueError:
            raised_u = True
        assert raised_u is True

        # Đăng ký tài khoản thứ 2 (chưa verify), sau đó tài khoản 1 đăng ký lại cố lấy username của tài khoản 2
        auth.register("Trần Thị B", "tran.b", "b@example.com", "MatKhauB1")
        raised_two_rows = False
        # Bắt lỗi ValueError cho ca trùng chéo 2 dòng
        try:
            auth.register("Nguyễn Văn A Mới", "tran.b", "a@example.com", "MatKhauMoi1")
        except ValueError:
            raised_two_rows = True
        assert raised_two_rows is True

        # Đăng ký lại ngay lập tức đúng email chưa verify phải bị chặn cooldown 60s (chống spam mail)
        raised_cd = False
        # Bắt lỗi ValueError chứa thông báo chờ cooldown
        try:
            auth.register("Nguyễn Văn A Mới", "nguyen.a", "a@example.com", "MatKhauMoi1")
        except ValueError as err:
            raised_cd = "giây" in str(err)
        assert raised_cd is True


def test_tc03_otp_lockout_expiry_resend_and_happy_path() -> None:
    """TC-03: Sai 5 lần khóa OTP, quá hạn bị từ chối, gửi lại hủy mã cũ, nhập đúng cấp token SHA-256."""
    sent: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory() as tmp:
        _, auth, db_file = _tao_dich_vu_test(tmp, sent)
        auth.register("Lê Minh C", "minhc", "c@example.com", "Secret123")
        otp1 = sent[-1]["otp"]
        # Toán tử if/else bảo đảm mã sai luôn khác mã thật
        wrong_otp = "000000" if otp1 != "000000" else "999999"

        # Sai 5 lần -> khóa mã ngay ở lần thứ 5
        for lan in range(5):
            raised_w = False
            # Bắt lỗi ValueError ở từng lần nhập sai OTP
            try:
                auth.verify_otp("c@example.com", wrong_otp)
            except ValueError as err:
                raised_w = True
                # Lần sai thứ 5 (chỉ số 4) phải thông báo đã khóa mã
                if lan == 4:
                    # Toán tử 'or' chấp nhận câu thông báo chứa cụm "khóa" hoặc "5 lần"
                    assert "khóa" in str(err) or "5 lần" in str(err), str(err)
            assert raised_w is True

        # Lần 6 nhập đúng otp1 vẫn phải bị từ chối vì mã đã bị khóa
        raised_locked = False
        # Bắt lỗi ValueError xác nhận mã bị khóa không còn dùng được
        try:
            auth.verify_otp("c@example.com", otp1)
        except ValueError:
            raised_locked = True
        assert raised_locked is True

        # Chưa hết cooldown -> không cho gửi lại
        raised_cd = False
        # Bắt lỗi ValueError khi bấm gửi lại trong 60s
        try:
            auth.resend_otp("c@example.com")
        except ValueError:
            raised_cd = True
        assert raised_cd is True

        # Tua lùi created_ts quá 61s để gửi lại mã mới hợp lệ
        conn = sqlite3.connect(str(db_file))
        # Cập nhật thời gian tạo OTP rồi đóng handle SQLite
        try:
            conn.execute("UPDATE email_otps SET created_ts = ?", (time.time() - 65,))
            conn.commit()
        finally:
            conn.close()

        auth.resend_otp("c@example.com")
        otp2 = sent[-1]["otp"]

        # Mô phỏng hết hạn 10 phút -> phải bị từ chối
        conn = sqlite3.connect(str(db_file))
        # Cập nhật expires_ts về quá khứ rồi đóng handle SQLite
        try:
            conn.execute("UPDATE email_otps SET expires_ts = ?", (time.time() - 5,))
            conn.commit()
        finally:
            conn.close()
        raised_exp = False
        # Bắt lỗi ValueError khi mã OTP hết hạn
        try:
            auth.verify_otp("c@example.com", otp2)
        except ValueError as err:
            raised_exp = "hết hạn" in str(err)
        assert raised_exp is True

        # Tua lại created_ts -> gửi otp3 -> xác thực thành công
        conn = sqlite3.connect(str(db_file))
        # Đóng handle SQLite an toàn sau khi tua lùi cooldown
        try:
            conn.execute("UPDATE email_otps SET created_ts = ?", (time.time() - 65,))
            conn.commit()
        finally:
            conn.close()
        auth.resend_otp("c@example.com")
        otp3 = sent[-1]["otp"]
        kq = auth.verify_otp("c@example.com", otp3)
        assert kq["status"] == "OK" and kq["access_token"]
        assert kq["user"]["full_name"] == "Lê Minh C" and kq["user"]["username"] == "minhc"

        # DB chỉ lưu SHA-256 của access_token, KHÔNG lưu token gốc
        conn = sqlite3.connect(str(db_file))
        # Đóng handle SQLite an toàn sau khi đọc token_hash
        try:
            tok_hash = conn.execute("SELECT token_hash FROM user_auth_sessions").fetchone()[0]
        finally:
            conn.close()
        assert tok_hash != kq["access_token"] and tok_hash == hash_token(kq["access_token"])

        # Dùng lại otp3 lần 2 -> phải bị từ chối
        raised_replay = False
        # Bắt lỗi ValueError khi phát lại OTP đã dùng
        try:
            auth.verify_otp("c@example.com", otp3)
        except ValueError:
            raised_replay = True
        assert raised_replay is True


def test_tc04_login_username_email_needs_otp_and_logout() -> None:
    """TC-04: Đăng nhập bằng username HOẶC email, tài khoản chưa OTP trả NEEDS_OTP, logout thu hồi token."""
    sent: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory() as tmp:
        _, auth, _ = _tao_dich_vu_test(tmp, sent)
        auth.register("Phạm Hoàng D", "hoangd", "d@example.com", "PassWord99")

        # Chưa xác thực OTP -> trả NEEDS_OTP
        res_unv = auth.login("hoangd", "PassWord99")
        assert res_unv["status"] == "NEEDS_OTP" and res_unv["email"] == "d@example.com"

        # Xác thực OTP -> đăng nhập được bằng cả username lẫn email
        auth.verify_otp("d@example.com", sent[-1]["otp"])
        r1 = auth.login("HOANGD", "PassWord99")
        r2 = auth.login("D@Example.com", "PassWord99")
        assert r1["status"] == "OK" and r2["status"] == "OK"
        assert auth.get_user_by_token(r1["access_token"])["full_name"] == "Phạm Hoàng D"

        # Sai mật khẩu -> ValueError
        raised_pw = False
        # Bắt lỗi ValueError khi đăng nhập sai mật khẩu
        try:
            auth.login("hoangd", "WrongPass")
        except ValueError:
            raised_pw = True
        assert raised_pw is True

        # Đăng xuất thu hồi token ngay lập tức
        auth.logout(r1["access_token"])
        assert auth.get_user_by_token(r1["access_token"]) is None
        assert auth.get_user_by_token(r2["access_token"]) is not None


def test_tc05_http_end_to_end_and_sql_migration() -> None:
    """TC-05: Luồng HTTP đầy đủ register -> NEEDS_OTP -> verify-otp -> me -> sessions -> logout + file SQL 002."""
    import server as srv

    sql_path = PROJECT_ROOT / "admin_api" / "migrations" / "002_supabase_users_otp.sql"
    sql_txt = sql_path.read_text(encoding="utf-8")
    # Kiểm tra migration SQL 002 có đủ bảng, RLS và hàm dọn dẹp
    for tu_khoa in ("app_users", "email_otps", "user_auth_sessions", "ENABLE ROW LEVEL SECURITY", "cleanup_expired_auth_data"):
        assert tu_khoa in sql_txt, f"Thiếu {tu_khoa} trong 002_supabase_users_otp.sql"

    sent: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory() as tmp:
        # Cô lập HTTP test khỏi SUPABASE_DB_URL thật trong .env
        with mock.patch.dict(os.environ, {"SUPABASE_DB_URL": "", "DATABASE_URL": ""}, clear=False):
            tmp_store = SessionStore(db_url="", sqlite_path=Path(tmp) / "http_sessions.sqlite3", ttl_days=30)

        def _mail_fn(to_email: str, full_name: str, otp_code: str, purpose: str) -> None:
            """Ghi lại OTP để xác thực qua HTTP endpoint."""
            sent.append({"to": to_email, "otp": otp_code})

        tmp_auth = AuthService(session_store=tmp_store, mailer_fn=_mail_fn, otp_secret="http-secret")
        old_store, old_auth = srv._SESSION_STORE, srv._AUTH_SERVICE
        srv._SESSION_STORE = tmp_store
        srv._AUTH_SERVICE = tmp_auth
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), srv.EduRagRequestHandler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"

        def _req(method: str, path: str, body: dict[str, Any] | None = None, token: str = "") -> tuple[int, dict[str, Any]]:
            """Gửi request HTTP JSON tới server thử nghiệm."""
            headers = {"Content-Type": "application/json"}
            # Đính kèm Bearer token khi gọi endpoint cần xác thực
            if token:
                headers["Authorization"] = f"Bearer {token}"
            # Toán tử if/else chỉ encode JSON khi có request body
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
            # Trả cặp (status, json) cho cả phản hồi thành công lẫn HTTPError
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return (resp.status, json.loads(resp.read().decode("utf-8")))
            except urllib.error.HTTPError as err:
                return (err.code, json.loads(err.read().decode("utf-8")))

        # Luôn tắt HTTP server tạm và khôi phục store/auth gốc dù assert có lỗi
        try:
            c_st, d_st = _req("GET", "/api/chat/storage-status")
            assert c_st == 200 and d_st["smtp_configured"] is True

            # 1. Register
            c_reg, d_reg = _req(
                "POST",
                "/api/auth/register",
                {"full_name": "Võ Thị E", "username": "vothie", "email": "e@example.com", "password": "Password123"},
            )
            assert c_reg == 200 and d_reg["status"] == "OTP_SENT", (c_reg, d_reg)

            # 2. Login khi chưa OTP -> 403 NEEDS_OTP
            c_unv, d_unv = _req("POST", "/api/auth/login", {"identifier": "vothie", "password": "Password123"})
            assert c_unv == 403 and d_unv["status"] == "NEEDS_OTP", (c_unv, d_unv)

            # 3. Verify OTP -> trả token + user đầy đủ Họ tên/username
            c_ver, d_ver = _req("POST", "/api/auth/verify-otp", {"email": "e@example.com", "otp_code": sent[-1]["otp"]})
            assert c_ver == 200 and d_ver["status"] == "OK", (c_ver, d_ver)
            tok = d_ver["access_token"]
            assert d_ver["user"]["full_name"] == "Võ Thị E" and d_ver["user"]["username"] == "vothie"

            # 4. /auth/me & CRUD /sessions bằng token thật
            c_me, d_me = _req("GET", "/api/auth/me", token=tok)
            assert c_me == 200 and d_me["user"]["username"] == "vothie"
            c_put, _ = _req("PUT", "/api/sessions/s-e1", {"title": "Phiên của E", "conversation_summary": "SUM-E"}, token=tok)
            assert c_put == 200
            c_list, d_list = _req("GET", "/api/sessions", token=tok)
            assert c_list == 200 and len(d_list["items"]) == 1 and d_list["items"][0]["id"] == "s-e1"
            c_del, d_del = _req("DELETE", "/api/sessions/s-e1", token=tok)
            assert c_del == 200 and d_del["deleted"] is True

            # 5. Logout -> token lập tức trả 401
            c_out, _ = _req("POST", "/api/auth/logout", {}, token=tok)
            assert c_out == 200
            c_me2, _ = _req("GET", "/api/auth/me", token=tok)
            assert c_me2 == 401
        finally:
            httpd.shutdown()
            httpd.server_close()
            srv._SESSION_STORE = old_store
            srv._AUTH_SERVICE = old_auth


def test_tc06_smtp_mailer_tls_and_ssl() -> None:
    """TC-06: Kiểm tra SmtpMailer gửi qua STARTTLS 587 và SMTP_SSL 465 đúng thông điệp OTP."""
    with mock.patch.dict(
        os.environ,
        {
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": "587",
            "SMTP_USER": "no-reply@example.com",
            "SMTP_PASSWORD": "app-password",
        },
        clear=False,
    ):
        mailer_tls = SmtpMailer()
        assert mailer_tls.configured is True
        with mock.patch("smtplib.SMTP") as mock_smtp:
            ctx_mgr = mock_smtp.return_value.__enter__.return_value
            mailer_tls.send_otp("user@example.com", "Nguyễn An", "123456")
            ctx_mgr.starttls.assert_called_once()
            ctx_mgr.login.assert_called_once_with("no-reply@example.com", "app-password")
            sent_msg = ctx_mgr.send_message.call_args[0][0]
            assert sent_msg["To"] == "user@example.com" and "123456" in sent_msg.get_content()

    with mock.patch.dict(
        os.environ,
        {
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": "465",
            "SMTP_USER": "no-reply@example.com",
            "SMTP_PASSWORD": "app-password",
        },
        clear=False,
    ):
        mailer_ssl = SmtpMailer()
        with mock.patch("smtplib.SMTP_SSL") as mock_ssl:
            ctx_mgr = mock_ssl.return_value.__enter__.return_value
            mailer_ssl.send_otp("user@example.com", "Nguyễn An", "654321")
            ctx_mgr.login.assert_called_once_with("no-reply@example.com", "app-password")
            sent_msg = ctx_mgr.send_message.call_args[0][0]
            assert "654321" in sent_msg.get_content()


def main() -> int:
    """Điểm vào CLI chạy toàn bộ kịch bản kiểm thử Auth + OTP SMTP."""
    cases = [
        ("TC-01", "Hash scrypt/SHA-256, validate đầu vào & chặn sớm thiếu SMTP", test_tc01_hash_validation_and_smtp_guard),
        ("TC-02", "Đăng ký không lưu plaintext, chặn trùng 1-2 dòng & cooldown", test_tc02_register_hashing_duplicates_and_reregister),
        ("TC-03", "OTP sai 5 lần khóa, hết hạn, gửi lại & chống replay", test_tc03_otp_lockout_expiry_resend_and_happy_path),
        ("TC-04", "Đăng nhập username/email, NEEDS_OTP & logout thu hồi token", test_tc04_login_username_email_needs_otp_and_logout),
        ("TC-05", "HTTP end-to-end register -> OTP -> sessions -> logout + SQL 002", test_tc05_http_end_to_end_and_sql_migration),
        ("TC-06", "SmtpMailer gửi đúng OTP qua STARTTLS 587 & SMTP_SSL 465", test_tc06_smtp_mailer_tls_and_ssl),
    ]
    failed = 0
    # Lần lượt chạy từng ca kiểm thử độc lập và ghi nhận số ca lỗi
    for code, desc, fn in cases:
        # Bắt mọi ngoại lệ để chạy hết toàn bộ bộ kiểm thử trước khi báo tổng kết
        try:
            fn()
            print(f"[PASS] {code} — {desc}")
        except Exception as err:
            failed += 1
            print(f"[FAIL] {code} — {desc}: {err}")
    print(f"\nTổng kết: {len(cases) - failed}/{len(cases)} PASS")
    # Toán tử if/else trả mã thoát 0 khi toàn bộ test PASS
    return 0 if failed == 0 else 1


# Chạy CLI khi thực thi trực tiếp file kiểm thử này
if __name__ == "__main__":
    sys.exit(main())
