"""Dịch vụ Xác thực Admin tách biệt bảo mật cao (scrypt password + scrypt secret key + SHA-256 token).

Thiết kế bảo mật:
- Không có tài khoản/mật khẩu mặc định trong code; người vận hành tự đặt trong .env:
  ADMIN_USERNAME, ADMIN_PASSWORD (không rỗng; khuyến nghị >= 10 ký tự), ADMIN_SECRET_KEY (không rỗng; khuyến nghị >= 16 ký tự).
- Đồng bộ vào bảng admin_accounts CHỈ dưới dạng băm scrypt kèm salt ngẫu nhiên 16 byte (không lưu plaintext).
- Đăng nhập bắt buộc khớp đủ 3 yếu tố: username + password + secret_key (so sánh thời gian hằng, luôn chạy đủ 2 lượt scrypt).
- Chống brute-force 2 lớp: tối đa 5 lần sai / 15 phút theo (client_ip, username) và 10 lần sai / 15 phút theo toàn tài khoản username.
- Token phiên Admin sinh bằng secrets.token_urlsafe(48) (384 bit), CHỈ lưu SHA-256 trong admin_sessions (TTL 12 giờ),
  tách biệt hoàn toàn khỏi bảng user_auth_sessions của người dùng thường.
"""

from collections import deque
from contextlib import contextmanager
from typing import Any
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid

from auth_service import _DUMMY_SCRYPT_HASH, hash_password, hash_token, verify_password

_ADMIN_USER_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
ADMIN_SESSION_TTL_SEC = 12 * 3600       # Phiên Admin ngắn hạn 12 giờ
ADMIN_MIN_PASSWORD_LEN = 1              # Cho phép người vận hành tự đặt mật khẩu trong .env (chỉ cấm rỗng)
ADMIN_MIN_SECRET_LEN = 1                # Cho phép người vận hành tự đặt Secret Key trong .env (chỉ cấm rỗng)
ADMIN_MAX_PASSWORD_LEN = 128            # Trần độ dài mật khẩu chống DoS CPU khi băm scrypt
ADMIN_MAX_SECRET_LEN = 512              # Trần độ dài Secret Key chống DoS CPU khi băm scrypt
ADMIN_MAX_FAIL_ATTEMPTS = 5             # Khóa tạm sau 5 lần sai theo cặp (IP, username)
ADMIN_ACCOUNT_MAX_FAIL_ATTEMPTS = 10    # Khóa thứ cấp sau 10 lần sai trên cùng username từ mọi IP
ADMIN_LOCK_WINDOW_SEC = 15 * 60         # Cửa sổ khóa brute-force 15 phút
ADMIN_MAX_FAIL_BUCKETS = 2048           # Giới hạn tối đa số khóa lưu trong _fail_buckets chống rò rỉ RAM


