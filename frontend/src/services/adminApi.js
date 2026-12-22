const API_BASE = import.meta.env.VITE_API_BASE || "/api";
const ADMIN_TOKEN_KEY = "edu_rag_admin_token_v1";

let unauthorizedHandler = null;

export function setAdminUnauthorizedHandler(fn) {
  unauthorizedHandler = typeof fn === "function" ? fn : null;
}

export function getStoredAdminToken() {
  try {
    return window.sessionStorage.getItem(ADMIN_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setStoredAdminToken(token) {
  try {
    if (token) {
      window.sessionStorage.setItem(ADMIN_TOKEN_KEY, token);
    } else {
      window.sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    }
  } catch {
    // Bỏ qua nếu trình duyệt chặn sessionStorage
  }
}

async function requestJson(path, options = {}, requiresAuth = true) {
  const token = requiresAuth ? getStoredAdminToken() : "";
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && requiresAuth && unauthorizedHandler) {
    setStoredAdminToken("");
    unauthorizedHandler();
  }
  if (!res.ok) {
    throw new Error(data.error || `Lỗi máy chủ (${res.status})`);
  }
  return data;
}

export async function adminLogin({ username, password, secretKey }) {
  const data = await requestJson(
    "/admin/auth/login",
    {
      method: "POST",
      body: JSON.stringify({ username, password, secret_key: secretKey }),
    },
    false
  );
  if (data.access_token) {
    setStoredAdminToken(data.access_token);
  }
  return data;
}

export async function adminMe() {
  const token = getStoredAdminToken();
  if (!token) return null;
  try {
    const res = await fetch(`${API_BASE}/admin/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      setStoredAdminToken("");
      return null;
    }
    const data = await res.json().catch(() => ({}));
    return data.status === "OK" ? data.admin : null;
  } catch {
    return null;
  }
}

export async function adminLogout() {
  const token = getStoredAdminToken();
  setStoredAdminToken("");
  if (!token) return;
  try {
    await fetch(`${API_BASE}/admin/auth/logout`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch {
    // Bỏ qua lỗi mạng khi đăng xuất Admin
  }
}

export function fetchAdminOverview() {
  return requestJson("/admin/overview");
}

export function fetchAdminChunks({ lawName = "", status = "", type = "parent", q = "", limit = 25, offset = 0, refresh = false }) {
  const params = new URLSearchParams();
  if (lawName) params.set("law_name", lawName);
  if (status) params.set("status", status);
  if (type) params.set("type", type);
  if (q) params.set("q", q);
  params.set("limit", String(limit));
  params.set("offset", String(offset));
  if (refresh) params.set("refresh", "1");
  return requestJson(`/admin/chunks?${params.toString()}`);
}

export function fetchPendingReviews() {
  return requestJson("/admin/pending-reviews");
}

export function fetchPendingReviewDetail(sessionId) {
  return requestJson(`/admin/pending-reviews/${encodeURIComponent(sessionId)}`);
}

export function analyzeDocumentForIngest(payload) {
  return requestJson("/admin/ingest/analyze", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function submitIngestDecision(payload) {
  return requestJson("/admin/ingest/decision", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchAdminLogs(limit = 100) {
  return requestJson(`/admin/logs?limit=${limit}`);
}

export function rollbackAdminBatch(batchId, adminNote = "") {
  return requestJson("/admin/rollback", {
    method: "POST",
    body: JSON.stringify({ batch_id: batchId, admin_note: adminNote }),
  });
}

export function fetchScheduledExpiries() {
  return requestJson("/admin/scheduled-expiries");
}

export function runScheduledExpiries(todayIso) {
  return requestJson("/admin/scheduled-expiries/run", {
    method: "POST",
    body: JSON.stringify({ today_iso: todayIso }),
  });
}

export function fetchAdminFeedback({
  type = "",
  sourceMode = "",
  reviewStatus = "",
  q = "",
  limit = 40,
  offset = 0,
} = {}) {
  const params = new URLSearchParams();
  if (type) params.set("type", type);
  if (sourceMode) params.set("source_mode", sourceMode);
  if (reviewStatus) params.set("review_status", reviewStatus);
  if (q) params.set("q", q);
  params.set("limit", String(limit));
  params.set("offset", String(offset));
  return requestJson(`/admin/feedback?${params.toString()}`);
}

export function updateAdminFeedbackReview({ feedbackId, reviewStatus, adminNote = "" }) {
  return requestJson("/admin/feedback/review", {
    method: "POST",
    body: JSON.stringify({
      feedback_id: feedbackId,
      review_status: reviewStatus,
      admin_note: adminNote,
    }),
  });
}

export function deleteAdminFeedback(feedbackId) {
  return requestJson(`/admin/feedback/${encodeURIComponent(feedbackId)}`, {
    method: "DELETE",
  });
}

export function fetchAdminOcrStatus() {
  return requestJson("/admin/ocr/status");
}

export function uploadPdfForOcrAndAnalyze(payload) {
  return requestJson("/admin/ingest/ocr-pdf", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updatePendingReviewChunk(payload) {
  return requestJson("/admin/pending-reviews/chunk/update", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function addPendingReviewChunk(payload) {
  return requestJson("/admin/pending-reviews/chunk/add", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deletePendingReviewChunk(payload) {
  return requestJson("/admin/pending-reviews/chunk/delete", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateQdrantChunk(payload) {
  return requestJson("/admin/chunks/update", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function addQdrantChunk(payload) {
  return requestJson("/admin/chunks/add", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteQdrantChunk(payload) {
  return requestJson("/admin/chunks/delete", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
