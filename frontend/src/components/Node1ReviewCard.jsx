import React, { useEffect, useMemo, useRef, useState } from "react";
import { PlusIcon } from "./Icons";

/**
 * Thẻ danh sách yêu cầu từ Node 1:
 * - Mặc định mọi dòng (và dòng mới thêm) đều mờ, chưa được chọn.
 * - Nhấp ô tròn bên trái để chọn dòng đưa vào tra cứu (không tick = bỏ qua).
 * - Dòng người dùng tự sửa hoặc thêm mới bị giới hạn theo maxUserEditChars từ config Node 1 (mặc định 100).
 * - Dòng để trống không được tick và không tính là query.
 */
export function Node1ReviewCard({
  contextAnchor,
  aiItems,
  initialItems,
  maxItems = 5,
  maxUserEditChars = 150,
  truncatedItemCount = 0,
  rawItemCount = 0,
  onConfirm,
  onCancel,
}) {
  const [items, setItems] = useState(() =>
    initialItems.map((it) => ({ ...it, selected: false }))
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const focusNextIdRef = useRef(null);
  const inputRefs = useRef({});

  // Lưu text gốc của AI để giữ nguyên câu AI sinh ra (không bị cắt nếu > 100 ký tự) khi người dùng không sửa
  const aiTextMap = useMemo(() => {
    const map = {};
    (aiItems || []).forEach((it) => {
      map[it.id] = String(it.text || "").trim();
    });
    return map;
  }, [aiItems]);

  useEffect(() => {
    const id = focusNextIdRef.current;
    if (id && inputRefs.current[id]) {
      inputRefs.current[id].focus();
      focusNextIdRef.current = null;
    }
    // Tự giãn chiều cao tất cả ô textarea để luôn thấy trọn câu hỏi, không cần cuộn ngang
    Object.values(inputRefs.current).forEach((el) => {
      if (el) {
        el.style.height = "auto";
        el.style.height = `${el.scrollHeight}px`;
      }
    });
  }, [items]);

  const handleToggleSelect = (id) => {
    setError("");
    setItems((prev) =>
      prev.map((it) => {
        if (it.id !== id) return it;
        if (!it.text.trim()) return { ...it, selected: false };
        return { ...it, selected: !it.selected };
      })
    );
  };

  const handleChangeText = (id, value, target) => {
    setError("");
    const orig = aiTextMap[id];
    const effectiveMax =
      orig !== undefined && orig.length > maxUserEditChars ? orig.length : maxUserEditChars;
    const clamped = value.slice(0, effectiveMax);
    if (target) {
      target.style.height = "auto";
      target.style.height = `${target.scrollHeight}px`;
    }
    setItems((prev) =>
      prev.map((it) => {
        if (it.id !== id) return it;
        return { ...it, text: clamped, selected: clamped.trim() ? it.selected : false };
      })
    );
  };

  const handleAdd = () => {
    if (items.length >= maxItems) return;
    const newId = `u-${Date.now()}-${Math.random().toString(36).slice(2, 5)}`;
    focusNextIdRef.current = newId;
    setError("");
    setItems((prev) => [
      ...prev,
      { id: newId, text: "", origin: "user_added", selected: false },
    ]);
  };

  const canAdd = items.length < maxItems && !submitting;

  const validTotal = items.filter((it) => it.text.trim().length > 0).length;

  const selectedItems = items
    .filter((it) => it.selected && it.text.trim().length > 0)
    .map((it) => ({ id: it.id, text: it.text.trim() }));

  // Phát hiện dòng người dùng đã sửa (khác bản gốc AI) nhưng vẫn vượt maxUserEditChars
  const hasOverLimitSelected = selectedItems.some((it) => {
    const orig = aiTextMap[it.id];
    const isModifiedByUser = orig === undefined || it.text !== orig;
    return isModifiedByUser && it.text.length > maxUserEditChars;
  });

  const canConfirm = selectedItems.length > 0 && !hasOverLimitSelected && !submitting;

  const handleSubmit = async () => {
    if (!selectedItems.length) {
      setError("Vui lòng tích chọn ít nhất 1 yêu cầu có nội dung.");
      return;
    }
    if (hasOverLimitSelected) {
      setError(`Mỗi yêu cầu tự sửa hoặc thêm mới tối đa ${maxUserEditChars} ký tự.`);
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      await onConfirm({
        aiItems,
        items: selectedItems,
        userNote: "",
      });
    } catch (err) {
      setError(err.message || "Không thể xác nhận danh sách.");
      setSubmitting(false);
    }
  };

  return (
    <div className="msg-ai">
      <img
        src="/logos/legal-education-round-home.svg"
        alt="Hệ thống tra cứu luật giáo dục Việt Nam"
        className="ai-avatar-logo"
      />
      <div className="ai-card review-card">
        <div className="review-head">
          <div className="review-title">Chọn các yêu cầu muốn tra cứu</div>
          {contextAnchor && <div className="review-anchor">{contextAnchor}</div>}
          {truncatedItemCount > 0 && (
            <div className="review-error" style={{ background: "#fffbeb", borderColor: "#fde68a", color: "#92400e" }}>
              Đã giữ {maxItems}/{rawItemCount || maxItems + truncatedItemCount} yêu cầu đầu tiên theo giới hạn mỗi lượt (đã lược {truncatedItemCount} ý cuối).
            </div>
          )}
        </div>

        <div className="review-list">
          {items.map((item, idx) => {
            const trimmed = item.text.trim();
            const isBlank = trimmed.length === 0;
            const orig = aiTextMap[item.id];
            const isModifiedByUser = orig === undefined || trimmed !== orig;
            const effectiveMax =
              orig !== undefined && orig.length > maxUserEditChars
                ? orig.length
                : maxUserEditChars;
            const isOverLimit = isModifiedByUser && trimmed.length > maxUserEditChars;
            const isChecked = item.selected && !isBlank;

            return (
              <div
                className={`review-row ${isChecked ? "is-selected" : "is-muted"} ${isOverLimit ? "is-over" : ""}`}
                key={item.id}
              >
                <button
                  type="button"
                  role="checkbox"
                  aria-checked={isChecked}
                  aria-label={`Chọn yêu cầu ${idx + 1}`}
                  className={`review-check ${isChecked ? "checked" : ""}`}
                  onClick={() => handleToggleSelect(item.id)}
                  disabled={submitting || isBlank}
                  title={isBlank ? "Nhập nội dung trước khi chọn" : undefined}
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
                <div className="review-input-wrap">
                  <textarea
                    ref={(el) => {
                      inputRefs.current[item.id] = el;
                    }}
                    rows={1}
                    maxLength={effectiveMax}
                    className="review-input"
                    value={item.text}
                    placeholder={`Nhập yêu cầu (tối đa ${maxUserEditChars} ký tự)…`}
                    onChange={(e) => handleChangeText(item.id, e.target.value, e.target)}
                    disabled={submitting}
                  />
                  {(isModifiedByUser || orig === undefined) && (
                    <span
                      className={`review-char-count ${isOverLimit ? "over" : trimmed.length >= maxUserEditChars - 10 ? "near" : ""}`}
                    >
                      {item.text.length}/{maxUserEditChars}
                    </span>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        <button
          type="button"
          className="btn-add-row"
          onClick={handleAdd}
          disabled={!canAdd}
          title={!canAdd && !submitting ? `Tối đa ${maxItems} yêu cầu` : undefined}
        >
          <PlusIcon size={13} />
          <span>
            {items.length >= maxItems
              ? `Đã đạt tối đa ${maxItems} yêu cầu`
              : `Thêm yêu cầu (${items.length}/${maxItems})`}
          </span>
        </button>

        {hasOverLimitSelected && !error && (
          <div className="review-error">
            Mỗi yêu cầu tự sửa hoặc thêm mới tối đa {maxUserEditChars} ký tự.
          </div>
        )}
        {error && <div className="review-error">{error}</div>}

        <div className="review-actions">
          <span className="review-hint">
            Đã chọn {selectedItems.length} / {validTotal} yêu cầu
          </span>
          <div className="review-btns">
            <button
              type="button"
              className="btn-sm cancel"
              onClick={onCancel}
              disabled={submitting}
            >
              Hủy truy vấn
            </button>
            <button
              type="button"
              className={`btn-sm ok ${canConfirm ? "" : "is-dimmed"}`}
              onClick={handleSubmit}
              disabled={!canConfirm}
            >
              {submitting ? "Đang xác nhận…" : "Xác nhận & Tra cứu"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
