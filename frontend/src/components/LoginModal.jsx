import React, { useState } from "react";
import { authLogin, authSignup } from "../services/sessionApi";

export function LoginModal({ open, supabaseReady, onClose, onAuthenticated }) {
  const [mode, setMode] = useState("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");

  if (!open) return null;

  const handleFormSubmit = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    setError("");
    setInfo("");
    try {
      if (mode === "signup") {
        const res = await authSignup(email.trim(), password);
        if (res.needs_email_confirm || !res.access_token) {
          setInfo("Đăng ký thành công! Vui lòng xác nhận email rồi quay lại đăng nhập.");
          setMode("login");
          setSubmitting(false);
          return;
        }
        onAuthenticated({ accessToken: res.access_token, user: res.user });
      } else {
        const res = await authLogin(email.trim(), password);
        onAuthenticated({ accessToken: res.access_token, user: res.user });
      }
      setPassword("");
    } catch (err) {
      setError(err.message || "Không thể xác thực tài khoản.");
    } finally {
      setSubmitting(false);
    }
  };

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
      <form className="modal-card" onSubmit={handleFormSubmit}>
        <div>
          <h3 id="loginTitle">{mode === "signup" ? "Đăng ký tài khoản" : "Đăng nhập LuậtGD"}</h3>
          <div style={{ fontSize: 12.6, color: "var(--ink-muted)", marginTop: 4 }}>
            Đồng bộ lịch sử & phiên chat trên Supabase PostgreSQL (tự xóa sau 30 ngày không hoạt động).
          </div>
        </div>

        {!supabaseReady && (
          <div className="review-error" style={{ background: "#fffbeb", borderColor: "#fde68a", color: "#92400e" }}>
            Máy chủ chưa cấu hình Supabase (.env). Bạn vẫn có thể dùng chế độ Khách (lưu riêng trong localStorage của máy này, tự xóa sau 30 ngày).
          </div>
        )}

        <div style={{ display: "flex", gap: 6 }}>
          <button
            type="button"
            className={`btn-sm ${mode === "login" ? "ok" : ""}`}
            onClick={() => {
              setMode("login");
              setError("");
            }}
          >
            Đăng nhập
          </button>
          <button
            type="button"
            className={`btn-sm ${mode === "signup" ? "ok" : ""}`}
            onClick={() => {
              setMode("signup");
              setError("");
            }}
          >
            Đăng ký
          </button>
        </div>

        <label className="field">
          Email
          <input
            type="email"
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
            value={password}
            minLength={6}
            placeholder="Tối thiểu 6 ký tự"
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>

        {error && <div className="review-error">{error}</div>}
        {info && (
          <div className="review-error" style={{ background: "#ecfdf5", borderColor: "#a7f3d0", color: "#065f46" }}>
            {info}
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4 }}>
          <button type="button" className="btn-sm" onClick={onClose} disabled={submitting}>
            Dùng khách (trên máy)
          </button>
          <button type="submit" className="btn-sm ok" disabled={submitting}>
            {submitting ? "Đang xử lý…" : mode === "signup" ? "Tạo tài khoản" : "Đăng nhập"}
          </button>
        </div>
      </form>
    </div>
  );
}
