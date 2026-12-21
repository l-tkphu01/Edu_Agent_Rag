const API_BASE = import.meta.env.VITE_API_BASE || "/api";
export const GUEST_RETENTION_DAYS = 30;
const GUEST_RETENTION_MS = GUEST_RETENTION_DAYS * 86400 * 1000;

/**
 * Tự động loại bỏ các phiên chat Khách không hoạt động quá 30 ngày trong localStorage.
 * (Giữ lại các phiên mẫu demo có isDemo=true hoặc còn hạn <= 30 ngày.)
 */
export function pruneExpiredGuestSessions(sessions) {
  const now = Date.now();
  return (Array.isArray(sessions) ? sessions : []).filter((s) => {
    if (!s || typeof s !== "object") return false;
    if (s.isDemo) return true;
    const ts = typeof s.lastActivityAt === "number" ? s.lastActivityAt : Date.parse(s.lastActivityAt || "");
    if (!Number.isFinite(ts)) return true;
    return now - ts <= GUEST_RETENTION_MS;
  });
}

function authHeaders(accessToken) {
  const headers = { "Content-Type": "application/json" };
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }
  return headers;
}

export async function fetchStorageStatus() {
  try {
    const resp = await fetch(`${API_BASE}/chat/storage-status`);
    if (!resp.ok) return null;
    return await resp.json();
  } catch {
    return null;
  }
}

export async function authRegister({ fullName, username, email, password }) {
  const resp = await fetch(`${API_BASE}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      full_name: fullName,
      username,
      email,
      password,
    }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data.status !== "OTP_SENT") {
    throw new Error(data.error || "Đăng ký tài khoản thất bại.");
  }
  return data;
}

export async function authVerifyOtp({ email, otpCode }) {
  const resp = await fetch(`${API_BASE}/auth/verify-otp`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, otp_code: otpCode }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data.status !== "OK") {
    throw new Error(data.error || "Xác thực mã OTP thất bại.");
  }
  return data;
}

export async function authResendOtp(email) {
  const resp = await fetch(`${API_BASE}/auth/resend-otp`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data.status !== "OTP_SENT") {
    throw new Error(data.error || "Không gửi lại được mã OTP.");
  }
  return data;
}

export async function authLogin(identifier, password) {
  const resp = await fetch(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ identifier, password }),
  });
  const data = await resp.json().catch(() => ({}));
  if (resp.status === 403 && data.status === "NEEDS_OTP") {
    const err = new Error(data.error || "Tài khoản chưa xác thực email bằng mã OTP.");
    err.needsOtp = true;
    err.email = data.email || "";
    throw err;
  }
  if (!resp.ok || data.status !== "OK") {
    throw new Error(data.error || "Tên đăng nhập/email hoặc mật khẩu không đúng.");
  }
  return data;
}

export async function authMe(accessToken) {
  if (!accessToken) return null;
  const resp = await fetch(`${API_BASE}/auth/me`, {
    headers: authHeaders(accessToken),
  });
  if (!resp.ok) return null;
  const data = await resp.json().catch(() => ({}));
  return data.status === "OK" ? data.user : null;
}

export async function authLogout(accessToken) {
  if (!accessToken) return;
  try {
    await fetch(`${API_BASE}/auth/logout`, {
      method: "POST",
      headers: authHeaders(accessToken),
    });
  } catch {
    // Bỏ qua lỗi mạng khi đăng xuất phía client
  }
}

export async function listCloudSessions(accessToken) {
  const resp = await fetch(`${API_BASE}/sessions`, {
    headers: authHeaders(accessToken),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data.status !== "OK") {
    throw new Error(data.error || "Không tải được danh sách phiên từ Supabase.");
  }
  return data.items || [];
}

export async function saveCloudSession(accessToken, sessionObj, realDocsSubset = {}) {
  if (!accessToken || !sessionObj?.id) return null;
  const resp = await fetch(`${API_BASE}/sessions/${encodeURIComponent(sessionObj.id)}`, {
    method: "PUT",
    headers: authHeaders(accessToken),
    body: JSON.stringify({
      title: sessionObj.title || "Cuộc trò chuyện mới",
      contextDocs: sessionObj.contextDocs || [],
      messages: sessionObj.messages || [],
      realDocs: realDocsSubset,
      conversation_summary: sessionObj.conversationSummary ?? "",
      conversation_history: sessionObj.conversationHistory ?? [],
    }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data.status !== "OK") {
    throw new Error(data.error || "Không lưu được phiên lên Supabase.");
  }
  return data.session;
}

export async function deleteCloudSession(accessToken, sessionId) {
  if (!accessToken || !sessionId) return false;
  const resp = await fetch(`${API_BASE}/sessions/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
    headers: authHeaders(accessToken),
  });
  const data = await resp.json().catch(() => ({}));
  return resp.ok && data.status === "OK";
}
