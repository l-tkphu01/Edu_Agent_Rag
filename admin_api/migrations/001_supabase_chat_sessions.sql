-- =====================================================================
-- Migration 001: Lưu trữ phiên chat lâu dài & tự xóa sau 30 ngày
-- Chạy 1 lần trong Supabase Dashboard -> SQL Editor
-- =====================================================================

-- 1. Bảng lưu giao diện & ngữ cảnh phiên chat cho người dùng đã đăng nhập
--    (Khách chưa đăng nhập chỉ lưu ở localStorage trên thiết bị riêng, KHÔNG ghi vào bảng này)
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
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_activity
    ON public.chat_sessions (user_id, last_activity_at DESC);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_last_activity
    ON public.chat_sessions (last_activity_at);

-- 2. Bật Row-Level Security (RLS) để mỗi người dùng chỉ xem/sửa/xóa phiên của chính mình
--    (Backend Python dùng kết nối Postgres trực tiếp vẫn lọc thêm WHERE user_id = ?)
ALTER TABLE public.chat_sessions ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users manage own chat sessions" ON public.chat_sessions;
CREATE POLICY "Users manage own chat sessions"
    ON public.chat_sessions
    FOR ALL
    USING (auth.uid()::text = user_id)
    WITH CHECK (auth.uid()::text = user_id);

-- 3. Hàm tự động xóa phiên KHÔNG có lượt chat mới sau N ngày (mặc định 30 ngày)
--    Đồng thời dọn luôn các bảng checkpoint chính thức của LangGraph PostgresSaver nếu đã setup()
CREATE OR REPLACE FUNCTION public.cleanup_inactive_chat_sessions(retention_days INT DEFAULT 30)
RETURNS TABLE (
    deleted_sessions INT,
    deleted_checkpoints INT
)
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    cutoff_ts TIMESTAMPTZ := NOW() - make_interval(days => GREATEST(1, retention_days));
    expired_ids TEXT[];
    v_deleted_sessions INT := 0;
    v_deleted_checkpoints INT := 0;
BEGIN
    -- Lấy toàn bộ session_id quá hạn 30 ngày không phát sinh lượt chat mới
    SELECT COALESCE(array_agg(session_id), ARRAY[]::TEXT[])
    INTO expired_ids
    FROM public.chat_sessions
    WHERE last_activity_at < cutoff_ts;

    IF array_length(expired_ids, 1) IS NOT NULL THEN
        -- Xóa dữ liệu phiên chat ứng dụng
        DELETE FROM public.chat_sessions
        WHERE session_id = ANY(expired_ids);
        GET DIAGNOSTICS v_deleted_sessions = ROW_COUNT;

        -- Dọn sạch checkpoint LangGraph theo thread_id tương ứng (chỉ chạy nếu bảng tồn tại)
        IF to_regclass('public.checkpoint_writes') IS NOT NULL THEN
            DELETE FROM public.checkpoint_writes WHERE thread_id = ANY(expired_ids);
        END IF;
        IF to_regclass('public.checkpoint_blobs') IS NOT NULL THEN
            DELETE FROM public.checkpoint_blobs WHERE thread_id = ANY(expired_ids);
        END IF;
        IF to_regclass('public.checkpoints') IS NOT NULL THEN
            DELETE FROM public.checkpoints WHERE thread_id = ANY(expired_ids);
            GET DIAGNOSTICS v_deleted_checkpoints = ROW_COUNT;
        END IF;
    END IF;

    RETURN QUERY SELECT v_deleted_sessions, v_deleted_checkpoints;
END;
$$;

-- 4. Lịch chạy tự động mỗi ngày lúc 03:00 UTC bằng pg_cron trên Supabase (bật extension pg_cron trước)
-- CREATE EXTENSION IF NOT EXISTS pg_cron;
-- SELECT cron.schedule(
--     'cleanup-edu-rag-sessions-30d',
--     '0 3 * * *',
--     $$SELECT public.cleanup_inactive_chat_sessions(30);$$
-- );
