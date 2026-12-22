"""Dịch vụ lưu trữ Đánh giá Hữu ích & Góp ý rà soát thông tin từ người dùng.

Tự động dùng chung kết nối Supabase PostgreSQL của SessionStore (ưu tiên),
và fallback sang SQLite cục bộ khi không kết nối được Postgres.
Lưu đầy đủ snapshot các Parent Chunk (local retrieve) hoặc Nguồn web (web search)
để Admin xem đối chiếu trực tiếp trong cổng quản trị /admin.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

# Múi giờ Việt Nam (UTC+7)
_VN_TZ = timezone(timedelta(hours=7))

VALID_FEEDBACK_TYPES = frozenset({"helpful", "inaccurate_report"})
VALID_SOURCE_MODES = frozenset({"local", "web"})
VALID_REVIEW_STATUSES = frozenset({"pending", "reviewed", "resolved"})

MAX_COMMENT_CHARS = 500
MAX_QUESTION_CHARS = 1500
MAX_ANSWER_CHARS = 12000
MAX_ADMIN_NOTE_CHARS = 1000
MAX_CHUNKS = 20
MAX_CHUNK_TEXT_CHARS = 6000


def _now_iso() -> str:
    return datetime.now(_VN_TZ).isoformat(timespec="seconds")


def _clean_str(val: Any, max_len: int) -> str:
    s = str(val or "").strip()
    if len(s) > max_len:
        return s[:max_len]
    return s


def _sanitize_chunks(raw_chunks: Any, source_mode: str) -> list[dict[str, Any]]:
    """Chuẩn hóa danh sách Parent Chunk (local) hoặc Nguồn web (web) an toàn trước khi lưu DB."""
    if not isinstance(raw_chunks, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_chunks[:MAX_CHUNKS]:
        if not isinstance(item, dict):
            continue
        if source_mode == "web":
            url = _clean_str(item.get("url"), 1000)
            if url and not (url.startswith("https://") or url.startswith("http://")):
                url = ""
            out.append(
                {
                    "title": _clean_str(item.get("title"), 300),
                    "url": url,
                    "domain": _clean_str(item.get("domain"), 120),
                    "snippet": _clean_str(item.get("snippet") or item.get("excerpt"), 1500),
                    "tier": _clean_str(item.get("tier") or item.get("source_tier"), 60),
                    "tier_label": _clean_str(item.get("tier_label") or item.get("source_label"), 100),
                }
            )
        else:
            out.append(
                {
                    "chunk_id": _clean_str(item.get("chunk_id"), 180),
                    "law_name": _clean_str(item.get("law_name") or item.get("original_law_name"), 300),
                    "doc_code": _clean_str(item.get("doc_code"), 100),
                    "article": _clean_str(item.get("article") or item.get("law_clause_title"), 240),
                    "clause": _clean_str(item.get("clause"), 120),
                    "point": _clean_str(item.get("point"), 120),
                    "short_label": _clean_str(item.get("short_label"), 160),
                    "status": _clean_str(item.get("status"), 60),
                    "source_stage": _clean_str(item.get("source_stage"), 80),
                    "quote_snippet": _clean_str(item.get("quote_snippet"), 1500),
                    "parent_text": _clean_str(item.get("parent_text") or item.get("text"), MAX_CHUNK_TEXT_CHARS),
                    "public_source_path": _clean_str(item.get("public_source_path"), 400),
                    "source_url": _clean_str(item.get("source_url"), 600),
                }
            )
    return out


class FeedbackService:
    """Kho lưu đánh giá Hữu ích & Góp ý rà soát thông tin (Postgres ưu tiên, fallback SQLite)."""

    def __init__(self, session_store: Any):
        self._store = session_store
        self._lock = threading.Lock()
        self.backend_name = "sqlite_local"
        self._ensure_schema()

    def _use_postgres(self) -> bool:
        return getattr(self._store, "_pg_pool", None) is not None and getattr(self._store, "backend_name", "") == "supabase_postgres"

    def _ensure_schema(self) -> None:
        if self._use_postgres():
            try:
                with self._store._pg_pool.connection() as conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS public.user_feedback (
                            feedback_id TEXT PRIMARY KEY,
                            feedback_type TEXT NOT NULL CHECK (feedback_type IN ('helpful', 'inaccurate_report')),
                            source_mode TEXT NOT NULL CHECK (source_mode IN ('local', 'web')),
                            session_id TEXT NOT NULL DEFAULT '',
                            turn_id TEXT NOT NULL DEFAULT '',
                            task_id TEXT NOT NULL DEFAULT '',
                            user_id TEXT,
                            user_label TEXT NOT NULL DEFAULT 'Khách',
                            question TEXT NOT NULL DEFAULT '',
                            answer_text TEXT NOT NULL DEFAULT '',
                            user_comment TEXT NOT NULL DEFAULT '',
                            extracted_chunks JSONB NOT NULL DEFAULT '[]'::jsonb,
                            review_status TEXT NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending', 'reviewed', 'resolved')),
                            admin_note TEXT NOT NULL DEFAULT '',
                            reviewed_by TEXT NOT NULL DEFAULT '',
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            reviewed_at TIMESTAMPTZ
                        )
                        """
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_user_feedback_type_created ON public.user_feedback (feedback_type, created_at DESC)"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_user_feedback_status_created ON public.user_feedback (review_status, created_at DESC)"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_user_feedback_source_created ON public.user_feedback (source_mode, created_at DESC)"
                    )
                self.backend_name = "supabase_postgres"
                return
            except Exception as err:
                print(f"[FeedbackService] Không khởi tạo được Postgres, fallback SQLite: {err}")

        self._store.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self._store.sqlite_path), timeout=10.0) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_feedback (
                    feedback_id TEXT PRIMARY KEY,
                    feedback_type TEXT NOT NULL,
                    source_mode TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT '',
                    turn_id TEXT NOT NULL DEFAULT '',
                    task_id TEXT NOT NULL DEFAULT '',
                    user_id TEXT,
                    user_label TEXT NOT NULL DEFAULT 'Khách',
                    question TEXT NOT NULL DEFAULT '',
                    answer_text TEXT NOT NULL DEFAULT '',
                    user_comment TEXT NOT NULL DEFAULT '',
                    extracted_chunks TEXT NOT NULL DEFAULT '[]',
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    admin_note TEXT NOT NULL DEFAULT '',
                    reviewed_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT
                )
                """
            )
            conn.commit()
        self.backend_name = "sqlite_local"

    def create_feedback(
        self,
        *,
        feedback_type: str,
        source_mode: str,
        question: str,
        answer_text: str,
        extracted_chunks: Any,
        session_id: str = "",
        turn_id: str = "",
        task_id: str = "",
        user_id: str | None = None,
        user_label: str = "Khách",
        user_comment: str = "",
    ) -> dict[str, Any]:
        """Lưu 1 đánh giá Hữu ích hoặc Góp ý cần kiểm tra tính chính xác."""
        fb_type = str(feedback_type or "").strip().lower()
        if fb_type not in VALID_FEEDBACK_TYPES:
            raise ValueError("Loại đánh giá không hợp lệ (helpful hoặc inaccurate_report).")

        src_mode = str(source_mode or "local").strip().lower()
        if src_mode not in VALID_SOURCE_MODES:
            raise ValueError("Nguồn câu trả lời không hợp lệ (local hoặc web).")

        q_clean = _clean_str(question, MAX_QUESTION_CHARS)
        ans_clean = _clean_str(answer_text, MAX_ANSWER_CHARS)
        comment_clean = _clean_str(user_comment, MAX_COMMENT_CHARS)
        chunks_clean = _sanitize_chunks(extracted_chunks, src_mode)

        fb_id = f"fb-{datetime.now(_VN_TZ).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
        created_at = _now_iso()
        uid_clean = _clean_str(user_id, 128) if user_id else None
        label_clean = _clean_str(user_label, 120) or "Khách"
        sid_clean = _clean_str(session_id, 180)
        tid_clean = _clean_str(turn_id, 180)
        task_clean = _clean_str(task_id, 120)
        # Đánh giá hữu ích tự động ở trạng thái 'reviewed', góp ý sai sót bắt đầu ở 'pending'
        init_status = "reviewed" if fb_type == "helpful" else "pending"

        if self._use_postgres() and self.backend_name == "supabase_postgres":
            with self._store._pg_pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO public.user_feedback (
                        feedback_id, feedback_type, source_mode, session_id, turn_id, task_id,
                        user_id, user_label, question, answer_text, user_comment,
                        extracted_chunks, review_status, admin_note, reviewed_by, created_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s::jsonb, %s, '', '', NOW()
                    )
                    """,
                    (
                        fb_id,
                        fb_type,
                        src_mode,
                        sid_clean,
                        tid_clean,
                        task_clean,
                        uid_clean,
                        label_clean,
                        q_clean,
                        ans_clean,
                        comment_clean,
                        json.dumps(chunks_clean, ensure_ascii=False),
                        init_status,
                    ),
                )
        else:
            with self._lock:
                with sqlite3.connect(str(self._store.sqlite_path), timeout=10.0) as conn:
                    conn.execute(
                        """
                        INSERT INTO user_feedback (
                            feedback_id, feedback_type, source_mode, session_id, turn_id, task_id,
                            user_id, user_label, question, answer_text, user_comment,
                            extracted_chunks, review_status, admin_note, reviewed_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?)
                        """,
                        (
                            fb_id,
                            fb_type,
                            src_mode,
                            sid_clean,
                            tid_clean,
                            task_clean,
                            uid_clean,
                            label_clean,
                            q_clean,
                            ans_clean,
                            comment_clean,
                            json.dumps(chunks_clean, ensure_ascii=False),
                            init_status,
                            created_at,
                        ),
                    )
                    conn.commit()

        return {
            "feedback_id": fb_id,
            "feedback_type": fb_type,
            "source_mode": src_mode,
            "review_status": init_status,
            "chunk_count": len(chunks_clean),
            "created_at": created_at,
        }

    def list_feedback(
        self,
        *,
        feedback_type: str = "",
        source_mode: str = "",
        review_status: str = "",
        q: str = "",
        limit: int = 40,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Lấy danh sách đánh giá/góp ý kèm thống kê tổng quan cho Admin."""
        limit = max(1, min(200, int(limit)))
        offset = max(0, int(offset))
        fb_type = str(feedback_type or "").strip().lower()
        src_mode = str(source_mode or "").strip().lower()
        rv_status = str(review_status or "").strip().lower()
        search_q = str(q or "").strip().lower()

        if self._use_postgres() and self.backend_name == "supabase_postgres":
            return self._list_postgres(fb_type, src_mode, rv_status, search_q, limit, offset)
        return self._list_sqlite(fb_type, src_mode, rv_status, search_q, limit, offset)

    def _row_to_dict(self, row: tuple[Any, ...], is_pg: bool) -> dict[str, Any]:
        raw_chunks = row[11]
        if isinstance(raw_chunks, str):
            try:
                chunks = json.loads(raw_chunks)
            except Exception:
                chunks = []
        elif isinstance(raw_chunks, list):
            chunks = raw_chunks
        else:
            chunks = []

        created_val = row[15]
        reviewed_val = row[16]
        if is_pg and created_val is not None and hasattr(created_val, "astimezone"):
            created_str = created_val.astimezone(_VN_TZ).isoformat(timespec="seconds")
        else:
            created_str = str(created_val or "")
        if is_pg and reviewed_val is not None and hasattr(reviewed_val, "astimezone"):
            reviewed_str = reviewed_val.astimezone(_VN_TZ).isoformat(timespec="seconds")
        else:
            reviewed_str = str(reviewed_val or "") if reviewed_val else ""

        return {
            "feedback_id": str(row[0] or ""),
            "feedback_type": str(row[1] or ""),
            "source_mode": str(row[2] or "local"),
            "session_id": str(row[3] or ""),
            "turn_id": str(row[4] or ""),
            "task_id": str(row[5] or ""),
            "user_id": row[6],
            "user_label": str(row[7] or "Khách"),
            "question": str(row[8] or ""),
            "answer_text": str(row[9] or ""),
            "user_comment": str(row[10] or ""),
            "extracted_chunks": chunks,
            "review_status": str(row[12] or "pending"),
            "admin_note": str(row[13] or ""),
            "reviewed_by": str(row[14] or ""),
            "created_at": created_str,
            "reviewed_at": reviewed_str,
        }

    def _list_postgres(
        self, fb_type: str, src_mode: str, rv_status: str, search_q: str, limit: int, offset: int
    ) -> dict[str, Any]:
        wheres: list[str] = []
        params: list[Any] = []
        if fb_type in VALID_FEEDBACK_TYPES:
            wheres.append("feedback_type = %s")
            params.append(fb_type)
        if src_mode in VALID_SOURCE_MODES:
            wheres.append("source_mode = %s")
            params.append(src_mode)
        if rv_status in VALID_REVIEW_STATUSES:
            wheres.append("review_status = %s")
            params.append(rv_status)
        if search_q:
            like = f"%{search_q}%"
            wheres.append("(LOWER(question) LIKE %s OR LOWER(answer_text) LIKE %s OR LOWER(user_comment) LIKE %s OR LOWER(user_label) LIKE %s)")
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(wheres)}" if wheres else ""
        with self._store._pg_pool.connection() as conn:
            stats_row = conn.execute(
                """
                SELECT
                    COUNT(*),
                    COUNT(*) FILTER (WHERE feedback_type = 'helpful'),
                    COUNT(*) FILTER (WHERE feedback_type = 'inaccurate_report'),
                    COUNT(*) FILTER (WHERE feedback_type = 'inaccurate_report' AND review_status = 'pending'),
                    COUNT(*) FILTER (WHERE source_mode = 'local'),
                    COUNT(*) FILTER (WHERE source_mode = 'web')
                FROM public.user_feedback
                """
            ).fetchone()
            total_row = conn.execute(f"SELECT COUNT(*) FROM public.user_feedback {where_sql}", params).fetchone()
            rows = conn.execute(
                f"""
                SELECT feedback_id, feedback_type, source_mode, session_id, turn_id, task_id,
                       user_id, user_label, question, answer_text, user_comment,
                       extracted_chunks, review_status, admin_note, reviewed_by, created_at, reviewed_at
                FROM public.user_feedback
                {where_sql}
                ORDER BY created_at DESC
                LIMIT %s OFFSET %s
                """,
                [*params, limit, offset],
            ).fetchall()

        return {
            "items": [self._row_to_dict(r, is_pg=True) for r in rows],
            "total": int(total_row[0] if total_row else 0),
            "limit": limit,
            "offset": offset,
            "storage_backend": self.backend_name,
            "stats": {
                "total": int(stats_row[0] or 0) if stats_row else 0,
                "helpful_count": int(stats_row[1] or 0) if stats_row else 0,
                "report_count": int(stats_row[2] or 0) if stats_row else 0,
                "pending_reports_count": int(stats_row[3] or 0) if stats_row else 0,
                "local_count": int(stats_row[4] or 0) if stats_row else 0,
                "web_count": int(stats_row[5] or 0) if stats_row else 0,
            },
        }

    def _list_sqlite(
        self, fb_type: str, src_mode: str, rv_status: str, search_q: str, limit: int, offset: int
    ) -> dict[str, Any]:
        with self._lock:
            with sqlite3.connect(str(self._store.sqlite_path), timeout=10.0) as conn:
                all_rows = conn.execute(
                    """
                    SELECT feedback_id, feedback_type, source_mode, session_id, turn_id, task_id,
                           user_id, user_label, question, answer_text, user_comment,
                           extracted_chunks, review_status, admin_note, reviewed_by, created_at, reviewed_at
                    FROM user_feedback
                    ORDER BY created_at DESC
                    """
                ).fetchall()

        all_items = [self._row_to_dict(r, is_pg=False) for r in all_rows]
        stats = {
            "total": len(all_items),
            "helpful_count": sum(1 for it in all_items if it["feedback_type"] == "helpful"),
            "report_count": sum(1 for it in all_items if it["feedback_type"] == "inaccurate_report"),
            "pending_reports_count": sum(
                1 for it in all_items if it["feedback_type"] == "inaccurate_report" and it["review_status"] == "pending"
            ),
            "local_count": sum(1 for it in all_items if it["source_mode"] == "local"),
            "web_count": sum(1 for it in all_items if it["source_mode"] == "web"),
        }

        filtered = []
        for it in all_items:
            if fb_type in VALID_FEEDBACK_TYPES and it["feedback_type"] != fb_type:
                continue
            if src_mode in VALID_SOURCE_MODES and it["source_mode"] != src_mode:
                continue
            if rv_status in VALID_REVIEW_STATUSES and it["review_status"] != rv_status:
                continue
            if search_q:
                hay = f"{it['question']} {it['answer_text']} {it['user_comment']} {it['user_label']}".lower()
                if search_q not in hay:
                    continue
            filtered.append(it)

        return {
            "items": filtered[offset : offset + limit],
            "total": len(filtered),
            "limit": limit,
            "offset": offset,
            "storage_backend": self.backend_name,
            "stats": stats,
        }

    def update_review(
        self,
        *,
        feedback_id: str,
        review_status: str,
        admin_note: str = "",
        reviewed_by: str = "admin",
    ) -> dict[str, Any]:
        """Cập nhật trạng thái rà soát và ghi chú của Admin cho 1 mục đánh giá/góp ý."""
        fid = str(feedback_id or "").strip()
        if not fid:
            raise ValueError("Thiếu feedback_id.")
        rv_status = str(review_status or "").strip().lower()
        if rv_status not in VALID_REVIEW_STATUSES:
            raise ValueError("Trạng thái rà soát không hợp lệ (pending, reviewed hoặc resolved).")
        note_clean = _clean_str(admin_note, MAX_ADMIN_NOTE_CHARS)
        actor = _clean_str(reviewed_by, 64) or "admin"
        reviewed_at = _now_iso()

        if self._use_postgres() and self.backend_name == "supabase_postgres":
            with self._store._pg_pool.connection() as conn:
                cur = conn.execute(
                    """
                    UPDATE public.user_feedback
                    SET review_status = %s,
                        admin_note = %s,
                        reviewed_by = %s,
                        reviewed_at = NOW()
                    WHERE feedback_id = %s
                    """,
                    (rv_status, note_clean, actor, fid),
                )
                if cur.rowcount == 0:
                    raise KeyError(f"Không tìm thấy mục góp ý: {fid}")
        else:
            with self._lock:
                with sqlite3.connect(str(self._store.sqlite_path), timeout=10.0) as conn:
                    cur = conn.execute(
                        """
                        UPDATE user_feedback
                        SET review_status = ?, admin_note = ?, reviewed_by = ?, reviewed_at = ?
                        WHERE feedback_id = ?
                        """,
                        (rv_status, note_clean, actor, reviewed_at, fid),
                    )
                    conn.commit()
                    if cur.rowcount == 0:
                        raise KeyError(f"Không tìm thấy mục góp ý: {fid}")

        return {
            "feedback_id": fid,
            "review_status": rv_status,
            "admin_note": note_clean,
            "reviewed_by": actor,
            "reviewed_at": reviewed_at,
        }

    def delete_feedback(self, feedback_id: str) -> bool:
        """Xóa 1 mục đánh giá/góp ý (vd: spam hoặc dữ liệu test)."""
        fid = str(feedback_id or "").strip()
        if not fid:
            raise ValueError("Thiếu feedback_id.")
        if self._use_postgres() and self.backend_name == "supabase_postgres":
            with self._store._pg_pool.connection() as conn:
                cur = conn.execute("DELETE FROM public.user_feedback WHERE feedback_id = %s", (fid,))
                return cur.rowcount > 0
        with self._lock:
            with sqlite3.connect(str(self._store.sqlite_path), timeout=10.0) as conn:
                cur = conn.execute("DELETE FROM user_feedback WHERE feedback_id = ?", (fid,))
                conn.commit()
                return cur.rowcount > 0
