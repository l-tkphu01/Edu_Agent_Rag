import React, { useState } from "react";

export function LoginModal({ open, onClose, onSubmit }) {
  const [email, setEmail] = useState("minh.nguyen@hcmue.edu.vn");
  const [password, setPassword] = useState("••••••••");

  if (!open) return null;

  const handleFormSubmit = (e) => {
    e.preventDefault();
    onSubmit(email.trim() || "user@edu.vn");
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
          <h3 id="loginTitle">Đăng nhập LuậtGD</h3>
          <div style={{ fontSize: 12.6, color: "var(--ink-muted)", marginTop: 4 }}>
            Lưu lịch sử tra cứu và các căn cứ pháp lý của bạn.
          </div>
        </div>
        <label className="field">
          Email / Tên đăng nhập
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
        </label>
        <label className="field">
          Mật khẩu
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4 }}>
          <button type="button" className="btn-sm" onClick={onClose}>
            Để sau
          </button>
          <button type="submit" className="btn-sm ok">
            Đăng nhập
          </button>
        </div>
      </form>
    </div>
  );
}
