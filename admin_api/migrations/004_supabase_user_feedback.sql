-- =====================================================================
-- Migration 004: Bảng Đánh giá Hữu ích & Góp ý Rà soát từ người dùng
-- Chạy tự động bởi Backend (hoặc chạy tay trong Supabase SQL Editor)
-- Lưu cả đánh giá Hữu ích và Góp ý cho Local Retrieve lẫn Web Search,
-- kèm snapshot các Parent Chunk / Nguồn web trích xuất để Admin đối chiếu.
-- =====================================================================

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
);

CREATE INDEX IF NOT EXISTS idx_user_feedback_type_created
    ON public.user_feedback (feedback_type, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_user_feedback_status_created
    ON public.user_feedback (review_status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_user_feedback_source_created
    ON public.user_feedback (source_mode, created_at DESC);

ALTER TABLE public.user_feedback ENABLE ROW LEVEL SECURITY;
