"""Quản lý phiên chat cô lập theo LangGraph thread_id + lưu bền vững Supabase PostgreSQL.

Kiến trúc chuẩn:
- Mỗi phiên chat có 1 `thread_id` riêng (`<= 255` ký tự theo tài liệu LangGraph `PostgresSaver`).
- Graph LangGraph chỉ compile 1 lần (mọi phiên dùng CHUNG toàn bộ agent, chỉ khác context riêng theo `thread_id`).
- Khách chưa đăng nhập (`is_guest=True`): KHÔNG ghi vào Supabase Postgres hay SQLite server;
  giao diện lưu trên `localStorage` của thiết bị và tự xóa sau 30 ngày không hoạt động.
- Người dùng đã đăng nhập (Supabase Auth JWT): lưu bảng `public.chat_sessions` + LangGraph
  `PostgresSaver` (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`) trong Supabase PostgreSQL
  và tự động xóa mọi phiên quá `30` ngày không có lượt chat mới.
"""

from contextlib import contextmanager
from pathlib import Path
from typing import Any
import hashlib
import json
import os
import re
import sqlite3
import threading
import time

# Hỗ trợ cả import trực tiếp khi agent_node nằm trong sys.path lẫn import gói agent_node.*
try:
    from backend_utils import validate_safe_url
except ImportError:
    from agent_node.backend_utils import validate_safe_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SQLITE_PATH = PROJECT_ROOT / "ingestion_chunk" / "output" / "chat_sessions.sqlite3"
DEFAULT_TTL_DAYS = 30
MAX_THREAD_ID_LEN = 255
_CLEANUP_INTERVAL_SEC = 3600.0  # Dọn phiên quá hạn tối đa 1 lần/giờ trên runtime


def sanitize_thread_id(raw_id: str) -> str:
    """Chuẩn hóa session_id/thread_id an toàn và đảm bảo độ dài <= 255 ký tự (yêu cầu PostgresSaver)."""
    cleaned = re.sub(r"[^A-Za-z0-9_\-:.]", "_", str(raw_id or "").strip())
    if not cleaned:
        return "session-default"
    if len(cleaned) <= MAX_THREAD_ID_LEN:
        return cleaned
    # Cú pháp [:16] lấy 16 ký tự đầu mã băm SHA-256 làm hậu tố duy nhất tránh đụng độ
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
    # Cú pháp [:238] cắt phần đầu để tổng độ dài sau khi nối '_' + 16 hex luôn <= 255
    return f"{cleaned[:238]}_{digest}"


def make_user_thread_id(user_id: str, session_id: str) -> str:
    """Tạo khóa phiên/thread_id duy nhất theo từng người dùng (dùng chung cho /chat/* và /sessions*)."""
    # Toán tử 'or ""' tránh None trước khi làm sạch mã người dùng và mã phiên
    safe_uid = re.sub(r"[^A-Za-z0-9_\-:.]", "_", str(user_id or "").strip())
    # Toán tử 'or ""' tránh None trước khi làm sạch mã phiên giao diện
    safe_sid = re.sub(r"[^A-Za-z0-9_\-:.]", "_", str(session_id or "").strip())
    return sanitize_thread_id(f"u_{safe_uid}_{safe_sid}")


def strip_user_thread_prefix(user_id: str, thread_id: str) -> str:
    """Tách tiền tố u_<user_id>_ khỏi thread_id khi trả mã phiên gọn cho giao diện React."""
    # Toán tử 'or ""' tránh None trước khi tạo tiền tố chuẩn
    safe_uid = re.sub(r"[^A-Za-z0-9_\-:.]", "_", str(user_id or "").strip())
    prefix = f"u_{safe_uid}_"
    # Toán tử 'or ""' tránh None trước khi cắt tiền tố
    raw = str(thread_id or "")
    # Nếu khóa bắt đầu đúng tiền tố của user này thì cắt bỏ tiền tố để trả về id gốc cho UI
    if raw.startswith(prefix):
        # Cú pháp [len(prefix):] lấy phần mã phiên nằm sau tiền tố u_<user_id>_
        return raw[len(prefix) :]
    return raw


