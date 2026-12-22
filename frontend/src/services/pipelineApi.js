const API_BASE = import.meta.env.VITE_API_BASE || "/api";

/**
 * Tạo mã định danh duy nhất cho mỗi lượt gọi để nút Tạm dừng hủy đúng request đang chạy.
 */
export function createPipelineRequestId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `req-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
}

/**
 * Gọi Node 1 kèm conversation_summary của sessionId hiện tại.
 */
export async function runChatRewrite({
  sessionId,
  userQuery,
  requestId,
  signal,
  useMock = false,
  accessToken = "",
  isGuest = true,
  guestConversationSummary = "",
  guestConversationHistory = [],
}) {
  const headers = { "Content-Type": "application/json" };
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }
  const response = await fetch(`${API_BASE}/chat/rewrite`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      session_id: sessionId,
      user_query: userQuery,
      request_id: requestId,
      _use_mock: useMock,
      is_guest: isGuest,
      guest_conversation_summary: isGuest ? guestConversationSummary : "",
      guest_conversation_history: isGuest ? guestConversationHistory : [],
    }),
    signal,
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || `Lỗi máy chủ (${response.status})`);
  }
  return data;
}

/**
 * Chạy luồng thật 2 -> 3 -> 6 -> 10c -> 10a sau khi người dùng xác nhận danh sách ở UI1.
 */
export async function runChatExecute({
  sessionId,
  turnId,
  userQuery,
  aiItems,
  items,
  userNote = "",
  requestId,
  signal,
  useMock = false,
  accessToken = "",
  isGuest = true,
  guestConversationSummary = "",
  guestConversationHistory = [],
}) {
  const headers = { "Content-Type": "application/json" };
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }
  const response = await fetch(`${API_BASE}/chat/execute`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      session_id: sessionId,
      turn_id: turnId,
      user_query: userQuery,
      action: "confirm",
      ai_items: aiItems,
      items,
      user_note: userNote,
      request_id: requestId,
      _use_mock: useMock,
      is_guest: isGuest,
      guest_conversation_summary: isGuest ? guestConversationSummary : "",
      guest_conversation_history: isGuest ? guestConversationHistory : [],
    }),
    signal,
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || `Lỗi chạy pipeline (${response.status})`);
  }
  return data;
}

/**
 * Báo backend ngắt request đang chạy (không lưu conversation_summary).
 */
export async function runChatWebSearch({
  query,
  taskId = "",
  sessionId = "",
  useMock = false,
  signal,
}) {
  const response = await fetch(`${API_BASE}/chat/web-search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      query,
      task_id: taskId,
      session_id: sessionId,
      _use_mock: useMock,
    }),
    signal,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.status !== "OK") {
    throw new Error(data.error || `Không thể tra cứu web (HTTP ${response.status}).`);
  }
  return data;
}

export async function submitChatFeedback({
  feedbackType,
  sourceMode = "local",
  question = "",
  answerText = "",
  extractedChunks = [],
  sessionId = "",
  turnId = "",
  taskId = "",
  userComment = "",
  accessToken = "",
}) {
  const headers = { "Content-Type": "application/json" };
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }
  const response = await fetch(`${API_BASE}/chat/feedback`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      feedback_type: feedbackType,
      source_mode: sourceMode,
      question,
      answer_text: answerText,
      extracted_chunks: extractedChunks,
      session_id: sessionId,
      turn_id: turnId,
      task_id: taskId,
      user_comment: userComment,
    }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || `Không thể gửi góp ý (HTTP ${response.status}).`);
  }
  return data;
}

export async function cancelChatRequest(requestId) {
  if (!requestId) return;
  try {
    await fetch(`${API_BASE}/chat/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_id: requestId }),
      keepalive: true,
    });
  } catch {
    // Client đã abort chủ động nên bỏ qua lỗi phụ
  }
}

/**
 * Chuyển public_source_path (/public/laws/...) thành URL PDF an toàn qua backend /api/public/laws/...
 */
export function buildPdfUrl(publicSourcePath) {
  const raw = String(publicSourcePath || "").trim().replace(/\\/g, "/");
  if (!raw || !raw.toLowerCase().endsWith(".pdf")) return "";
  const normalized = raw.startsWith("/") ? raw : `/${raw}`;
  if (!normalized.startsWith("/public/laws/") && !normalized.startsWith("/laws/")) return "";
  return `${API_BASE}${normalized}`;
}

function formatStatusLabel(rawStatus) {
  if (rawStatus === "active") return "Còn hiệu lực";
  if (rawStatus === "amended") return "Đã sửa đổi / cập nhật";
  if (rawStatus === "expired") return "Hết hiệu lực";
  return rawStatus || "Đang đối chiếu";
}

function safeExternalUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (s.startsWith("https://") || s.startsWith("http://")) return s;
  return "";
}

/**
 * Tạo khóa duy nhất cho 1 trích dẫn thật từ Node 6 để ReferenceDrawer tô đúng viền cam đoạn trích.
 */
export function getCitationKey(citation) {
  const cid = String(citation?.chunk_id || "unknown");
  const start = Number.isInteger(citation?.quote_char_start) ? citation.quote_char_start : -1;
  const end = Number.isInteger(citation?.quote_char_end) ? citation.quote_char_end : -1;
  return `${cid}::${start}:${end}`;
}

/**
 * Chuyển citation thật của Node 6 thành object doc chuẩn cho ReferenceDrawer và Sidebar.
 */
export function mapCitationToDoc(citation) {
  const citeKey = getCitationKey(citation);
  const locationParts = [citation.article, citation.clause, citation.point].filter(Boolean);
  const pdfUrl = buildPdfUrl(citation.public_source_path);
  return {
    id: citeKey,
    chunkId: citation.chunk_id || "",
    isReal: true,
    shortLabel: citation.short_label || citation.article || citation.chunk_id || "Trích dẫn",
    docName: citation.law_name || citation.original_law_name || "Văn bản pháp luật",
    docCode: citation.doc_code || "",
    article: citation.article || citation.law_clause_title || citation.chunk_id || "",
    locationTag: locationParts.join(" › ") || citation.short_label || "",
    status: formatStatusLabel(citation.status),
    issuedDate: citation.issue_date || "",
    sourceStage: citation.source_stage || "",
    replacedFromChunkId: citation.replaced_from_chunk_id || null,
    parentText: String(citation.parent_text || ""),
    quoteSnippet: String(citation.quote_snippet || ""),
    quoteVerified: Boolean(citation.quote_verified),
    quoteStart: Number.isInteger(citation.quote_char_start) ? citation.quote_char_start : -1,
    quoteEnd: Number.isInteger(citation.quote_char_end) ? citation.quote_char_end : -1,
    pdfUrl,
    sourceUrl: safeExternalUrl(citation.source_url),
  };
}
