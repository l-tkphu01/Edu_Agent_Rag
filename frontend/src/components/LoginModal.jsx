import React, { useEffect, useState } from "react";
import { authLogin, authRegister, authResendOtp, authVerifyOtp } from "../services/sessionApi";

export function LoginModal({ open, supabaseReady, smtpReady, onClose, onAuthenticated }) {
  const [mode, setMode] = useState("login"); // login | register | verify_otp
  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [otpCode, setOtpCode] = useState("");
  const [cooldownSec, setCooldownSec] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  useEffect(() => {
    if (cooldownSec <= 0) return undefined;
    const timer = setInterval(() => {
      setCooldownSec((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);
    return () => clearInterval(timer);
  }, [cooldownSec]);

  if (!open) return null;

  const switchMode = (nextMode) => {
    setMode(nextMode);
    setError("");
    setInfo("");
  };

  const handleLoginSubmit = async () => {
    try {
      const res = await authLogin(identifier.trim(), password);
      setPassword("");
      onAuthenticated({ accessToken: res.access_token, user: res.user });
    } catch (err) {
      if (err.needsOtp && err.email) {
        setEmail(err.email);
        setOtpCode("");
        setMode("verify_otp");
        setInfo("Tài khoản chưa xác thực email. Vui lòng nhập mã OTP 6 số hoặc bấm Gửi lại mã.");
        setError("");
        return;
      }
      setError(err.message || "Không thể đăng nhập.");
    }
  };

  const handleRegisterSubmit = async () => {
    if (password !== confirmPassword) {
      setError("Mật khẩu xác nhận không khớp.");
      return;
    }
    const cleanEmail = email.trim().toLowerCase();
    const res = await authRegister({
      fullName: fullName.trim(),
      username: username.trim().toLowerCase(),
      email: cleanEmail,
      password,
    });
    setEmail(res.email || cleanEmail);
    setOtpCode("");
    setCooldownSec(res.resend_cooldown_sec || 60);
    setMode("verify_otp");
    setInfo(`Đã gửi mã OTP 6 số tới ${res.email || cleanEmail}. Mã có hiệu lực trong 10 phút.`);
    setPassword("");
    setConfirmPassword("");
  };

  const handleVerifyOtpSubmit = async () => {
    const cleanCode = otpCode.replace(/\D/g, "").slice(0, 6);
    if (cleanCode.length !== 6) {
      setError("Vui lòng nhập đủ 6 chữ số OTP.");
      return;
    }
    const res = await authVerifyOtp({ email: email.trim().toLowerCase(), otpCode: cleanCode });
    setOtpCode("");
    onAuthenticated({ accessToken: res.access_token, user: res.user });
  };

  const handleResendOtp = async () => {
    if (cooldownSec > 0 || submitting) return;
    setSubmitting(true);
    setError("");
    setInfo("");
    try {
      const res = await authResendOtp(email.trim().toLowerCase());
      setCooldownSec(res.resend_cooldown_sec || 60);
      setInfo(`Đã gửi lại mã OTP mới tới ${res.email || email}.`);
    } catch (err) {
      setError(err.message || "Không thể gửi lại mã OTP.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleFormSubmit = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    setError("");
    setInfo("");
    try {
      if (mode === "register") {
        await handleRegisterSubmit();
      } else if (mode === "verify_otp") {
        await handleVerifyOtpSubmit();
      } else {
        await handleLoginSubmit();
      }
    } catch (err) {
      setError(err.message || "Không thể xử lý yêu cầu xác thực.");
    } finally {
      setSubmitting(false);
    }
  };

  const titleText =
    mode === "register"
      ? "Đăng ký tài khoản LuậtGD"
      : mode === "verify_otp"
        ? "Xác thực Email (OTP)"
        : "Đăng nhập LuậtGD";

  const submitLabel = submitting
    ? "Đang xử lý…"
    : mode === "register"
      ? "Đăng ký & gửi mã OTP"
      : mode === "verify_otp"
        ? "Xác nhận OTP"
        : "Đăng nhập";

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="loginTitle"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <form
        className="modal-card"
        style={{ maxHeight: "90vh", overflowY: "auto" }}
        onSubmit={handleFormSubmit}
      >
        <div>
          <h3 id="loginTitle">{titleText}</h3>
          <div style={{ fontSize: 12.6, color: "var(--ink-muted)", marginTop: 4 }}>
            Đồng bộ lịch sử và phiên chat trên Supabase PostgreSQL (tự xóa sau 30 ngày không hoạt động).
          </div>
        </div>

        {!supabaseReady && (
          <div
            className="review-error"
            style={{ background: "#fffbeb", borderColor: "#fde68a", color: "#92400e" }}
          >
            Máy chủ chưa kết nối Supabase PostgreSQL (.env). Dữ liệu tài khoản thử nghiệm hiện lưu trên
            SQLite cục bộ; bạn vẫn có thể dùng chế độ Khách (localStorage trên máy này).
          </div>
        )}

        {!smtpReady && (mode === "register" || mode === "verify_otp") && (
          <div
            className="review-error"
            style={{ background: "#fffbeb", borderColor: "#fde68a", color: "#92400e" }}
          >
            Máy chủ chưa cấu hình SMTP (<code>SMTP_HOST</code>, <code>SMTP_USER</code>,{" "}
            <code>SMTP_PASSWORD</code>) trong <code>.env</code> nên chưa thể gửi email OTP thật.
          </div>
        )}

        {mode !== "verify_otp" && (
          <div style={{ display: "flex", gap: 6 }}>
            <button
              type="button"
              className={`btn-sm ${mode === "login" ? "ok" : ""}`}
              onClick={() => switchMode("login")}
            >
              Đăng nhập
            </button>
            <button
              type="button"
              className={`btn-sm ${mode === "register" ? "ok" : ""}`}
              onClick={() => switchMode("register")}
            >
              Đăng ký
            </button>
          </div>
        )}

        {mode === "login" && (
          <>
            <label className="field">
              Tên đăng nhập hoặc Email
              <input
                type="text"
                autoComplete="username"
                value={identifier}
                placeholder="nguyen.vana hoặc ban@truong.edu.vn"
                onChange={(e) => setIdentifier(e.target.value)}
                required
              />
            </label>
            <label className="field">
              Mật khẩu
              <input
                type="password"
                autoComplete="current-password"
                value={password}
                minLength={6}
                placeholder="Nhập mật khẩu"
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </label>
          </>
        )}

        {mode === "register" && (
          <>
            <label className="field">
              Họ và tên
              <input
                type="text"
                autoComplete="name"
                value={fullName}
                minLength={2}
                maxLength={100}
                placeholder="Nguyễn Văn A"
                onChange={(e) => setFullName(e.target.value)}
                required
              />
            </label>
            <label className="field">
              Tên đăng nhập
              <input
                type="text"
                autoComplete="username"
                value={username}
                minLength={3}
                maxLength={32}
                pattern="[a-zA-Z0-9._-]{3,32}"
                placeholder="nguyenvana (3–32 ký tự: a-z, 0-9, . _ -)"
                onChange={(e) => setUsername(e.target.value.toLowerCase())}
                required
              />
            </label>
            <label className="field">
              Email nhận mã OTP
              <input
                type="email"
                autoComplete="email"
                value={email}
                placeholder="ban@truong.edu.vn"
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </label>
            <label className="field">
              Mật khẩu
              <input
                type="password"
                autoComplete="new-password"
                value={password}
                minLength={6}
                maxLength={128}
                placeholder="Tối thiểu 6 ký tự"
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </label>
            <label className="field">
              Xác nhận mật khẩu
              <input
                type="password"
                autoComplete="new-password"
                value={confirmPassword}
                minLength={6}
                maxLength={128}
                placeholder="Nhập lại mật khẩu"
                onChange={(e) => setConfirmPassword(e.target.value)}
                required
              />
            </label>
          </>
        )}

        {mode === "verify_otp" && (
          <>
            <div style={{ fontSize: 13, color: "var(--ink-soft)" }}>
              Nhập mã gồm 6 chữ số đã gửi tới <strong>{email}</strong>:
            </div>
            <label className="field">
              Mã OTP (6 chữ số)
              <input
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={otpCode}
                placeholder="000000"
                onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                style={{
                  textAlign: "center",
                  fontSize: 22,
                  letterSpacing: "0.35em",
                  fontWeight: 700,
                }}
                required
              />
            </label>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <button
                type="button"
                className="btn-sm"
                onClick={handleResendOtp}
                disabled={cooldownSec > 0 || submitting}
              >
                {cooldownSec > 0 ? `Gửi lại mã (${cooldownSec}s)` : "Gửi lại mã OTP"}
              </button>
              <button
                type="button"
                className="btn-sm"
                onClick={() => switchMode("login")}
                disabled={submitting}
              >
                Quay lại đăng nhập
              </button>
            </div>
          </>
        )}

        {error && <div className="review-error">{error}</div>}
        {info && (
          <div
            className="review-error"
            style={{ background: "#ecfdf5", borderColor: "#a7f3d0", color: "#065f46" }}
          >
            {info}
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4 }}>
          <button type="button" className="btn-sm" onClick={onClose} disabled={submitting}>
            Dùng khách (trên máy)
          </button>
          <button type="submit" className="btn-sm ok" disabled={submitting}>
            {submitLabel}
          </button>
        </div>
      </form>
    </div>
  );
}
