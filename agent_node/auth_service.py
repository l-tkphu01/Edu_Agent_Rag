"""Dịch vụ Xác thực Người dùng + OTP Email qua SMTP (100% Python stdlib + Supabase PostgreSQL).

Đặc điểm bảo mật:
- Mật khẩu băm bằng hashlib.scrypt (N=16384, r=8, p=1) kèm salt ngẫu nhiên 16 byte; so sánh bằng hmac.compare_digest.
- Mã OTP 6 số sinh bằng CSPRNG (secrets), CHỈ lưu mã băm HMAC-SHA256 trong DB, hết hạn sau 10 phút,
  khóa sau 5 lần nhập sai, chống spam gửi lại (cooldown 60 giây).
- Token đăng nhập sinh bằng secrets.token_urlsafe(32), CHỈ lưu SHA-256 trong bảng user_auth_sessions (30 ngày).
- Tự động dùng Supabase PostgreSQL khi SessionStore đang kết nối Postgres, ngược lại dùng SQLite cục bộ.
"""

from contextlib import contextmanager
from email.message import EmailMessage
from typing import Any, Callable
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import threading
import time
import uuid

_USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_OTP_ASCII_RE = re.compile(r"[0-9]{6}")
MAX_PASSWORD_LEN = 128        # Giới hạn độ dài mật khẩu chống DoS CPU khi băm scrypt
OTP_EXPIRE_SEC = 600          # Mã OTP hết hạn sau 10 phút
OTP_MAX_ATTEMPTS = 5          # Tối đa 5 lần nhập sai trước khi hủy mã
OTP_RESEND_COOLDOWN_SEC = 60  # Giãn cách tối thiểu 60 giây giữa 2 lần gửi OTP
AUTH_TOKEN_TTL_DAYS = 30      # Phiên đăng nhập giữ 30 ngày khớp TTL phiên chat


def hash_password(password: str) -> str:
    """Băm mật khẩu bằng scrypt + salt ngẫu nhiên 16 byte (định dạng scrypt$<salt>$<hash>)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Đối chiếu mật khẩu với chuỗi scrypt$<salt>$<hash> theo thời gian hằng (constant-time)."""
    # Toán tử 'or ""' tránh None trước khi tách chuỗi băm
    parts = str(stored_hash or "").split("$")
    # Kiểm tra đúng định dạng scrypt$<salt>$<hash> gồm 3 phần
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    # Giải mã hex salt và hash đã lưu; nếu hỏng định dạng thì từ chối an toàn
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(actual, expected)


def hash_token(token: str) -> str:
    """Băm SHA-256 token đăng nhập trước khi lưu vào DB (chống lộ token gốc)."""
    # Toán tử 'or ""' tránh None khi băm token đăng nhập
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


# Chuỗi băm scrypt giả lập cùng tham số (N=16384, r=8, p=1) dùng cân bằng thời gian khi tài khoản không tồn tại
_DUMMY_SCRYPT_HASH = hash_password("edu-rag-dummy-constant-time-sentinel")


class SmtpMailer:
    """Gửi email OTP 6 số qua SMTP chuẩn (TLS 587 hoặc SSL 465)."""

    def __init__(self) -> None:
        """Đọc thông số SMTP từ biến môi trường (.env)."""
        # Toán tử 'or ""' tránh None khi chưa thiết lập biến môi trường
        self.host = (os.getenv("SMTP_HOST") or "").strip()
        # Toán tử 'or "587"' dùng cổng TLS mặc định khi biến môi trường rỗng
        port_raw = (os.getenv("SMTP_PORT") or "587").strip()
        # Toán tử if/else fallback về cổng TLS 587 nếu SMTP_PORT sai định dạng
        self.port = int(port_raw) if port_raw.isdigit() else 587
        # Toán tử 'or ""' tránh None với tài khoản và mật khẩu SMTP
        self.user = (os.getenv("SMTP_USER") or "").strip()
        # Toán tử 'or ""' tránh None với mật khẩu ứng dụng SMTP
        self.password = (os.getenv("SMTP_PASSWORD") or "").strip()
        # Toán tử 'or self.user' mặc định dùng địa chỉ đăng nhập làm người gửi
        self.sender = (os.getenv("SMTP_FROM") or self.user).strip()

    @property
    def configured(self) -> bool:
        """Trả True khi đã điền đủ SMTP_HOST, SMTP_USER và SMTP_PASSWORD."""
        return bool(self.host and self.user and self.password)

    def send_otp(self, to_email: str, full_name: str, otp_code: str, purpose: str = "verify_email") -> None:
        """Gửi email chứa mã OTP 6 số (báo lỗi rõ ràng nếu thiếu cấu hình SMTP)."""
        # Chặn sớm nếu thiếu bất kỳ thông số SMTP bắt buộc nào
        if not self.configured:
            raise RuntimeError(
                "Máy chủ chưa cấu hình SMTP (SMTP_HOST, SMTP_USER, SMTP_PASSWORD) trong .env để gửi mã OTP."
            )
        msg = EmailMessage()
        # Toán tử if/else chọn tiêu đề email theo mục đích xác thực hay đặt lại mật khẩu
        msg["Subject"] = "[LuậtGD] Mã xác thực tài khoản (OTP)" if purpose == "verify_email" else "[LuậtGD] Mã xác thực đặt lại mật khẩu"
        msg["From"] = self.sender
        msg["To"] = to_email
        noi_dung = (
            f"Xin chào {full_name},\n\n"
            f"Mã xác thực OTP của bạn trên hệ thống LuậtGD là: {otp_code}\n\n"
            f"Mã có hiệu lực trong 10 phút và chỉ sử dụng 1 lần.\n"
            f"Nếu bạn không thực hiện đăng ký này, vui lòng bỏ qua email.\n"
        )
        msg.set_content(noi_dung)

        ctx = ssl.create_default_context()
        # Cổng 465 dùng kết nối SSL trực tiếp (SMTP_SSL)
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=15) as server:
                server.login(self.user, self.password)
                server.send_message(msg)
            return
        # Các cổng còn lại (thường là 587) nâng cấp mã hóa bằng STARTTLS
        with smtplib.SMTP(self.host, self.port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=ctx)
            server.ehlo()
            server.login(self.user, self.password)
            server.send_message(msg)


