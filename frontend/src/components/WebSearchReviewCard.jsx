import React, { useState } from "react";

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
      className="review-card web-review-card"
      role="region"
      aria-label="Chọn câu hỏi cần tra cứu sâu Internet"
    >
      <div className="review-head">
        <div className="review-title">Chọn các câu hỏi cần tra cứu sâu Internet</div>
      </div>

      <div className="review-list">
        {items.map((item, idx) => {
          const isChecked = selectedIds.includes(item.task_id);
          return (
            <div
              key={item.task_id}
              className={`review-row web-review-row ${isChecked ? "is-selected" : "is-muted"} ${
                submitting ? "is-busy" : ""
              }`}
              onClick={() => toggleItem(item.task_id)}
            >
              <button
                type="button"
                role="checkbox"
                aria-checked={isChecked}
                aria-label={`Chọn câu ${idx + 1} để tra cứu sâu Internet`}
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
              <div className="web-review-body">
                <div className="web-review-q">{item.q_main}</div>
              </div>
            </div>
          );
        })}
      </div>

      <div className="review-actions web-review-actions">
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
            {submitting ? "Đang tra cứu…" : "Tra cứu sâu Internet"}
          </button>
        </div>
      </div>
    </div>
  );
}
