-- =====================================================================
-- Migration 002: Bảng User, xác thực Email OTP (SMTP) & Phiên đăng nhập
-- Chạy 1 lần trong Supabase Dashboard -> SQL Editor (sau Migration 001)
-- =====================================================================

-- 1. Bảng người dùng chính (mật khẩu CHỈ lưu dạng băm scrypt kèm salt, không lưu mật khẩu gốc)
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
);

CREATE INDEX IF NOT EXISTS idx_app_users_username ON public.app_users (username);
CREATE INDEX IF NOT EXISTS idx_app_users_email ON public.app_users (email);

-- 2. Bảng mã OTP xác thực email (CHỈ lưu mã băm HMAC-SHA256, giới hạn 5 lần nhập sai, hết hạn 10 phút)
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
);

CREATE INDEX IF NOT EXISTS idx_email_otps_lookup
    ON public.email_otps (email, purpose, created_at DESC);

-- 3. Bảng phiên đăng nhập phía server (CHỈ lưu SHA-256 của token, mặc định 30 ngày khớp phiên chat)
CREATE TABLE IF NOT EXISTS public.user_auth_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES public.app_users(user_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_user_auth_sessions_expires
    ON public.user_auth_sessions (expires_at);

-- 4. Bật Row-Level Security (chặn truy cập công khai qua REST publishable key; chỉ backend Postgres xử lý)
ALTER TABLE public.app_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.email_otps ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_auth_sessions ENABLE ROW LEVEL SECURITY;

-- 5. Hàm dọn OTP hết hạn/đã dùng và token đăng nhập quá 30 ngày
CREATE OR REPLACE FUNCTION public.cleanup_expired_auth_data()
RETURNS TABLE (
    deleted_otps INT,
    deleted_tokens INT
)
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_otps INT := 0;
    v_tokens INT := 0;
BEGIN
    DELETE FROM public.email_otps
    WHERE expires_at < NOW() OR used_at IS NOT NULL;
    GET DIAGNOSTICS v_otps = ROW_COUNT;

    DELETE FROM public.user_auth_sessions
    WHERE expires_at < NOW();
    GET DIAGNOSTICS v_tokens = ROW_COUNT;

    RETURN QUERY SELECT v_otps, v_tokens;
END;
$$;
