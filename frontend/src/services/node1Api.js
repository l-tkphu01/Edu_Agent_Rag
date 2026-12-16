const API_BASE = import.meta.env.VITE_API_BASE || "/api";

/**
 * Tạo mã định danh duy nhất cho mỗi lượt gọi Node 1 để có thể hủy chính xác.
 */
export function createRequestId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `req-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
}

/**
 * Gọi Node 1 (1_nodeQueryRewrite) thật qua backend LangGraph.
 * Hỗ trợ hủy tức thì bằng AbortSignal từ nút Tạm dừng.
 */
export async function runNode1QueryRewrite({ userQuery, requestId, signal, useMock = false }) {
  const response = await fetch(`${API_BASE}/test/1_nodeQueryRewrite`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_query: userQuery,
      _use_mock: useMock,
      request_id: requestId,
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
 * Báo backend ngắt ngay request đang chạy (không lưu lại dữ liệu nào).
 */
export async function cancelNode1Request(requestId) {
  if (!requestId) return;
  try {
    await fetch(`${API_BASE}/test/1_nodeQueryRewrite/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_id: requestId }),
      keepalive: true,
    });
  } catch {
    // Client đã abort hoặc mạng ngắt — không hiển thị lỗi phụ khi người dùng chủ động dừng
  }
}

/**
 * Gửi danh sách đã chỉnh sửa / thêm / xóa hoặc Hủy truy vấn lên endpoint review của Node 1.
 */
export async function submitNode1Review({ action, aiItems, items, userNote }) {
  const response = await fetch(`${API_BASE}/test/1_nodeQueryRewrite/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      action,
      ai_items: aiItems,
      items,
      user_note: userNote,
    }),
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.status !== "PASS") {
    throw new Error(data.error || "Không thể xác nhận danh sách yêu cầu.");
  }
  return data.review_result;
}
