const API_BASE = import.meta.env.VITE_API_BASE || "/api";

async function requestJson(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Lỗi máy chủ (${res.status})`);
  }
  return data;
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