class AdminAuthService:
    """Xác thực, đồng bộ băm từ .env và quản lý phiên riêng biệt cho Admin."""

    def __init__(self, session_store: Any, auto_sync_env: bool = True) -> None:
        """Khởi tạo dịch vụ Admin dùng chung kết nối Postgres/SQLite từ SessionStore."""
        self.session_store = session_store
        self.backend_name = session_store.backend_name
        self._lock = threading.Lock()
        self._fail_buckets: dict[str, deque[float]] = {}
        self.configured = False
        self.init_error = ""
        self._khoi_tao_schema()
        # Tự đồng bộ tài khoản Admin băm scrypt vào DB nếu người vận hành đã điền đủ 3 biến .env
        if auto_sync_env:
            self.sync_from_env()

    @contextmanager  # Decorator biến generator thành context manager tự commit và đóng handle SQLite
    def _mo_sqlite(self):
        """Mở SQLite cùng đường dẫn với SessionStore (chế độ WAL, đóng handle an toàn trên Windows)."""
        conn = sqlite3.connect(str(self.session_store.sqlite_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        # Commit khi thành công, rollback khi lỗi bất ngờ và luôn đóng handle trên Windows
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _khoi_tao_schema(self) -> None:
        """Tạo bảng admin_accounts và admin_sessions nếu chưa tồn tại (Postgres hoặc SQLite)."""
        # Nhánh Supabase PostgreSQL tạo bảng trong schema public
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS public.admin_accounts (
                        admin_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        username TEXT NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9._-]{3,32}$'),
                        password_hash TEXT NOT NULL,
                        secret_key_hash TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'super_admin' CHECK (role IN ('super_admin', 'admin')),
                        active BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        last_login_at TIMESTAMPTZ
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS public.admin_sessions (
                        token_hash TEXT PRIMARY KEY,
                        admin_id UUID NOT NULL REFERENCES public.admin_accounts(admin_id) ON DELETE CASCADE,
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
                    CREATE TABLE IF NOT EXISTS admin_accounts (
                        admin_id TEXT PRIMARY KEY,
                        username TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        secret_key_hash TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'super_admin',
                        active INTEGER NOT NULL DEFAULT 1,
                        created_ts REAL NOT NULL,
                        updated_ts REAL NOT NULL,
                        last_login_ts REAL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS admin_sessions (
                        token_hash TEXT PRIMARY KEY,
                        admin_id TEXT NOT NULL,
                        created_ts REAL NOT NULL,
                        expires_ts REAL NOT NULL
                    )
                    """
                )

    def sync_from_env(self) -> bool:
        """Đọc ADMIN_USERNAME/ADMIN_PASSWORD/ADMIN_SECRET_KEY từ env, băm scrypt và upsert vào DB."""
        # Toán tử 'or ""' tránh None khi chưa cấu hình biến môi trường Admin
        uname = (os.getenv("ADMIN_USERNAME") or "").strip().lower()
        # Toán tử 'or ""' tránh None khi đọc mật khẩu Admin
        pw = os.getenv("ADMIN_PASSWORD") or ""
        # Toán tử 'or ""' tránh None khi đọc Secret Key Admin
        sec_key = (os.getenv("ADMIN_SECRET_KEY") or "").strip()

        # Nếu thiếu bất kỳ biến nào trong 3 biến bắt buộc thì KHÔNG tạo tài khoản mặc định
        if not (uname and pw and sec_key):
            self.configured = self._has_any_active_admin()
            self.init_error = (
                "" if self.configured else "Chưa cấu hình đủ ADMIN_USERNAME, ADMIN_PASSWORD, ADMIN_SECRET_KEY trong .env."  # Toán tử if/else xóa lỗi nếu DB đã có admin
            )
            return self.configured

        # Ràng buộc định dạng và độ mạnh tối thiểu trước khi băm lưu DB
        if not _ADMIN_USER_RE.match(uname):
            self.init_error = "ADMIN_USERNAME phải gồm 3–32 ký tự chữ thường không dấu, số hoặc . _ -"
            self.configured = False
            return False
        # Ràng buộc độ dài mật khẩu Admin theo ngưỡng cấu hình (không được rỗng hoặc vượt trần)
        if len(pw) < ADMIN_MIN_PASSWORD_LEN or len(pw) > ADMIN_MAX_PASSWORD_LEN:
            self.init_error = f"ADMIN_PASSWORD phải dài từ {ADMIN_MIN_PASSWORD_LEN} đến {ADMIN_MAX_PASSWORD_LEN} ký tự."
            self.configured = False
            return False
        # Ràng buộc độ dài Secret Key Admin theo ngưỡng cấu hình (không được rỗng hoặc vượt trần)
        if len(sec_key) < ADMIN_MIN_SECRET_LEN or len(sec_key) > ADMIN_MAX_SECRET_LEN:
            self.init_error = f"ADMIN_SECRET_KEY phải dài từ {ADMIN_MIN_SECRET_LEN} đến {ADMIN_MAX_SECRET_LEN} ký tự."
            self.configured = False
            return False

        self.upsert_admin(username=uname, password=pw, secret_key=sec_key, role="super_admin")
        self.configured = True
        self.init_error = ""
        return True

    def _has_any_active_admin(self) -> bool:
        """Kiểm tra trong DB đã tồn tại ít nhất 1 tài khoản Admin đang hoạt động hay chưa."""
        # Đếm trên Postgres hoặc SQLite tùy backend hiện tại
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute("SELECT COUNT(*) FROM public.admin_accounts WHERE active = TRUE").fetchone()
            # Toán tử if/else bảo đảm trả bool chuẩn
            return bool(row and int(row[0]) > 0)
        with self._lock:
            with self._mo_sqlite() as conn:
                row = conn.execute("SELECT COUNT(*) FROM admin_accounts WHERE active = 1").fetchone()
        # Toán tử if/else bảo đảm trả bool chuẩn
        return bool(row and int(row[0]) > 0)

    def upsert_admin(self, username: str, password: str, secret_key: str, role: str = "super_admin") -> str:
        """Băm scrypt (salt ngẫu nhiên 16 byte) cho cả mật khẩu và Secret Key rồi lưu/cập nhật vào DB."""
        # Từ chối None hoặc sai kiểu cho username trước khi chuẩn hóa
        if not isinstance(username, str):
            raise ValueError("Tên tài khoản Admin không hợp lệ (3–32 ký tự: a-z, 0-9, . _ -).")
        uname = username.strip().lower()
        # Chặn username sai định dạng
        if not _ADMIN_USER_RE.match(uname):
            raise ValueError("Tên tài khoản Admin không hợp lệ (3–32 ký tự: a-z, 0-9, . _ -).")
        # Chặn None, sai kiểu, chuỗi rỗng hoặc quá dài cho mật khẩu (không bao giờ ép None thành "None")
        if password is None or not isinstance(password, str) or len(password) < ADMIN_MIN_PASSWORD_LEN or len(password) > ADMIN_MAX_PASSWORD_LEN:
            raise ValueError(f"Mật khẩu Admin phải là chuỗi từ {ADMIN_MIN_PASSWORD_LEN} đến {ADMIN_MAX_PASSWORD_LEN} ký tự.")
        # Chặn None, sai kiểu, chuỗi rỗng hoặc quá dài cho Secret Key (không bao giờ ép None thành "None")
        if secret_key is None or not isinstance(secret_key, str):
            raise ValueError(f"ADMIN_SECRET_KEY phải là chuỗi từ {ADMIN_MIN_SECRET_LEN} đến {ADMIN_MAX_SECRET_LEN} ký tự.")
        sec_clean = secret_key.strip()
        # Kiểm tra độ dài Secret Key sau khi cắt khoảng trắng 2 đầu
        if len(sec_clean) < ADMIN_MIN_SECRET_LEN or len(sec_clean) > ADMIN_MAX_SECRET_LEN:
            raise ValueError(f"ADMIN_SECRET_KEY phải là chuỗi từ {ADMIN_MIN_SECRET_LEN} đến {ADMIN_MAX_SECRET_LEN} ký tự.")

        pw_hash = hash_password(password)
        sec_hash = hash_password(sec_clean)
        admin_id = str(uuid.uuid4())
        # Toán tử if/else chỉ chấp nhận 2 vai trò hợp lệ
        safe_role = role if role in ("super_admin", "admin") else "super_admin"

        # Ghi bản băm scrypt vào Supabase Postgres hoặc SQLite cục bộ
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute(
                    """
                    INSERT INTO public.admin_accounts (admin_id, username, password_hash, secret_key_hash, role, active, updated_at)
                    VALUES (%s, %s, %s, %s, %s, TRUE, NOW())
                    ON CONFLICT (username) DO UPDATE SET
                        password_hash = EXCLUDED.password_hash,
                        secret_key_hash = EXCLUDED.secret_key_hash,
                        role = EXCLUDED.role,
                        active = TRUE,
                        updated_at = NOW()
                    RETURNING admin_id
                    """,
                    (admin_id, uname, pw_hash, sec_hash, safe_role),
                ).fetchone()
            return str(row[0])

        now_ts = time.time()
        with self._lock:
            with self._mo_sqlite() as conn:
                conn.execute(
                    """
                    INSERT INTO admin_accounts (admin_id, username, password_hash, secret_key_hash, role, active, created_ts, updated_ts)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        password_hash = excluded.password_hash,
                        secret_key_hash = excluded.secret_key_hash,
                        role = excluded.role,
                        active = 1,
                        updated_ts = excluded.updated_ts
                    """,
                    (admin_id, uname, pw_hash, sec_hash, safe_role, now_ts, now_ts),
                )
                row = conn.execute("SELECT admin_id FROM admin_accounts WHERE username = ?", (uname,)).fetchone()
        return str(row[0])

    def _don_dep_fail_buckets_locked(self, now: float) -> None:
        """Dọn toàn bộ khóa hết hạn/rỗng và kẹp trần kích thước _fail_buckets (gọi khi đang giữ self._lock)."""
        stale_keys: list[str] = []
        # Duyệt từng bucket để loại bỏ các mốc thời gian quá cửa sổ 15 phút
        for key, q in self._fail_buckets.items():
            while q and (now - q[0]) > ADMIN_LOCK_WINDOW_SEC:
                q.popleft()
            # Gom các khóa đã cạn phần tử để xóa hẳn khỏi dict
            if not q:
                stale_keys.append(key)
        # Xóa từng khóa rỗng nhằm chống rò rỉ RAM dài hạn
        for key in stale_keys:
            self._fail_buckets.pop(key, None)

        # Nếu vẫn vượt trần kích thước sau khi dọn hết hạn thì đẩy bớt các khóa cũ nhất
        if len(self._fail_buckets) >= ADMIN_MAX_FAIL_BUCKETS:
            # Sắp xếp khóa theo mốc sai gần nhất tăng dần bằng lambda để xóa khóa cũ nhất trước
            ordered = sorted(self._fail_buckets.items(), key=lambda item: item[1][-1] if item[1] else 0.0)
            to_drop = len(self._fail_buckets) - ADMIN_MAX_FAIL_BUCKETS + 1
            # Cú pháp [:to_drop] cắt lấy đúng số khóa cũ nhất cần loại bỏ
            for key, _ in ordered[:to_drop]:
                self._fail_buckets.pop(key, None)

    def _kiem_tra_khoa_brute_force(self, bucket_key: str, max_attempts: int = ADMIN_MAX_FAIL_ATTEMPTS) -> None:
        """Chặn tạm 15 phút nếu khóa (IP:username hoặc acct:username) đăng nhập Admin sai quá ngưỡng."""
        now = time.monotonic()
        with self._lock:
            q = self._fail_buckets.get(bucket_key)
            # Chưa có lịch sử sai thì cho qua
            if q is None:
                return
            # Dọn các lượt sai đã hết hạn ngoài cửa sổ 15 phút
            while q and (now - q[0]) > ADMIN_LOCK_WINDOW_SEC:
                q.popleft()
            # Xóa ngay khóa đã rỗng khỏi _fail_buckets để tránh rò rỉ bộ nhớ
            if not q:
                self._fail_buckets.pop(bucket_key, None)
                return
            # Nếu vẫn còn >= ngưỡng lần sai trong 15 phút gần nhất thì khóa tạm
            if len(q) >= max_attempts:
                con_lai = int(ADMIN_LOCK_WINDOW_SEC - (now - q[0])) + 1
                raise PermissionError(f"Quá nhiều lần đăng nhập Admin sai. Vui lòng thử lại sau {con_lai} giây.")

    def _ghi_nhan_sai(self, bucket_key: str, account_key: str = "") -> None:
        """Ghi lại 1 lượt đăng nhập Admin thất bại vào cả khóa (IP, username) và khóa thứ cấp theo username."""
        now = time.monotonic()
        keys = [bucket_key]
        # Bổ sung khóa thứ cấp theo username (nếu hợp lệ) để chống bypass bằng cách xoay đổi IP
        if account_key:
            keys.append(account_key)
        with self._lock:
            # Dọn khóa hết hạn và kẹp trần RAM trước khi chèn khóa mới
            if len(self._fail_buckets) >= ADMIN_MAX_FAIL_BUCKETS:
                self._don_dep_fail_buckets_locked(now)
            # Ghi dấu mốc thời gian thất bại cho từng khóa
            for key in keys:
                q = self._fail_buckets.get(key)
                # Khởi tạo deque mới nếu khóa chưa tồn tại
                if q is None:
                    q = deque()
                    self._fail_buckets[key] = q
                q.append(now)

    def _xoa_lich_su_sai(self, bucket_key: str, account_key: str = "") -> None:
        """Xóa bộ đếm sai sau khi đăng nhập Admin thành công."""
        with self._lock:
            self._fail_buckets.pop(bucket_key, None)
            # Đồng thời giải phóng bộ đếm thứ cấp theo username khi đã xác thực thành công đủ 3 yếu tố
            if account_key:
                self._fail_buckets.pop(account_key, None)

    def login(self, username: str, password: str, secret_key: str, client_ip: str = "local") -> dict[str, Any]:
        """Đăng nhập Admin bắt buộc đủ 3 yếu tố (username + password + secret_key) và cấp token 384-bit."""
        # Báo lỗi 503 rõ ràng nếu chưa có tài khoản Admin nào trong DB hoặc .env
        if not self._has_any_active_admin():
            raise RuntimeError(
                "Chưa khởi tạo tài khoản Admin. Hãy tự đặt ADMIN_USERNAME, ADMIN_PASSWORD, ADMIN_SECRET_KEY trong .env rồi khởi động lại."
            )
        # Toán tử 'or ""' tránh None khi chuẩn hóa username
        uname = str(username or "").strip().lower()
        # Toán tử 'or ""' tránh None khi đọc mật khẩu Admin
        pw = str(password or "")
        # Toán tử 'or ""' tránh None khi đọc Secret Key Admin
        sec = str(secret_key or "").strip()
        bucket_key = f"{client_ip}:{uname}"
        # Toán tử if/else chỉ tạo khóa thứ cấp theo username khi có username hợp lệ
        account_key = f"acct:{uname}" if uname else ""
        # Kiểm tra khóa brute-force lớp 1 theo (IP, username) và lớp 2 theo toàn username (chống xoay IP)
        self._kiem_tra_khoa_brute_force(bucket_key, max_attempts=ADMIN_MAX_FAIL_ATTEMPTS)
        if account_key:
            self._kiem_tra_khoa_brute_force(account_key, max_attempts=ADMIN_ACCOUNT_MAX_FAIL_ATTEMPTS)

        # Từ chối nếu thiếu bất kỳ trường nào trong 3 trường bắt buộc
        if not (uname and pw and sec):
            self._ghi_nhan_sai(bucket_key, account_key)
            raise ValueError("Vui lòng nhập đầy đủ Tài khoản Admin, Mật khẩu và Admin Secret Key.")
        # Chặn đầu vào quá dài trước khi băm scrypt để chống DoS CPU
        if len(pw) > ADMIN_MAX_PASSWORD_LEN or len(sec) > ADMIN_MAX_SECRET_LEN:
            self._ghi_nhan_sai(bucket_key, account_key)
            raise ValueError("Thông tin đăng nhập Admin hoặc Secret Key không đúng.")

        # Đọc bản băm scrypt từ Postgres hoặc SQLite
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute(
                    "SELECT admin_id, username, password_hash, secret_key_hash, role, active FROM public.admin_accounts WHERE username = %s LIMIT 1",
                    (uname,),
                ).fetchone()
        else:
            with self._lock:
                with self._mo_sqlite() as conn:
                    row = conn.execute(
                        "SELECT admin_id, username, password_hash, secret_key_hash, role, active FROM admin_accounts WHERE username = ? LIMIT 1",
                        (uname,),
                    ).fetchone()

        # Luôn chạy đủ 2 lượt verify_password (dùng hash giả khi tài khoản không tồn tại) để triệt tiêu timing oracle
        valid_acc = bool(row) and bool(row[5])
        # Toán tử if/else chọn hash thật hoặc hash giả lập cùng tham số scrypt
        pw_target = str(row[2]) if valid_acc else _DUMMY_SCRYPT_HASH
        # Toán tử if/else chọn hash Secret Key thật hoặc hash giả lập cùng tham số scrypt
        sec_target = str(row[3]) if valid_acc else _DUMMY_SCRYPT_HASH
        pw_ok = verify_password(pw, pw_target)
        sec_ok = verify_password(sec, sec_target)
        # Yêu cầu đồng thời đúng tài khoản đang hoạt động + đúng mật khẩu + đúng Secret Key
        if not (valid_acc and pw_ok and sec_ok):
            self._ghi_nhan_sai(bucket_key, account_key)
            raise ValueError("Thông tin đăng nhập Admin hoặc Secret Key không đúng.")

        self._xoa_lich_su_sai(bucket_key, account_key)
        raw_token = secrets.token_urlsafe(48)
        t_hash = hash_token(raw_token)
        admin_id = str(row[0])

        # Chỉ lưu SHA-256 của token 384-bit vào bảng admin_sessions (hết hạn 12 giờ)
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                conn.execute("DELETE FROM public.admin_sessions WHERE expires_at < NOW()")
                conn.execute(
                    """
                    INSERT INTO public.admin_sessions (token_hash, admin_id, expires_at)
                    VALUES (%s, %s, NOW() + make_interval(secs => %s))
                    """,
                    (t_hash, admin_id, ADMIN_SESSION_TTL_SEC),
                )
                conn.execute("UPDATE public.admin_accounts SET last_login_at = NOW() WHERE admin_id = %s", (admin_id,))
        else:
            now_ts = time.time()
            with self._lock:
                with self._mo_sqlite() as conn:
                    conn.execute("DELETE FROM admin_sessions WHERE expires_ts < ?", (now_ts,))
                    conn.execute(
                        "INSERT INTO admin_sessions (token_hash, admin_id, created_ts, expires_ts) VALUES (?, ?, ?, ?)",
                        (t_hash, admin_id, now_ts, now_ts + ADMIN_SESSION_TTL_SEC),
                    )
                    conn.execute("UPDATE admin_accounts SET last_login_ts = ? WHERE admin_id = ?", (now_ts, admin_id))

        return {
            "status": "OK",
            "access_token": raw_token,
            "expires_in_sec": ADMIN_SESSION_TTL_SEC,
            "admin": {
                "id": admin_id,
                "username": str(row[1]),
                "role": str(row[4]),
            },
        }

    def get_admin_by_token(self, raw_token: str) -> dict[str, Any] | None:
        """Xác thực Bearer token CHỈ trong bảng admin_sessions (tự chặn token người dùng thường)."""
        # Toán tử 'or ""' tránh None trước khi cắt khoảng trắng token
        tok = str(raw_token or "").strip()
        # Token rỗng thì từ chối ngay
        if not tok:
            return None
        t_hash = hash_token(tok)
        # Tra cứu token SHA-256 còn hạn 12 giờ trên Postgres hoặc SQLite
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT a.admin_id, a.username, a.role
                    FROM public.admin_sessions s
                    JOIN public.admin_accounts a ON a.admin_id = s.admin_id
                    WHERE s.token_hash = %s AND s.expires_at >= NOW() AND a.active = TRUE
                    """,
                    (t_hash,),
                ).fetchone()
        else:
            now_ts = time.time()
            with self._lock:
                with self._mo_sqlite() as conn:
                    row = conn.execute(
                        """
                        SELECT a.admin_id, a.username, a.role
                        FROM admin_sessions s
                        JOIN admin_accounts a ON a.admin_id = s.admin_id
                        WHERE s.token_hash = ? AND s.expires_ts >= ? AND a.active = 1
                        """,
                        (t_hash, now_ts),
                    ).fetchone()
        # Không tồn tại hoặc đã quá hạn 12 giờ hoặc tài khoản bị vô hiệu hóa
        if not row:
            return None
        return {"id": str(row[0]), "username": str(row[1]), "role": str(row[2])}

    def logout(self, raw_token: str) -> None:
        """Thu hồi ngay lập tức token Admin khỏi bảng admin_sessions."""
        # Toán tử 'or ""' tránh None khi đọc token đăng xuất
        tok = str(raw_token or "").strip()
        # Token rỗng thì không cần xóa DB
        if not tok:
            return
        t_hash = hash_token(tok)
        # Xóa bản ghi token khỏi Postgres hoặc SQLite
        if self.backend_name == "supabase_postgres":
            with self.session_store._pg_pool.connection() as conn:
                conn.execute("DELETE FROM public.admin_sessions WHERE token_hash = %s", (t_hash,))
            return
        with self._lock:
            with self._mo_sqlite() as conn:
                conn.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (t_hash,))
