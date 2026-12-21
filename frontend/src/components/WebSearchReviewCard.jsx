import React, { useState } from "react";

const STATUS_BADGE_MAP = {
  sufficient: { label: "Đủ căn cứ", cls: "ok" },
  partial: { label: "Bổ sung một phần", cls: "warn" },
  insufficient: { label: "Chưa đủ căn cứ", cls: "muted" },
  error: { label: "Lỗi tra cứu", cls: "err" },
};

/**
 * Thẻ chọn lại danh sách câu hỏi đã phân loại để tra cứu sâu Internet (tương tự luồng Node 1 -> Node 2).
 * Mặc định không tick câu nào: người dùng tự chọn đúng các câu cần tìm web, không tự động search cả list.
 */
export function WebSearchReviewCard({
  items = [],
  submitting = false,
  onConfirm,
  onCancel,
}) {
  const [selectedIds, setSelectedIds] = useState([]);

  const toggleItem = (taskId) => {
    if (submitting) return;
    setSelectedIds((prev) =>
      prev.includes(taskId) ? prev.filter((id) => id !== taskId) : [...prev, taskId]
    );
  };

  const selectedItems = items.filter((it) => selectedIds.includes(it.task_id));
  const canConfirm = selectedItems.length > 0 && !submitting;

  return (
    <div
      className="review-card"
      style={{
        marginTop: 10,
        padding: "12px 14px",
        border: "1.5px solid var(--blue-200)",
        borderRadius: 12,
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
      role="region"
      aria-label="Chọn câu hỏi cần tra cứu sâu Internet"
    >
      <div className="review-head">
        <div className="review-title">Chọn các câu hỏi cần tra cứu sâu Internet</div>
        <div className="review-anchor">
          Chỉ tìm trên 5 nguồn: vbpl.vn, congbao.chinhphu.vn, moj.gov.vn, thuvienphapluat.vn, luatvietnam.vn · kèm [MỚI NHẤT]
        </div>
      </div>

      <div className="review-list">
        {items.map((item, idx) => {
          const isChecked = selectedIds.includes(item.task_id);
          const statusMeta = STATUS_BADGE_MAP[item.answer_status] || STATUS_BADGE_MAP.insufficient;
          return (
            <div
              key={item.task_id}
              className={`review-row ${isChecked ? "is-selected" : "is-muted"}`}
              style={{ cursor: submitting ? "default" : "pointer", alignItems: "flex-start" }}
              onClick={() => toggleItem(item.task_id)}
            >
              <button
                type="button"
                role="checkbox"
                aria-checked={isChecked}
                aria-label={`Chọn câu ${idx + 1} để tra cứu web`}
                className={`review-check ${isChecked ? "checked" : ""}`}
                onClick={(e) => {
                  e.stopPropagation();
                  toggleItem(item.task_id);
                }}
                disabled={submitting}
              >
                {isChecked && (
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path
                      d="M5 12.5L9.5 17L19 7"
                      stroke="currentColor"
                      strokeWidth="3.2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                )}
              </button>
              <span className="review-idx">{idx + 1}.</span>
              <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 4 }}>
                <div style={{ fontSize: 13.4, lineHeight: 1.45, color: "var(--ink)" }}>
                  {item.q_main}
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                  <span className={`status-pill ${statusMeta.cls}`}>{statusMeta.label}</span>
                  {item.needs_web_search && (
                    <span className="status-pill warn">Nên tra cứu web</span>
                  )}
                  {item.hasWebResult && (
                    <span className="status-pill verify">Đã có kết quả web</span>
                  )}
                </div>
              </div>
            </div>
          );
        })}
      </div>

      <div className="review-actions">
        <span className="review-hint">
          Đã chọn {selectedItems.length} / {items.length} câu hỏi
        </span>
        <div className="review-btns">
          <button
            type="button"
            className="btn-sm cancel"
            onClick={onCancel}
            disabled={submitting}
          >
            Hủy
          </button>
          <button
            type="button"
            className={`btn-sm ok ${canConfirm ? "" : "is-dimmed"}`}
            onClick={() => onConfirm(selectedItems)}
            disabled={!canConfirm}
          >
            {submitting
              ? "Đang tìm web…"
              : `Tìm web (${selectedItems.length} câu đã chọn)`}
          </button>
        </div>
      </div>
    </div>
  );
}