class AuthService:
    """Dịch vụ đăng ký, gửi/xác thực OTP email, đăng nhập và quản lý phiên token người dùng."""

    def __init__(
        self,
        session_store: Any,
        mailer: SmtpMailer | None = None,
        mailer_fn: Callable[[str, str, str, str], None] | None = None,
        otp_secret: str = "",
    ) -> None:
        """Khởi tạo AuthService dùng chung kết nối Postgres/SQLite từ SessionStore."""
        self.session_store = session_store
        # Toán tử if/else dùng SmtpMailer thật nếu caller không truyền mock mailer
        self.mailer = mailer if mailer is not None else SmtpMailer()
        self.mailer_fn = mailer_fn
        # Khóa ký OTP HMAC đọc từ env hoặc sinh ngẫu nhiên an toàn cho tiến trình hiện tại
        env_secret = (otp_secret or os.getenv("AUTH_SECRET_KEY") or os.getenv("SUPABASE_SECRET_KEY") or "").strip()
        # Toán tử if/else dùng khóa cấu hình sẵn hoặc sinh 32 byte ngẫu nhiên nếu chưa đặt
        self._otp_secret = env_secret.encode("utf-8") if env_secret else secrets.token_bytes(32)
        self._lock = threading.Lock()
        self.backend_name = session_store.backend_name
        self._khoi_tao_schema()

    @property
    def smtp_configured(self) -> bool:
        """Trả True nếu có mailer_fn giả lập (test) hoặc SmtpMailer đã cấu hình."""
        # Toán tử 'or' chấp nhận mock mailer_fn khi chạy kiểm thử tự động
        return self.mailer_fn is not None or self.mailer.configured

    def _hash_otp(self, email: str, purpose: str, otp_code: str) -> str:
        """Băm OTP bằng HMAC-SHA256 kèm email và mục đích để chống tái sử dụng chéo."""
        payload = f"{email.lower()}:{purpose}:{otp_code}".encode("utf-8")
        return hmac.new(self._otp_secret, payload, hashlib.sha256).hexdigest()

    @contextmanager  # Decorator biến generator thành context manager tự commit và đóng handle SQLite
    def _mo_sqlite(self):
        """Mở SQLite cùng đường dẫn với SessionStore (chế độ WAL, đóng handle an toàn trên Windows)."""
        conn = sqlite3.connect(str(self.session_store.sqlite_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        # Commit khi hoàn tất bình thường, rollback nếu phát sinh ngoại lệ không lường trước và luôn đóng handle
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _khoi_tao_schema(self) -> None:
        """Tự khởi tạo bảng app_users, email_otps và user_auth_sessions nếu chưa tồn tại."""
        # Nhánh Supabase PostgreSQL tạo bảng trong schema public
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS public.app_users (
                        user_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        full_name TEXT NOT NULL CHECK (char_length(full_name) BETWEEN 2 AND 100),
                        username TEXT NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9._-]{3,32}$'),
                        email TEXT NOT NULL UNIQUE CHECK (position('@' in email) > 1),
                        password_hash TEXT NOT NULL,
                        email_verified BOOLEAN NOT NULL DEFAULT FALSE,
                        role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        last_login_at TIMESTAMPTZ
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS public.email_otps (
                        otp_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        user_id UUID NOT NULL REFERENCES public.app_users(user_id) ON DELETE CASCADE,
                        email TEXT NOT NULL,
                        purpose TEXT NOT NULL DEFAULT 'verify_email' CHECK (purpose IN ('verify_email', 'reset_password')),
                        code_hash TEXT NOT NULL,
                        attempts INT NOT NULL DEFAULT 0,
                        expires_at TIMESTAMPTZ NOT NULL,
                        used_at TIMESTAMPTZ,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS public.user_auth_sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id UUID NOT NULL REFERENCES public.app_users(user_id) ON DELETE CASCADE,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        expires_at TIMESTAMPTZ NOT NULL
                    )
                    """
                )
            return

        # Nhánh SQLite cục bộ dự phòng khi chưa kết nối Postgres
        with self._lock:
            with self._mo_sqlite() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS app_users (
                        user_id TEXT PRIMARY KEY,
                        full_name TEXT NOT NULL,
                        username TEXT NOT NULL UNIQUE,
                        email TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        email_verified INTEGER NOT NULL DEFAULT 0,
                        role TEXT NOT NULL DEFAULT 'user',
                        created_ts REAL NOT NULL,
                        last_login_ts REAL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS email_otps (
                        otp_id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        email TEXT NOT NULL,
                        purpose TEXT NOT NULL DEFAULT 'verify_email',
                        code_hash TEXT NOT NULL,
                        attempts INTEGER NOT NULL DEFAULT 0,
                        expires_ts REAL NOT NULL,
                        used_ts REAL,
                        created_ts REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_auth_sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        created_ts REAL NOT NULL,
                        expires_ts REAL NOT NULL
                    )
                    """
                )

    def _gui_mail(self, email: str, full_name: str, otp_code: str, purpose: str) -> None:
        """Gọi mailer_fn (nếu test) hoặc SmtpMailer thật."""
        # Ưu tiên gọi mock mailer_fn khi kiểm thử tự động
        if self.mailer_fn is not None:
            self.mailer_fn(email, full_name, otp_code, purpose)
            return
        self.mailer.send_otp(email, full_name, otp_code, purpose)

    def _kiem_tra_dau_vao_dang_ky(self, full_name: str, username: str, email: str, password: str) -> tuple[str, str, str]:
        """Chuẩn hóa và kiểm tra hợp lệ 4 trường đăng ký cơ bản."""
        # Toán tử 'or ""' tránh None trước khi chuẩn hóa khoảng trắng họ tên
        ten = re.sub(r"\s+", " ", str(full_name or "")).strip()
        # Ràng buộc độ dài họ tên từ 2 đến 100 ký tự
        if len(ten) < 2 or len(ten) > 100:
            raise ValueError("Họ và tên phải từ 2 đến 100 ký tự.")
        # Toán tử 'or ""' tránh None trước khi chuyển username về chữ thường
        uname = str(username or "").strip().lower()
        # Chỉ cho phép ký tự ASCII không dấu và . _ - dài 3–32 ký tự
        if not _USERNAME_RE.match(uname):
            raise ValueError("Tên đăng nhập gồm 3–32 ký tự chữ thường không dấu, số hoặc . _ -")
        # Toán tử 'or ""' tránh None trước khi chuẩn hóa email
        mail = str(email or "").strip().lower()
        # Kiểm tra cú pháp email cơ bản có @ và tên miền
        if not _EMAIL_RE.match(mail):
            raise ValueError("Địa chỉ email không hợp lệ.")
        # Toán tử 'or ""' tránh None trước khi đo độ dài mật khẩu
        pw = str(password or "")
        # Ràng buộc mật khẩu tối thiểu 6 ký tự và tối đa 128 ký tự
        if len(pw) < 6 or len(pw) > 128:
            raise ValueError("Mật khẩu phải từ 6 đến 128 ký tự.")
        return (ten, uname, mail)

    def _tao_va_gui_otp(self, user_id: str, email: str, full_name: str, purpose: str = "verify_email", check_cooldown: bool = True) -> None:
        """Sinh OTP 6 số, kiểm tra cooldown 60s, lưu băm HMAC vào DB và gửi email SMTP."""
        # Chặn sớm nếu chưa cấu hình máy chủ SMTP
        if not self.smtp_configured:
            raise RuntimeError(
                "Máy chủ chưa cấu hình SMTP (SMTP_HOST, SMTP_USER, SMTP_PASSWORD) trong .env để gửi mã OTP."
            )
        now_ts = time.time()
        # Định dạng :06d giữ đủ 6 chữ số có số 0 đứng đầu
        otp_code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = self._hash_otp(email, purpose, otp_code)
        otp_id = str(uuid.uuid4())

        # Ghi mã OTP băm HMAC vào Postgres hoặc SQLite tùy backend hiện tại
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                # Kiểm tra giãn cách 60s để chống spam email
                if check_cooldown:
                    last = conn.execute(
                        """
                        SELECT EXTRACT(EPOCH FROM (NOW() - created_at))
                        FROM public.email_otps
                        WHERE email = %s AND purpose = %s
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        (email, purpose),
                    ).fetchone()
                    # Toán tử if/else phân biệt rõ 0.0 giây (falsy) với NULL để không bỏ qua cooldown khi vừa gửi
                    elapsed_sec = float(last[0]) if (last and last[0] is not None) else 999.0
                    # Chặn gửi lại nếu khoảng thời gian kể từ mã gần nhất chưa đủ 60 giây
                    if last and elapsed_sec < OTP_RESEND_COOLDOWN_SEC:
                        cho = int(OTP_RESEND_COOLDOWN_SEC - elapsed_sec) + 1
                        raise ValueError(f"Vui lòng đợi {cho} giây trước khi yêu cầu gửi lại mã OTP.")
                # Vô hiệu hóa các mã OTP cũ chưa dùng trước khi phát mã mới
                conn.execute(
                    "UPDATE public.email_otps SET used_at = NOW() WHERE email = %s AND purpose = %s AND used_at IS NULL",
                    (email, purpose),
                )
                conn.execute(
                    """
                    INSERT INTO public.email_otps (otp_id, user_id, email, purpose, code_hash, expires_at)
                    VALUES (%s, %s, %s, %s, %s, NOW() + make_interval(secs => %s))
                    """,
                    (otp_id, user_id, email, purpose, code_hash, OTP_EXPIRE_SEC),
                )
        else:
            with self._lock:
                with self._mo_sqlite() as conn:
                    # Kiểm tra giãn cách 60s trước khi tạo mã mới trên SQLite
                    if check_cooldown:
                        last = conn.execute(
                            "SELECT created_ts FROM email_otps WHERE email = ? AND purpose = ? ORDER BY created_ts DESC LIMIT 1",
                            (email, purpose),
                        ).fetchone()
                        # Toán tử if/else phân biệt rõ 0.0 với NULL trước khi tính hiệu thời gian
                        created_val = float(last[0]) if (last and last[0] is not None) else 0.0
                        # Chặn gửi lại nếu mã gần nhất được tạo cách đây dưới 60 giây
                        if last and (now_ts - created_val) < OTP_RESEND_COOLDOWN_SEC:
                            cho = int(OTP_RESEND_COOLDOWN_SEC - (now_ts - created_val)) + 1
                            raise ValueError(f"Vui lòng đợi {cho} giây trước khi yêu cầu gửi lại mã OTP.")
                    conn.execute(
                        "UPDATE email_otps SET used_ts = ? WHERE email = ? AND purpose = ? AND used_ts IS NULL",
                        (now_ts, email, purpose),
                    )
                    conn.execute(
                        """
                        INSERT INTO email_otps (otp_id, user_id, email, purpose, code_hash, attempts, expires_ts, used_ts, created_ts)
                        VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?)
                        """,
                        (otp_id, user_id, email, purpose, code_hash, now_ts + OTP_EXPIRE_SEC, now_ts),
                    )

        # Gửi mail sau khi ghi DB; nếu gửi mail lỗi thì xóa mã vừa tạo để tránh khóa cooldown vô ích
        try:
            self._gui_mail(email, full_name, otp_code, purpose)
        except Exception:
            # Xóa bản ghi OTP mồ côi đúng backend đang hoạt động rồi ném lại lỗi SMTP
            if self.backend_name == "supabase_postgres":
                with self.session_store._pg_pool.connection() as conn:
                    conn.execute("DELETE FROM public.email_otps WHERE otp_id = %s", (otp_id,))
            else:
                with self._lock:
                    with self._mo_sqlite() as conn:
                        conn.execute("DELETE FROM email_otps WHERE otp_id = ?", (otp_id,))
            raise

    def _kiem_tra_trung_dang_ky(self, rows: list[Any], uname: str, mail: str) -> str | None:
        """Kiểm tra toàn bộ dòng trùng username/email; trả user_id nếu chỉ là email chưa xác thực."""
        # Nếu không có dòng nào trùng thì đây là tài khoản hoàn toàn mới
        if not rows:
            return None
        email_row = None
        # Duyệt tất cả dòng trùng (có thể tới 2 dòng nếu username thuộc người A, email thuộc người B)
        for r in rows:
            row_uname, row_email, row_verified, row_uid = r
            # Chặn ngay nếu username đã thuộc về một email khác
            if str(row_uname) == uname and str(row_email) != mail:
                raise ValueError("Tên đăng nhập đã được sử dụng.")
            # Nếu trùng email: đã xác thực thì chặn, chưa xác thực thì cho cập nhật lại
            if str(row_email) == mail:
                # Chặn ghi đè tài khoản đã xác thực email
                if bool(row_verified):
                    raise ValueError("Email hoặc tên đăng nhập đã tồn tại.")
                email_row = str(row_uid)
        return email_row

    def register(self, full_name: str, username: str, email: str, password: str) -> dict[str, Any]:
        """Đăng ký tài khoản mới (email_verified=False) và gửi mã OTP 6 số qua SMTP."""
        ten, uname, mail = self._kiem_tra_dau_vao_dang_ky(full_name, username, email, password)
        # Chặn sớm trước khi ghi DB nếu máy chủ chưa cấu hình SMTP gửi OTP
        if not self.smtp_configured:
            raise RuntimeError(
                "Máy chủ chưa cấu hình SMTP (SMTP_HOST, SMTP_USER, SMTP_PASSWORD) trong .env để gửi mã OTP."
            )
        pw_hash = hash_password(str(password))
        user_id = str(uuid.uuid4())
        is_reregister = False
        now_ts = time.time()

        # Kiểm tra trùng lặp và lưu tài khoản trên Postgres hoặc SQLite
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                # Khối transaction tường minh bảo đảm kiểm tra cooldown, vô hiệu hóa OTP cũ và cập nhật user là nguyên tử
                with conn.transaction():
                    rows = conn.execute(
                        "SELECT username, email, email_verified, user_id FROM public.app_users WHERE username = %s OR email = %s",
                        (uname, mail),
                    ).fetchall()
                    existing_uid = self._kiem_tra_trung_dang_ky(rows, uname, mail)
                    # Cho phép người dùng đăng ký lại khi email chưa xác thực OTP (kiểm tra cooldown TRƯỚC khi ghi đè)
                    if existing_uid is not None:
                        user_id = existing_uid
                        is_reregister = True
                        last = conn.execute(
                            """
                            SELECT EXTRACT(EPOCH FROM (NOW() - created_at))
                            FROM public.email_otps
                            WHERE email = %s AND purpose = 'verify_email'
                            ORDER BY created_at DESC LIMIT 1
                            """,
                            (mail,),
                        ).fetchone()
                        # Toán tử if/else phân biệt rõ 0.0 giây (falsy) với NULL
                        elapsed_sec = float(last[0]) if (last and last[0] is not None) else 999.0
                        # Chặn sớm nếu đang trong cooldown 60s để KHÔNG bao giờ cập nhật mật khẩu khi OTP cũ còn sống
                        if last and elapsed_sec < OTP_RESEND_COOLDOWN_SEC:
                            cho = int(OTP_RESEND_COOLDOWN_SEC - elapsed_sec) + 1
                            raise ValueError(f"Vui lòng đợi {cho} giây trước khi yêu cầu gửi lại mã OTP.")
                        # Vô hiệu hóa toàn bộ OTP cũ CÙNG TRANSACTION với lệnh cập nhật thông tin tài khoản
                        conn.execute(
                            "UPDATE public.email_otps SET used_at = NOW() WHERE email = %s AND purpose = 'verify_email' AND used_at IS NULL",
                            (mail,),
                        )
                        cur = conn.execute(
                            """
                            UPDATE public.app_users
                            SET full_name = %s, username = %s, password_hash = %s
                            WHERE user_id = %s AND email_verified = FALSE
                            """,
                            (ten, uname, pw_hash, user_id),
                        )
                        # Chặn trường hợp tài khoản vừa được xác thực đồng thời ở luồng khác
                        if cur.rowcount != 1:
                            raise ValueError("Email hoặc tên đăng nhập đã tồn tại.")
                    else:
                        conn.execute(
                            """
                            INSERT INTO public.app_users (user_id, full_name, username, email, password_hash, email_verified)
                            VALUES (%s, %s, %s, %s, %s, FALSE)
                            """,
                            (user_id, ten, uname, mail, pw_hash),
                        )
        else:
            with self._lock:
                with self._mo_sqlite() as conn:
                    rows = conn.execute(
                        "SELECT username, email, email_verified, user_id FROM app_users WHERE username = ? OR email = ?",
                        (uname, mail),
                    ).fetchall()
                    existing_uid = self._kiem_tra_trung_dang_ky(rows, uname, mail)
                    # Cập nhật lại thông tin nếu email tồn tại nhưng chưa từng xác thực OTP (kiểm tra cooldown TRƯỚC)
                    if existing_uid is not None:
                        user_id = existing_uid
                        is_reregister = True
                        last = conn.execute(
                            "SELECT created_ts FROM email_otps WHERE email = ? AND purpose = 'verify_email' ORDER BY created_ts DESC LIMIT 1",
                            (mail,),
                        ).fetchone()
                        # Toán tử if/else phân biệt rõ 0.0 với NULL trước khi tính hiệu thời gian
                        created_val = float(last[0]) if (last and last[0] is not None) else 0.0
                        # Chặn sớm nếu chưa hết cooldown 60s để tuyệt đối không ghi đè password_hash/username
                        if last and (now_ts - created_val) < OTP_RESEND_COOLDOWN_SEC:
                            cho = int(OTP_RESEND_COOLDOWN_SEC - (now_ts - created_val)) + 1
                            raise ValueError(f"Vui lòng đợi {cho} giây trước khi yêu cầu gửi lại mã OTP.")
                        # Vô hiệu hóa toàn bộ OTP cũ CÙNG TRANSACTION với lệnh UPDATE app_users
                        conn.execute(
                            "UPDATE email_otps SET used_ts = ? WHERE email = ? AND purpose = 'verify_email' AND used_ts IS NULL",
                            (now_ts, mail),
                        )
                        cur = conn.execute(
                            """
                            UPDATE app_users
                            SET full_name = ?, username = ?, password_hash = ?
                            WHERE user_id = ? AND email_verified = 0
                            """,
                            (ten, uname, pw_hash, user_id),
                        )
                        # Đảm bảo tài khoản chưa chuyển sang trạng thái đã xác thực
                        if cur.rowcount != 1:
                            raise ValueError("Email hoặc tên đăng nhập đã tồn tại.")
                    else:
                        conn.execute(
                            """
                            INSERT INTO app_users (user_id, full_name, username, email, password_hash, email_verified, role, created_ts)
                            VALUES (?, ?, ?, ?, ?, 0, 'user', ?)
                            """,
                            (user_id, ten, uname, mail, pw_hash, now_ts),
                        )

        # Gửi OTP (cooldown đã được kiểm tra nguyên tử ở trên); nếu gửi lỗi với tài khoản vừa tạo mới thì xóa bản ghi mồ côi
        try:
            self._tao_va_gui_otp(user_id, mail, ten, purpose="verify_email", check_cooldown=False)
        except Exception:
            # Xóa bản ghi app_users mới tạo chưa xác thực để không chiếm giữ vĩnh viễn username/email khi SMTP lỗi
            if not is_reregister:
                if self.backend_name == "supabase_postgres":
                    with self.session_store._pg_pool.connection() as conn:
                        conn.execute(
                            "DELETE FROM public.app_users WHERE user_id = %s AND email_verified = FALSE",
                            (user_id,),
                        )
                else:
                    with self._lock:
                        with self._mo_sqlite() as conn:
                            conn.execute(
                                "DELETE FROM app_users WHERE user_id = ? AND email_verified = 0",
                                (user_id,),
                            )
            raise
        return {
            "status": "OTP_SENT",
            "email": mail,
            "username": uname,
            "expires_in_sec": OTP_EXPIRE_SEC,
            "resend_cooldown_sec": OTP_RESEND_COOLDOWN_SEC,
        }

    def resend_otp(self, email: str, purpose: str = "verify_email") -> dict[str, Any]:
        """Gửi lại mã OTP 6 số cho tài khoản chưa xác thực (tôn trọng cooldown 60s, chống dò tài khoản)."""
        # Toán tử 'or ""' tránh None trước khi chuẩn hóa email
        mail = str(email or "").strip().lower()
        # Chặn email sai cú pháp ngay từ đầu
        if not _EMAIL_RE.match(mail):
            raise ValueError("Địa chỉ email không hợp lệ.")
        # Đọc thông tin người dùng từ backend đang chạy
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute(
                    "SELECT user_id, full_name, email_verified FROM public.app_users WHERE email = %s",
                    (mail,),
                ).fetchone()
        else:
            with self._lock:
                with self._mo_sqlite() as conn:
                    row = conn.execute(
                        "SELECT user_id, full_name, email_verified FROM app_users WHERE email = ?",
                        (mail,),
                    ).fetchone()
        # Trả phản hồi trung tính khi email chưa đăng ký hoặc đã xác thực để tránh lộ trạng thái tài khoản
        if not row or (purpose == "verify_email" and bool(row[2])):
            return {
                "status": "OTP_SENT",
                "email": mail,
                "expires_in_sec": OTP_EXPIRE_SEC,
                "resend_cooldown_sec": OTP_RESEND_COOLDOWN_SEC,
                "message": "Nếu tài khoản tồn tại và chưa xác thực, mã OTP đã được gửi tới email.",
            }
        self._tao_va_gui_otp(str(row[0]), mail, str(row[1]), purpose=purpose, check_cooldown=True)
        return {"status": "OTP_SENT", "email": mail, "expires_in_sec": OTP_EXPIRE_SEC, "resend_cooldown_sec": OTP_RESEND_COOLDOWN_SEC}

    def _cap_token_phien(self, user_id: str) -> str:
        """Tạo token ngẫu nhiên mới và chỉ lưu mã băm SHA-256 vào bảng user_auth_sessions."""
        raw_token = secrets.token_urlsafe(32)
        t_hash = hash_token(raw_token)
        ttl_sec = AUTH_TOKEN_TTL_DAYS * 86400
        # Ghi token băm SHA-256 và dọn token hết hạn theo backend
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                conn.execute("DELETE FROM public.user_auth_sessions WHERE expires_at < NOW()")
                conn.execute(
                    """
                    INSERT INTO public.user_auth_sessions (token_hash, user_id, expires_at)
                    VALUES (%s, %s, NOW() + make_interval(days => %s))
                    """,
                    (t_hash, user_id, AUTH_TOKEN_TTL_DAYS),
                )
                conn.execute("UPDATE public.app_users SET last_login_at = NOW() WHERE user_id = %s", (user_id,))
        else:
            now_ts = time.time()
            with self._lock:
                with self._mo_sqlite() as conn:
                    conn.execute("DELETE FROM user_auth_sessions WHERE expires_ts < ?", (now_ts,))
                    conn.execute(
                        "INSERT INTO user_auth_sessions (token_hash, user_id, created_ts, expires_ts) VALUES (?, ?, ?, ?)",
                        (t_hash, user_id, now_ts, now_ts + ttl_sec),
                    )
                    conn.execute("UPDATE app_users SET last_login_ts = ? WHERE user_id = ?", (now_ts, user_id))
        return raw_token

    def verify_otp(self, email: str, otp_code: str, purpose: str = "verify_email") -> dict[str, Any]:
        """Xác thực mã OTP 6 số (khóa sau 5 lần sai, hết hạn sau 10 phút) và tự đăng nhập luôn."""
        # Toán tử 'or ""' tránh None trước khi chuẩn hóa email và mã OTP
        mail = str(email or "").strip().lower()
        # Toán tử 'or ""' tránh None trước khi chuẩn hóa mã OTP 6 số
        code = str(otp_code or "").strip()
        # Chỉ chấp nhận đúng 6 chữ số ASCII 0-9 (chặn chữ số Unicode như Ả Rập)
        if not _OTP_ASCII_RE.fullmatch(code):
            raise ValueError("Mã OTP phải gồm đúng 6 chữ số.")
        expected_hash = self._hash_otp(mail, purpose, code)
        now_ts = time.time()
        # Lưu thông báo lỗi ra ngoài context manager để SQLite COMMIT lượt sai/khóa trước khi raise
        err_msg = ""
        u_row = None

        # Xử lý kiểm tra và đánh dấu OTP trên backend tương ứng
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT otp_id, user_id, code_hash, attempts, expires_at < NOW()
                    FROM public.email_otps
                    WHERE email = %s AND purpose = %s AND used_at IS NULL
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (mail, purpose),
                ).fetchone()
                # Không còn mã OTP nào chưa sử dụng
                if not row:
                    err_msg = "Không có mã OTP hợp lệ. Vui lòng bấm Gửi lại mã OTP."
                else:
                    otp_id, user_id, stored_hash, attempts, is_expired = row
                    # Mã đã quá 10 phút thì đánh dấu hết hạn và báo lỗi
                    if bool(is_expired):
                        conn.execute("UPDATE public.email_otps SET used_at = NOW() WHERE otp_id = %s", (otp_id,))
                        err_msg = "Mã OTP đã hết hạn (quá 10 phút). Vui lòng gửi lại mã mới."
                    # Mã đã đạt ngưỡng 5 lần nhập sai trước đó
                    elif int(attempts) >= OTP_MAX_ATTEMPTS:
                        conn.execute("UPDATE public.email_otps SET used_at = NOW() WHERE otp_id = %s", (otp_id,))
                        err_msg = "Bạn đã nhập sai quá 5 lần. Mã OTP đã bị khóa, vui lòng yêu cầu gửi lại mã mới."
                    # Mã nhập sai -> cộng attempts nguyên tử trên Postgres và tự khóa nếu chạm mốc 5 lần
                    elif not hmac.compare_digest(str(stored_hash), expected_hash):
                        upd_row = conn.execute(
                            """
                            UPDATE public.email_otps
                            SET attempts = attempts + 1,
                                used_at = CASE WHEN attempts + 1 >= %s THEN NOW() ELSE used_at END
                            WHERE otp_id = %s AND used_at IS NULL
                            RETURNING attempts
                            """,
                            (OTP_MAX_ATTEMPTS, otp_id),
                        ).fetchone()
                        # Nếu không cập nhật được dòng nào tức là OTP vừa bị dùng hoặc bị khóa đồng thời
                        if not upd_row:
                            err_msg = "Mã OTP này đã được sử dụng hoặc bị khóa. Vui lòng gửi lại mã mới."
                        else:
                            new_attempts = int(upd_row[0])
                            # Đủ 5 lần sai thì báo đã khóa vĩnh viễn mã OTP này
                            if new_attempts >= OTP_MAX_ATTEMPTS:
                                err_msg = "Bạn đã nhập sai quá 5 lần. Mã OTP đã bị khóa, vui lòng yêu cầu gửi lại mã mới."
                            else:
                                con_lai = OTP_MAX_ATTEMPTS - new_attempts
                                err_msg = f"Mã OTP không đúng (còn {con_lai} lần thử)."
                    else:
                        # Cập nhật có điều kiện used_at IS NULL để chống dùng lại OTP song song (race condition)
                        cur = conn.execute(
                            "UPDATE public.email_otps SET used_at = NOW() WHERE otp_id = %s AND used_at IS NULL",
                            (otp_id,),
                        )
                        # Đảm bảo đúng 1 tiến trình tiêu thụ được mã OTP này
                        if cur.rowcount != 1:
                            err_msg = "Mã OTP này đã được sử dụng. Vui lòng gửi lại mã mới."
                        else:
                            conn.execute("UPDATE public.app_users SET email_verified = TRUE WHERE user_id = %s", (user_id,))
                            u_row = conn.execute(
                                "SELECT user_id, full_name, username, email, role FROM public.app_users WHERE user_id = %s",
                                (user_id,),
                            ).fetchone()
        else:
            with self._lock:
                with self._mo_sqlite() as conn:
                    row = conn.execute(
                        """
                        SELECT otp_id, user_id, code_hash, attempts, expires_ts
                        FROM email_otps
                        WHERE email = ? AND purpose = ? AND used_ts IS NULL
                        ORDER BY created_ts DESC LIMIT 1
                        """,
                        (mail, purpose),
                    ).fetchone()
                    # Không còn mã OTP nào chưa sử dụng trên SQLite
                    if not row:
                        err_msg = "Không có mã OTP hợp lệ. Vui lòng bấm Gửi lại mã OTP."
                    else:
                        otp_id, user_id, stored_hash, attempts, expires_ts = row
                        # Mã đã quá 10 phút thì đánh dấu đã dùng để vô hiệu hóa
                        if now_ts > float(expires_ts):
                            conn.execute("UPDATE email_otps SET used_ts = ? WHERE otp_id = ?", (now_ts, otp_id))
                            err_msg = "Mã OTP đã hết hạn (quá 10 phút). Vui lòng gửi lại mã mới."
                        # Mã đã chạm ngưỡng 5 lần sai trước đó
                        elif int(attempts) >= OTP_MAX_ATTEMPTS:
                            conn.execute("UPDATE email_otps SET used_ts = ? WHERE otp_id = ?", (now_ts, otp_id))
                            err_msg = "Bạn đã nhập sai quá 5 lần. Mã OTP đã bị khóa, vui lòng yêu cầu gửi lại mã mới."
                        # Mã nhập sai -> lưu attempts (khóa ngay nếu lần 5) rồi mới raise ở ngoài để không bị rollback
                        elif not hmac.compare_digest(str(stored_hash), expected_hash):
                            new_attempts = int(attempts) + 1
                            # Đủ 5 lần sai thì khóa ngay mã OTP trên SQLite
                            if new_attempts >= OTP_MAX_ATTEMPTS:
                                conn.execute(
                                    "UPDATE email_otps SET attempts = ?, used_ts = ? WHERE otp_id = ?",
                                    (new_attempts, now_ts, otp_id),
                                )
                                err_msg = "Bạn đã nhập sai quá 5 lần. Mã OTP đã bị khóa, vui lòng yêu cầu gửi lại mã mới."
                            else:
                                conn.execute("UPDATE email_otps SET attempts = ? WHERE otp_id = ?", (new_attempts, otp_id))
                                con_lai = OTP_MAX_ATTEMPTS - new_attempts
                                err_msg = f"Mã OTP không đúng (còn {con_lai} lần thử)."
                        else:
                            # Cập nhật có điều kiện used_ts IS NULL để chống replay song song
                            cur = conn.execute(
                                "UPDATE email_otps SET used_ts = ? WHERE otp_id = ? AND used_ts IS NULL",
                                (now_ts, otp_id),
                            )
                            # Chỉ cho phép đúng 1 lượt xác thực thành công với mã này
                            if cur.rowcount != 1:
                                err_msg = "Mã OTP này đã được sử dụng. Vui lòng gửi lại mã mới."
                            else:
                                conn.execute("UPDATE app_users SET email_verified = 1 WHERE user_id = ?", (user_id,))
                                u_row = conn.execute(
                                    "SELECT user_id, full_name, username, email, role FROM app_users WHERE user_id = ?",
                                    (user_id,),
                                ).fetchone()

        # Raise SAU khi kết thúc transaction để mọi cập nhật attempts/khóa/hết hạn đều được COMMIT chắc chắn
        if err_msg:
            raise ValueError(err_msg)

        token = self._cap_token_phien(str(u_row[0]))
        return {
            "status": "OK",
            "access_token": token,
            "user": {
                "id": str(u_row[0]),
                "full_name": str(u_row[1]),
                "username": str(u_row[2]),
                "email": str(u_row[3]),
                "role": str(u_row[4]),
            },
        }

    def login(self, identifier: str, password: str) -> dict[str, Any]:
        """Đăng nhập bằng tên đăng nhập HOẶC email kèm mật khẩu scrypt."""
        # Toán tử 'or ""' tránh None trước khi chuẩn hóa định danh và mật khẩu
        key = str(identifier or "").strip().lower()
        # Toán tử 'or ""' tránh None trước khi đối chiếu mật khẩu
        pw = str(password or "")
        # Chặn thiếu thông tin đăng nhập
        if not key or not pw:
            raise ValueError("Vui lòng nhập tên đăng nhập/email và mật khẩu.")
        # Chặn mật khẩu quá dài (> 128 ký tự) trước khi chạy scrypt để chống DoS CPU
        if len(pw) > MAX_PASSWORD_LEN:
            raise ValueError("Tên đăng nhập/email hoặc mật khẩu không đúng.")

        # Tìm tài khoản theo username hoặc email ở backend đang hoạt động
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT user_id, full_name, username, email, password_hash, email_verified, role
                    FROM public.app_users
                    WHERE username = %s OR email = %s LIMIT 1
                    """,
                    (key, key),
                ).fetchone()
        else:
            with self._lock:
                with self._mo_sqlite() as conn:
                    row = conn.execute(
                        """
                        SELECT user_id, full_name, username, email, password_hash, email_verified, role
                        FROM app_users
                        WHERE username = ? OR email = ? LIMIT 1
                        """,
                        (key, key),
                    ).fetchone()

        # Luôn chạy đủ 1 lượt scrypt (dùng hash giả nếu không thấy user) để triệt tiêu timing oracle
        target_hash = str(row[4]) if row else _DUMMY_SCRYPT_HASH  # Toán tử if/else chọn hash thật hoặc hash giả lập
        pw_ok = verify_password(pw, target_hash)
        # Báo lỗi chung cho cả sai tài khoản lẫn sai mật khẩu (chống dò tài khoản)
        if not row or not pw_ok:
            raise ValueError("Tên đăng nhập/email hoặc mật khẩu không đúng.")
        # Nếu mật khẩu đúng nhưng email chưa xác thực OTP thì yêu cầu nhập OTP
        if not bool(row[5]):
            return {
                "status": "NEEDS_OTP",
                "email": str(row[3]),
                "message": "Tài khoản chưa xác thực email bằng mã OTP.",
            }

        token = self._cap_token_phien(str(row[0]))
        return {
            "status": "OK",
            "access_token": token,
            "user": {
                "id": str(row[0]),
                "full_name": str(row[1]),
                "username": str(row[2]),
                "email": str(row[3]),
                "role": str(row[6]),
            },
        }

    def get_user_by_token(self, raw_token: str) -> dict[str, Any] | None:
        """Xác thực Bearer token trong bảng user_auth_sessions (tự loại bỏ token quá hạn 30 ngày)."""
        # Toán tử 'or ""' tránh None trước khi cắt khoảng trắng token
        tok = str(raw_token or "").strip()
        # Token rỗng thì coi như chưa đăng nhập
        if not tok:
            return None
        t_hash = hash_token(tok)
        # Đối chiếu token băm SHA-256 còn hạn ở Postgres hoặc SQLite
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT u.user_id, u.full_name, u.username, u.email, u.role
                    FROM public.user_auth_sessions s
                    JOIN public.app_users u ON u.user_id = s.user_id
                    WHERE s.token_hash = %s AND s.expires_at >= NOW()
                    """,
                    (t_hash,),
                ).fetchone()
        else:
            now_ts = time.time()
            with self._lock:
                with self._mo_sqlite() as conn:
                    row = conn.execute(
                        """
                        SELECT u.user_id, u.full_name, u.username, u.email, u.role
                        FROM user_auth_sessions s
                        JOIN app_users u ON u.user_id = s.user_id
                        WHERE s.token_hash = ? AND s.expires_ts >= ?
                        """,
                        (t_hash, now_ts),
                    ).fetchone()
        # Không tìm thấy hoặc token đã quá hạn 30 ngày
        if not row:
            return None
        return {
            "id": str(row[0]),
            "full_name": str(row[1]),
            "username": str(row[2]),
            "email": str(row[3]),
            "role": str(row[4]),
        }

    def logout(self, raw_token: str) -> None:
        """Thu hồi token đăng nhập khỏi bảng user_auth_sessions."""
        # Toán tử 'or ""' tránh None trước khi băm token đăng xuất
        tok = str(raw_token or "").strip()
        # Token rỗng thì không cần xóa DB
        if not tok:
            return
        t_hash = hash_token(tok)
        # Xóa bản ghi token khỏi Postgres hoặc SQLite
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                conn.execute("DELETE FROM public.user_auth_sessions WHERE token_hash = %s", (t_hash,))
            return
        with self._lock:
            with self._mo_sqlite() as conn:
                conn.execute("DELETE FROM user_auth_sessions WHERE token_hash = ?", (t_hash,))
