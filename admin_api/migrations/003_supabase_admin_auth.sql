-- =====================================================================
-- Migration 003: Bảng Tài khoản Admin & Phiên đăng nhập Admin bảo mật cao
-- Chạy 1 lần trong Supabase Dashboard -> SQL Editor (sau Migration 001 & 002)
-- =====================================================================

-- 1. Bảng tài khoản Admin tách biệt hoàn toàn với người dùng thường (app_users)
--    Cả password_hash lẫn secret_key_hash ĐỀU chỉ lưu dạng băm scrypt kèm salt 16 byte ngẫu nhiên.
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
);

CREATE INDEX IF NOT EXISTS idx_admin_accounts_username ON public.admin_accounts (username);

-- 2. Bảng phiên đăng nhập Admin (chỉ lưu SHA-256 của token 384-bit, hết hạn ngắn 12 giờ)
CREATE TABLE IF NOT EXISTS public.admin_sessions (
    token_hash TEXT PRIMARY KEY,
    admin_id UUID NOT NULL REFERENCES public.admin_accounts(admin_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_admin_sessions_expires ON public.admin_sessions (expires_at);

-- 3. Bật Row-Level Security chặn truy cập công khai qua REST publishable key
ALTER TABLE public.admin_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.admin_sessions ENABLE ROW LEVEL SECURITY;

-- 4. Hàm dọn các phiên đăng nhập Admin đã hết hạn
CREATE OR REPLACE FUNCTION public.cleanup_expired_admin_sessions()
RETURNS INT
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_deleted INT := 0;
BEGIN
    DELETE FROM public.admin_sessions
    WHERE expires_at < NOW();
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    RETURN v_deleted;
END;
$$;