def _kiem_tra_url_an_toan(url: str, ten_bien: str) -> str:
    """Kiểm tra URL Supabase an toàn bằng validate_safe_url dùng chung (chống SSRF bypass)."""
    # Toán tử 'or ""' tránh None trước khi cắt khoảng trắng và dấu '/' cuối
    chuoi = str(url or "").strip().rstrip("/")
    # Cho phép chuỗi rỗng khi chưa cấu hình Supabase Auth
    if not chuoi:
        return ""
    return validate_safe_url(chuoi, field_name=ten_bien).rstrip("/")


class SupabaseAuthClient:
    """Client xác thực Supabase Auth qua REST API (100% Python, không cần cài thêm SDK JS)."""

    def __init__(self, supabase_url: str = "", anon_key: str = ""):
        """Đọc cấu hình SUPABASE_URL và khóa công khai (hỗ trợ cả SUPABASE_PUBLISHABLE_KEY mới lẫn SUPABASE_ANON_KEY cũ)."""
        raw_url = supabase_url or os.getenv("SUPABASE_URL") or ""
        self.supabase_url = _kiem_tra_url_an_toan(raw_url, "SUPABASE_URL")
        # Toán tử 'or' ưu tiên khóa mới SUPABASE_PUBLISHABLE_KEY của Supabase, fallback sang SUPABASE_ANON_KEY cũ
        self.anon_key = (
            anon_key
            or os.getenv("SUPABASE_PUBLISHABLE_KEY")
            or os.getenv("SUPABASE_ANON_KEY")
            or ""
        ).strip()

    @property
    def configured(self) -> bool:
        """Trả True chỉ khi đã cấu hình đủ SUPABASE_URL và SUPABASE_ANON_KEY."""
        return bool(self.supabase_url and self.anon_key)

    def _headers(self, access_token: str = "") -> dict[str, str]:
        """Tạo header chuẩn cho Supabase Auth REST API."""
        hdrs = {
            "apikey": self.anon_key,
            "Content-Type": "application/json",
        }
        if access_token:
            hdrs["Authorization"] = f"Bearer {access_token}"
        return hdrs

    def _dam_bao_cau_hinh(self) -> None:
        """Báo lỗi tiếng Việt rõ ràng nếu chưa điền biến môi trường Supabase Auth."""
        if not self.configured:
            raise RuntimeError(
                "Chưa cấu hình SUPABASE_URL và SUPABASE_PUBLISHABLE_KEY (hoặc SUPABASE_ANON_KEY) trong file .env. "
                "Vui lòng tiếp tục ở chế độ Khách (lưu trên máy) hoặc cấu hình Supabase."
            )

    def signup(self, email: str, password: str) -> dict[str, Any]:
        """Đăng ký tài khoản mới trên Supabase Auth."""
        import requests

        self._dam_bao_cau_hinh()
        resp = requests.post(
            f"{self.supabase_url}/auth/v1/signup",
            headers=self._headers(),
            json={"email": str(email).strip(), "password": str(password)},
            timeout=15,
        )
        data = resp.json() if resp.content else {}  # Toán tử if/else tránh lỗi JSONDecodeError khi body rỗng
        if resp.status_code >= 400:
            msg = data.get("msg") or data.get("error_description") or data.get("message") or "Đăng ký thất bại."
            raise ValueError(str(msg))
        return data

    def login(self, email: str, password: str) -> dict[str, Any]:
        """Đăng nhập bằng email/mật khẩu và nhận access_token JWT từ Supabase Auth."""
        import requests

        self._dam_bao_cau_hinh()
        resp = requests.post(
            f"{self.supabase_url}/auth/v1/token?grant_type=password",
            headers=self._headers(),
            json={"email": str(email).strip(), "password": str(password)},
            timeout=15,
        )
        data = resp.json() if resp.content else {}  # Toán tử if/else tránh lỗi JSONDecodeError khi body rỗng
        if resp.status_code >= 400 or not data.get("access_token"):
            msg = data.get("msg") or data.get("error_description") or "Email hoặc mật khẩu không đúng."
            raise ValueError(str(msg))
        return data

    def get_user(self, access_token: str) -> dict[str, Any] | None:
        """Xác thực JWT và lấy thông tin người dùng hiện tại từ Supabase Auth."""
        import requests

        token = str(access_token or "").strip()
        if not self.configured or not token:
            return None
        try:
            resp = requests.get(
                f"{self.supabase_url}/auth/v1/user",
                headers=self._headers(token),
                timeout=10,
            )
        except Exception:
            return None
        if resp.status_code != 200:
            return None
        user = resp.json() if resp.content else {}  # Toán tử if/else tránh lỗi khi phản hồi rỗng
        if isinstance(user, dict) and user.get("id"):
            return user
        return None

    def logout(self, access_token: str) -> None:
        """Thu hồi phiên đăng nhập hiện tại trên Supabase Auth (bỏ qua nếu đã hết hạn)."""
        import requests

        token = str(access_token or "").strip()
        if not self.configured or not token:
            return
        try:
            requests.post(
                f"{self.supabase_url}/auth/v1/logout",
                headers=self._headers(token),
                timeout=8,
            )
        except Exception:
            return


class SessionStore:
    """Kho lưu phiên chat kép: ưu tiên Supabase Postgres + LangGraph PostgresSaver, fallback SQLite 30 ngày."""

    def __init__(
        self,
        db_url: str = "",
        sqlite_path: Path | None = None,
        ttl_days: int | None = None,
    ):
        """Khởi tạo checkpointer LangGraph và bảng lưu phiên chat (tự xóa sau ttl_days ngày)."""
        env_db = db_url or os.getenv("SUPABASE_DB_URL") or os.getenv("DATABASE_URL") or ""
        self.db_url = env_db.strip()
        # Toán tử if/else chọn đường dẫn SQLite mặc định nếu caller không truyền vào
        self.sqlite_path = sqlite_path if sqlite_path is not None else DEFAULT_SQLITE_PATH
        # Toán tử if/else ưu tiên ttl_days truyền trực tiếp, ngược lại đọc env (mặc định 30 ngày)
        raw_ttl = ttl_days if ttl_days is not None else int(os.getenv("CHAT_SESSION_TTL_DAYS", str(DEFAULT_TTL_DAYS)))
        self.ttl_days = max(1, int(raw_ttl))
        self.ttl_sec = self.ttl_days * 86400

        self._lock = threading.Lock()
        self._last_cleanup = 0.0
        self._pg_pool: Any = None
        self.backend_name = "sqlite_local"
        self.checkpointer: Any = None
        self.init_error = ""

        # Bỏ qua nếu người dùng mới copy nguyên placeholder từ .env.example / Supabase Connect
        co_placeholder = any(tok in self.db_url for tok in ("<project-ref>", "<region>", "<password>", "[YOUR-DATABASE-PASSWORD]"))
        if self.db_url and co_placeholder:
            self.init_error = "SUPABASE_DB_URL đang chứa mật khẩu/chuỗi mẫu, chưa kết nối."
            self._khoi_tao_sqlite_fallback()
        elif self.db_url:
            try:
                self._khoi_tao_postgres()
            except Exception as err:
                # Đóng pool lỗi nếu đã khởi tạo để không chạy nền retry vô hạn, rồi fallback SQLite
                if self._pg_pool is not None:
                    try:
                        self._pg_pool.close()
                    except Exception:
                        pass
                    self._pg_pool = None
                self.init_error = str(err)
                self._khoi_tao_sqlite_fallback()
        else:
            self._khoi_tao_sqlite_fallback()

    def _khoi_tao_postgres(self) -> None:
        """Mở ConnectionPool psycopg tương thích Supabase PgBouncer và setup() bảng PostgresSaver."""
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg_pool import ConnectionPool

        # prepare_threshold=None & autocommit=True giúp chạy ổn định qua Supabase Transaction/Session Pooler
        self._pg_pool = ConnectionPool(
            conninfo=self.db_url,
            max_size=int(os.getenv("LANGGRAPH_POSTGRES_POOL_MAX_SIZE", "10")),
            timeout=5.0,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": None},
        )
        self._pg_pool.open(wait=True, timeout=8.0)
        self.checkpointer = PostgresSaver(self._pg_pool)
        self.checkpointer.setup()
        self._dam_bao_schema_postgres()
        self.backend_name = "supabase_postgres"
        self.cleanup_expired_sessions(force=True)

    def _dam_bao_schema_postgres(self) -> None:
        """Tự tạo bảng public.chat_sessions và index nếu người dùng chưa chạy file migration SQL."""
        with self._pg_pool.connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS public.chat_sessions (
                    session_id TEXT PRIMARY KEY CHECK (char_length(session_id) <= 255),
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT 'Cuộc trò chuyện mới',
                    context_docs JSONB NOT NULL DEFAULT '[]'::jsonb,
                    messages JSONB NOT NULL DEFAULT '[]'::jsonb,
                    real_docs JSONB NOT NULL DEFAULT '{}'::jsonb,
                    conversation_summary TEXT NOT NULL DEFAULT '',
                    conversation_history JSONB NOT NULL DEFAULT '[]'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_activity
                ON public.chat_sessions (user_id, last_activity_at DESC)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chat_sessions_last_activity
                ON public.chat_sessions (last_activity_at)
                """
            )

    def _khoi_tao_sqlite_fallback(self) -> None:
        """Khởi tạo InMemorySaver + SQLite cục bộ (TTL 30 ngày) khi chưa cấu hình SUPABASE_DB_URL."""
        from langgraph.checkpoint.memory import InMemorySaver

        self.checkpointer = InMemorySaver()
        self.backend_name = "sqlite_local"
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with self._mo_sqlite() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    session_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL DEFAULT '__local__',
                    title TEXT NOT NULL DEFAULT 'Cuộc trò chuyện mới',
                    context_docs TEXT NOT NULL DEFAULT '[]',
                    messages TEXT NOT NULL DEFAULT '[]',
                    real_docs TEXT NOT NULL DEFAULT '{}',
                    conversation_summary TEXT NOT NULL DEFAULT '',
                    conversation_history TEXT NOT NULL DEFAULT '[]',
                    updated_ts REAL NOT NULL
                )
                """
            )
            # Nâng cấp nhẹ bảng cũ (nếu thiếu các cột mới từ bản trước)
            # Set comprehension lấy tên toàn bộ cột hiện có của bảng chat_sessions
            cols = {row[1] for row in conn.execute("PRAGMA table_info(chat_sessions)").fetchall()}
            migrations = {
                "user_id": "TEXT NOT NULL DEFAULT '__local__'",
                "title": "TEXT NOT NULL DEFAULT 'Cuộc trò chuyện mới'",
                "context_docs": "TEXT NOT NULL DEFAULT '[]'",
                "messages": "TEXT NOT NULL DEFAULT '[]'",
                "real_docs": "TEXT NOT NULL DEFAULT '{}'",
            }
            for col_name, col_def in migrations.items():
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE chat_sessions ADD COLUMN {col_name} {col_def}")
        self.cleanup_expired_sessions(force=True)

    @contextmanager  # Decorator biến hàm generator thành context manager tự commit & đóng kết nối SQLite
    def _mo_sqlite(self):
        """Mở kết nối SQLite chế độ WAL bền vững và luôn đóng handle khi thoát khối with (an toàn trên Windows)."""
        conn = sqlite3.connect(str(self.sqlite_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def status_info(self) -> dict[str, Any]:
        """Thông tin cấu hình kho lưu phiên để hiển thị trung thực trên UI."""
        return {
            "storage_backend": self.backend_name,
            "supabase_postgres_configured": self.backend_name == "supabase_postgres",
            "retention_days": self.ttl_days,
            "init_error": self.init_error,
        }

    def cleanup_expired_sessions(self, force: bool = False) -> int:
        """Tự động xóa toàn bộ phiên quá 30 ngày không có lượt chat mới (cả bảng phiên lẫn checkpoint)."""
        now_mono = time.monotonic()
        if not force and (now_mono - self._last_cleanup) < _CLEANUP_INTERVAL_SEC:
            return 0
        self._last_cleanup = now_mono

        if self.backend_name == "supabase_postgres":
            with self._pg_pool.connection() as conn:
                rows = conn.execute(
                    """
                    DELETE FROM public.chat_sessions
                    WHERE last_activity_at < NOW() - make_interval(days => %s)
                    RETURNING session_id
                    """,
                    (self.ttl_days,),
                ).fetchall()
                # List comprehension gom toàn bộ session_id hết hạn để dọn checkpoint LangGraph tương ứng
                expired_ids = [r[0] for r in rows]
                if expired_ids:
                    conn.execute("DELETE FROM public.checkpoint_writes WHERE thread_id = ANY(%s)", (expired_ids,))
                    conn.execute("DELETE FROM public.checkpoint_blobs WHERE thread_id = ANY(%s)", (expired_ids,))
                    conn.execute("DELETE FROM public.checkpoints WHERE thread_id = ANY(%s)", (expired_ids,))
                return len(expired_ids)

        cutoff = time.time() - self.ttl_sec
        with self._lock:
            with self._mo_sqlite() as conn:
                cur = conn.execute("DELETE FROM chat_sessions WHERE updated_ts < ?", (cutoff,))
                return int(cur.rowcount or 0)

    def get_context(self, session_id: str, user_id: str = "__local__") -> dict[str, Any]:
        """Đọc conversation_summary & conversation_history của 1 phiên (tự trả rỗng nếu quá 30 ngày)."""
        sid = sanitize_thread_id(session_id)
        self.cleanup_expired_sessions()

        if self.backend_name == "supabase_postgres":
            with self._pg_pool.connection() as conn:
                row = conn.execute(
                    """
                    SELECT conversation_summary, conversation_history
                    FROM public.chat_sessions
                    WHERE session_id = %s AND user_id = %s
                      AND last_activity_at >= NOW() - make_interval(days => %s)
                    """,
                    (sid, user_id, self.ttl_days),
                ).fetchone()
            if not row:
                return {"conversation_summary": "", "conversation_history": []}
            hist = row[1] if isinstance(row[1], list) else []  # Toán tử if/else đảm bảo hist là list
            return {"conversation_summary": str(row[0] or ""), "conversation_history": list(hist)}

        cutoff = time.time() - self.ttl_sec
        with self._lock:
            with self._mo_sqlite() as conn:
                row = conn.execute(
                    """
                    SELECT conversation_summary, conversation_history
                    FROM chat_sessions
                    WHERE session_id = ? AND user_id = ? AND updated_ts >= ?
                    """,
                    (sid, user_id, cutoff),
                ).fetchone()
        if not row:
            return {"conversation_summary": "", "conversation_history": []}
        try:
            hist_obj = json.loads(row[1] or "[]")
        except json.JSONDecodeError:
            hist_obj = []
        # Toán tử if/else bảo đảm kiểu trả về là list hợp lệ
        return {
            "conversation_summary": str(row[0] or ""),
            # Toán tử if/else đảm bảo conversation_history luôn trả list hợp lệ
            "conversation_history": list(hist_obj) if isinstance(hist_obj, list) else [],
        }

    def save_context(self, session_id: str, user_id: str, summary: str, history: list[dict[str, Any]]) -> None:
        """Cập nhật ngữ cảnh tóm tắt (10a) và làm mới mốc last_activity_at (+30 ngày kể từ lượt chat này)."""
        sid = sanitize_thread_id(session_id)
        self.cleanup_expired_sessions()
        # Toán tử if/else chỉ chấp nhận kiểu list để tránh tách chuỗi thành mảng ký tự
        hist_list = list(history) if isinstance(history, list) else []

        if self.backend_name == "supabase_postgres":
            with self._pg_pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO public.chat_sessions (session_id, user_id, conversation_summary, conversation_history, last_activity_at)
                    VALUES (%s, %s, %s, %s::jsonb, NOW())
                    ON CONFLICT (session_id) DO UPDATE SET
                        conversation_summary = EXCLUDED.conversation_summary,
                        conversation_history = EXCLUDED.conversation_history,
                        last_activity_at = NOW()
                    WHERE public.chat_sessions.user_id = EXCLUDED.user_id
                    """,
                    (sid, user_id, str(summary or ""), json.dumps(hist_list, ensure_ascii=False)),
                )
            return

        now_ts = time.time()
        with self._lock:
            with self._mo_sqlite() as conn:
                conn.execute(
                    """
                    INSERT INTO chat_sessions (session_id, user_id, conversation_summary, conversation_history, updated_ts)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        conversation_summary = excluded.conversation_summary,
                        conversation_history = excluded.conversation_history,
                        updated_ts = excluded.updated_ts
                    WHERE chat_sessions.user_id = excluded.user_id
                    """,
                    (sid, user_id, str(summary or ""), json.dumps(hist_list, ensure_ascii=False), now_ts),
                )

    def upsert_session(self, session_id: str, user_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Lưu toàn bộ nội dung giao diện của 1 phiên (nguyên tử trên SQL, không đọc trước ngoài khóa)."""
        sid = sanitize_thread_id(session_id)
        # Toán tử 'or ""' chuẩn hóa tiêu đề, fallback tên mặc định nếu toàn khoảng trắng và [:120] cắt gọn 120 ký tự
        title = (str(payload.get("title") or "").strip() or "Cuộc trò chuyện mới")[:120]
        # Toán tử if/else ưu tiên khóa camelCase từ React rồi fallback snake_case
        raw_context_docs = payload.get("contextDocs") if payload.get("contextDocs") is not None else payload.get("context_docs")
        # Chỉ chấp nhận kiểu list cho context_docs để không tách chuỗi thành mảng ký tự
        context_docs = list(raw_context_docs) if isinstance(raw_context_docs, list) else []
        raw_messages = payload.get("messages")
        # Chỉ chấp nhận kiểu list cho messages để không tách chuỗi thành mảng ký tự
        messages = list(raw_messages) if isinstance(raw_messages, list) else []
        # Toán tử if/else ưu tiên khóa camelCase từ React rồi fallback snake_case
        raw_real_docs = payload.get("realDocs") if payload.get("realDocs") is not None else payload.get("real_docs")
        # Chỉ chấp nhận kiểu dict cho real_docs
        real_docs = dict(raw_real_docs) if isinstance(raw_real_docs, dict) else {}
        conv_summary = payload.get("conversation_summary")
        conv_history = payload.get("conversation_history")
        has_summary = conv_summary is not None
        has_history = conv_history is not None
        # Toán tử if/else chuẩn hóa chuỗi tóm tắt khi caller chủ động gửi kèm
        summary_val = str(conv_summary) if has_summary else ""
        # Toán tử if/else chỉ giữ list hợp lệ cho lịch sử hội thoại khi caller gửi kèm
        history_val = list(conv_history) if (has_history and isinstance(conv_history, list)) else []
        self.cleanup_expired_sessions()

        # Cập nhật nguyên tử trên Supabase PostgreSQL (tránh TOCTOU lost-update với save_context song song)
        if self.backend_name == "supabase_postgres":
            with self._pg_pool.connection() as conn:
                row = conn.execute(
                    """
                    INSERT INTO public.chat_sessions (
                        session_id, user_id, title, context_docs, messages, real_docs,
                        conversation_summary, conversation_history, last_activity_at
                    )
                    VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s::jsonb, NOW())
                    ON CONFLICT (session_id) DO UPDATE SET
                        title = EXCLUDED.title,
                        context_docs = EXCLUDED.context_docs,
                        messages = EXCLUDED.messages,
                        real_docs = EXCLUDED.real_docs,
                        conversation_summary = CASE
                            WHEN %s OR public.chat_sessions.last_activity_at < NOW() - make_interval(days => %s)
                            THEN EXCLUDED.conversation_summary
                            ELSE public.chat_sessions.conversation_summary
                        END,
                        conversation_history = CASE
                            WHEN %s OR public.chat_sessions.last_activity_at < NOW() - make_interval(days => %s)
                            THEN EXCLUDED.conversation_history
                            ELSE public.chat_sessions.conversation_history
                        END,
                        last_activity_at = NOW()
                    WHERE public.chat_sessions.user_id = EXCLUDED.user_id
                    RETURNING session_id
                    """,
                    (
                        sid,
                        user_id,
                        title,
                        json.dumps(context_docs, ensure_ascii=False),
                        json.dumps(messages, ensure_ascii=False),
                        json.dumps(real_docs, ensure_ascii=False),
                        summary_val,
                        json.dumps(history_val, ensure_ascii=False),
                        has_summary,
                        self.ttl_days,
                        has_history,
                        self.ttl_days,
                    ),
                ).fetchone()
            # Nếu RETURNING không có dòng nào tức là session_id đang thuộc người dùng khác
            if not row:
                raise PermissionError("Không có quyền ghi đè phiên chat của người dùng khác.")
            return {"session_id": sid, "title": title, "retention_days": self.ttl_days}

        now_ts = time.time()
        cutoff = now_ts - self.ttl_sec
        # Toán tử if/else chuyển cờ bool sang số nguyên 1/0 cho biểu thức CASE trên SQLite
        sum_flag = 1 if has_summary else 0
        hist_flag = 1 if has_history else 0
        with self._lock:
            with self._mo_sqlite() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO chat_sessions (
                        session_id, user_id, title, context_docs, messages, real_docs,
                        conversation_summary, conversation_history, updated_ts
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        title = excluded.title,
                        context_docs = excluded.context_docs,
                        messages = excluded.messages,
                        real_docs = excluded.real_docs,
                        conversation_summary = CASE
                            WHEN ? OR chat_sessions.updated_ts < ?
                            THEN excluded.conversation_summary
                            ELSE chat_sessions.conversation_summary
                        END,
                        conversation_history = CASE
                            WHEN ? OR chat_sessions.updated_ts < ?
                            THEN excluded.conversation_history
                            ELSE chat_sessions.conversation_history
                        END,
                        updated_ts = excluded.updated_ts
                    WHERE chat_sessions.user_id = excluded.user_id
                    """,
                    (
                        sid,
                        user_id,
                        title,
                        json.dumps(context_docs, ensure_ascii=False),
                        json.dumps(messages, ensure_ascii=False),
                        json.dumps(real_docs, ensure_ascii=False),
                        summary_val,
                        json.dumps(history_val, ensure_ascii=False),
                        now_ts,
                        sum_flag,
                        cutoff,
                        hist_flag,
                        cutoff,
                    ),
                )
        # Nếu rowcount == 0 nghĩa là session_id đã thuộc user khác, chặn trả 200 OK giả
        if cur.rowcount != 1:
            raise PermissionError("Không có quyền ghi đè phiên chat của người dùng khác.")
        return {"session_id": sid, "title": title, "retention_days": self.ttl_days}

    def list_sessions(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Lấy tối đa 50 phiên chat còn hiệu lực (<= 30 ngày) của đúng người dùng đó."""
        self.cleanup_expired_sessions()
        safe_limit = max(1, min(100, int(limit)))

        if self.backend_name == "supabase_postgres":
            with self._pg_pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT session_id, title, context_docs, messages, real_docs,
                           conversation_summary, conversation_history, last_activity_at
                    FROM public.chat_sessions
                    WHERE user_id = %s AND last_activity_at >= NOW() - make_interval(days => %s)
                    ORDER BY last_activity_at DESC
                    LIMIT %s
                    """,
                    (user_id, self.ttl_days, safe_limit),
                ).fetchall()
            # List comprehension chuẩn hóa từng dòng Postgres thành dict cho React UI
            return [
                {
                    "id": r[0],
                    "title": r[1],
                    "contextDocs": list(r[2] or []),
                    "messages": list(r[3] or []),
                    "realDocs": dict(r[4] or {}),
                    "conversationSummary": str(r[5] or ""),
                    "conversationHistory": list(r[6] or []),
                    "lastActivityAt": r[7].isoformat() if hasattr(r[7], "isoformat") else str(r[7]),  # Định dạng ISO UTC
                }
                for r in rows
            ]

        cutoff = time.time() - self.ttl_sec
        with self._lock:
            with self._mo_sqlite() as conn:
                rows = conn.execute(
                    """
                    SELECT session_id, title, context_docs, messages, real_docs,
                           conversation_summary, conversation_history, updated_ts
                    FROM chat_sessions
                    WHERE user_id = ? AND updated_ts >= ?
                    ORDER BY updated_ts DESC
                    LIMIT ?
                    """,
                    (user_id, cutoff, safe_limit),
                ).fetchall()
        ket_qua: list[dict[str, Any]] = []
        for r in rows:
            ket_qua.append(
                {
                    "id": r[0],
                    "title": r[1],
                    "contextDocs": json.loads(r[2] or "[]"),
                    "messages": json.loads(r[3] or "[]"),
                    "realDocs": json.loads(r[4] or "{}"),
                    "conversationSummary": str(r[5] or ""),
                    "conversationHistory": json.loads(r[6] or "[]"),
                    "lastActivityAt": float(r[7] or 0.0) * 1000.0,
                }
            )
        return ket_qua

    def delete_session(self, session_id: str, user_id: str) -> bool:
        """Xóa hoàn toàn 1 phiên chat và toàn bộ checkpoint LangGraph liên quan của đúng chủ sở hữu."""
        sid = sanitize_thread_id(session_id)
        if self.backend_name == "supabase_postgres":
            with self._pg_pool.connection() as conn:
                row = conn.execute(
                    "DELETE FROM public.chat_sessions WHERE session_id = %s AND user_id = %s RETURNING session_id",
                    (sid, user_id),
                ).fetchone()
                if not row:
                    return False
                conn.execute("DELETE FROM public.checkpoint_writes WHERE thread_id = %s", (sid,))
                conn.execute("DELETE FROM public.checkpoint_blobs WHERE thread_id = %s", (sid,))
                conn.execute("DELETE FROM public.checkpoints WHERE thread_id = %s", (sid,))
                return True

        with self._lock:
            with self._mo_sqlite() as conn:
                cur = conn.execute(
                    "DELETE FROM chat_sessions WHERE session_id = ? AND user_id = ?",
                    (sid, user_id),
                )
                return bool(cur.rowcount and cur.rowcount > 0)

    def close(self) -> None:
        """Đóng connection pool PostgreSQL gọn gàng khi tắt ứng dụng."""
        if self._pg_pool is not None:
            self._pg_pool.close()
            self._pg_pool = None
