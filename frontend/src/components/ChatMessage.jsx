import React, { useState } from "react";
import { getCitationKey } from "../services/pipelineApi";
import {
  AlertTriangleIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  NotebookCiteIcon,
  StopIcon,
} from "./Icons";
import { PerplexityRichText, WebSourceStrip } from "./InlineCitation";
import { Node1ReviewCard } from "./Node1ReviewCard";
import { WebSearchReviewCard } from "./WebSearchReviewCard";

function TaskStepper({ total, index, onChange }) {
  if (total <= 1) return null;
  return (
    <div className="task-stepper" aria-label="Điều hướng từng câu hỏi">
      <button
        type="button"
        className="stepper-btn"
        disabled={index <= 0}
        onClick={() => onChange(index - 1)}
        title="Câu hỏi trước"
        aria-label="Câu hỏi trước"
      >
        <ChevronLeftIcon size={15} />
      </button>
      <span className="stepper-count">
        Câu {index + 1} / {total}
      </span>
      <button
        type="button"
        className="stepper-btn"
        disabled={index >= total - 1}
        onClick={() => onChange(index + 1)}
        title="Câu hỏi tiếp theo"
        aria-label="Câu hỏi tiếp theo"
      >
        <ChevronRightIcon size={15} />
      </button>
    </div>
  );
}

export function ChatMessage({
  message,
  docMap = {},
  activeCiteId,
  refOpen,
  isBusy = false,
  onOpenCite,
  onStopLoading,
  onConfirmReview,
  onCancelReview,
  onRunWebSearch,
  onRetryError,
  onNotify,
}) {
  const [taskIdx, setTaskIdx] = useState(0);
  const [taskFeedback, setTaskFeedback] = useState({});
  const [webSelectOpen, setWebSelectOpen] = useState(false);

  if (message.role === "user") {
    return <div className="msg-user">{message.text}</div>;
  }

  if (message.role === "loading") {
    const loadingText =
      message.phase === "web_search" ? "Đang tra cứu sâu Internet" : "Đang tra cứu";
    return (
      <div className="msg-ai">
        <img
          src="/logos/legal-education-round-home.svg"
          alt="Hệ thống tra cứu luật giáo dục Việt Nam"
          className="ai-avatar-logo"
        />
        <div className="ai-card loading-card">
          <div className="loading-top">
            <div className="loading-left">
              <span className="gpt-dots" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
              <span className="loading-text">{loadingText}</span>
            </div>
            <button type="button" className="btn-stop" onClick={onStopLoading}>
              <StopIcon size={11} />
              <span>Dừng</span>
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (message.role === "error") {
    return (
      <div className="msg-ai">
        <img
          src="/logos/legal-education-round-home.svg"
          alt="Hệ thống tra cứu luật giáo dục Việt Nam"
          className="ai-avatar-logo"
        />
        <div className="ai-card error-card">
          <div className="error-msg-wrap">
            <AlertTriangleIcon size={15} />
            <span>{message.error}</span>
          </div>
          {message.retryQuery && (
            <button
              type="button"
              className="btn-sm"
              onClick={() => onRetryError(message.retryQuery, message.id)}
            >
              Thử lại
            </button>
          )}
        </div>
      </div>
    );
  }

  if (message.role === "review") {
    return (
      <Node1ReviewCard
        contextAnchor={message.contextAnchor}
        aiItems={message.aiItems}
        initialItems={message.aiItems}
        maxItems={message.maxItems}
        maxUserEditChars={message.maxUserEditChars}
        truncatedItemCount={message.truncatedItemCount || 0}
        rawItemCount={message.rawItemCount || 0}
        onConfirm={(payload) => onConfirmReview(message.id, payload)}
        onCancel={() => onCancelReview(message.id)}
      />
    );
  }

  /* Phản hồi Tra cứu sâu Internet tách thành một đoạn chat riêng đồng nhất hoàn toàn với câu trả lời đầu */
  if (message.role === "web_ai") {
    const items = message.answerItems || [];
    const safeIdx = Math.min(taskIdx, Math.max(0, items.length - 1));
    const activeItem = items[safeIdx];
    if (!activeItem) return null;

    const fb = taskFeedback[activeItem.task_id] || { liked: false };
    const canLike = activeItem.status === "ok";

    const handleMarkHelpful = () => {
      const nextLiked = !fb.liked;
      setTaskFeedback((prev) => ({
        ...prev,
        [activeItem.task_id]: { ...prev[activeItem.task_id], liked: nextLiked },
      }));
      if (nextLiked) {
        onNotify?.(`Đã đánh giá hữu ích cho câu ${safeIdx + 1}`);
      }
    };

    return (
      <div className="msg-ai">
        <img
          src="/logos/legal-education-round-home.svg"
          alt="Hệ thống tra cứu luật giáo dục Việt Nam"
          className="ai-avatar-logo"
        />
        <div className="ai-card">
          <div className="ai-meta-line">
            <span className="ai-name-wrap">
              <span className="ai-name">Hệ thống tra cứu luật giáo dục Việt Nam</span>
              {message.isMock && <span className="status-pill mock">Mock</span>}
            </span>
            <TaskStepper total={items.length} index={safeIdx} onChange={setTaskIdx} />
          </div>

          <div className="task-panel" key={activeItem.task_id}>
            <div className="task-question-bar">
              <span className="task-question-label">Câu {safeIdx + 1}:</span>
              <span className="task-question-text">{activeItem.q_main}</span>
            </div>

            {activeItem.error ? (
              <div className="review-error">{activeItem.error}</div>
            ) : (
              <>
                <div className="ai-prose">
                  <PerplexityRichText
                    text={activeItem.answer_text}
                    webSources={activeItem.sources || []}
                  />
                </div>

                <WebSourceStrip sources={activeItem.sources || []} />

                <div className="web-disclaimer">
                  <strong>Lưu ý:</strong> Thông tin mang tính tham khảo cần kiểm chứng lại từ website
                </div>
              </>
            )}

            <div className="reply-feedback">
              <div className="fb-actions">
                <button
                  type="button"
                  className={`fb-btn fb-ghost ${fb.liked ? "is-done" : ""}`}
                  disabled={!canLike}
                  onClick={handleMarkHelpful}
                >
                  {fb.liked ? "Đã đánh giá hữu ích" : "Hữu ích"}
                </button>
              </div>
            </div>
          </div>

          {items.length > 1 && (
            <div className="task-dots" aria-hidden="true">
              {items.map((t, i) => (
                <button
                  type="button"
                  key={t.task_id}
                  className={`task-dot ${i === safeIdx ? "active" : ""} ${
                    taskFeedback[t.task_id]?.liked ? "liked" : ""
                  }`}
                  title={`Câu ${i + 1}`}
                  onClick={() => setTaskIdx(i)}
                  tabIndex={-1}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    );
  }

  /* Phản hồi thật từ pipeline 2 -> 3 -> 6 -> 10c -> 10a + nút mở chọn Tra cứu sâu Internet */
  if (message.role === "pipeline_ai") {
    const items = message.answerItems || [];
    const safeIdx = Math.min(taskIdx, Math.max(0, items.length - 1));
    const activeItem = items[safeIdx];
    if (!activeItem) return null;

    const fb = taskFeedback[activeItem.task_id] || { liked: false };
    const citations = activeItem.citations || [];
    const canLike = activeItem.status === "ok" && activeItem.answer_status !== "error";

    const eligibleWebItems = items
      .filter((it) => it.status !== "skipped" && Boolean(String(it.q_main || "").trim()))
      .map((it) => ({
        task_id: it.task_id,
        q_main: String(it.q_main || "").trim(),
      }));
    const canWebSearch = eligibleWebItems.length > 0 && Boolean(onRunWebSearch);

    const handleMarkCorrect = () => {
      const nextLiked = !fb.liked;
      setTaskFeedback((prev) => ({
        ...prev,
        [activeItem.task_id]: { ...prev[activeItem.task_id], liked: nextLiked },
      }));
      if (nextLiked) {
        onNotify?.(`Đã đánh giá hữu ích cho câu ${safeIdx + 1}`);
      }
    };

    const handleConfirmWebSearchSelection = (selectedItems) => {
      if (!selectedItems.length || isBusy || !onRunWebSearch) return;
      setWebSelectOpen(false);
      onRunWebSearch(selectedItems, { isMock: Boolean(message.isMock) });
    };

    return (
      <div className="msg-ai">
        <img
          src="/logos/legal-education-round-home.svg"
          alt="Hệ thống tra cứu luật giáo dục Việt Nam"
          className="ai-avatar-logo"
        />
        <div className="ai-card">
          <div className="ai-meta-line">
            <span className="ai-name-wrap">
              <span className="ai-name">Hệ thống tra cứu luật giáo dục Việt Nam</span>
              {message.isMock && <span className="status-pill mock">Mock</span>}
            </span>
            <TaskStepper total={items.length} index={safeIdx} onChange={setTaskIdx} />
          </div>

          <div className="task-panel" key={activeItem.task_id}>
            <div className="task-question-bar">
              <span className="task-question-label">Câu {safeIdx + 1}:</span>
              <span className="task-question-text">{activeItem.q_main}</span>
            </div>

            <div className="ai-prose">
              {activeItem.status === "skipped" ? (
                <p>Yêu cầu này bị bỏ qua do không hợp lệ hoặc nằm ngoài phạm vi tra cứu.</p>
              ) : (
                <PerplexityRichText
                  text={activeItem.answer_text}
                  lawCitations={citations}
                  docMap={docMap}
                  getCitationKey={getCitationKey}
                  onOpenCite={onOpenCite}
                />
              )}
            </div>

            {citations.length > 0 && (
              <div className="source-strip">
                <span className="source-strip-lbl">Nguồn trích dẫn</span>
                {citations.map((cite) => {
                  const citeKey = getCitationKey(cite);
                  const doc = docMap[citeKey];
                  const isActive = refOpen && activeCiteId === citeKey;
                  return (
                    <button
                      type="button"
                      key={citeKey}
                      className={`source-card-btn ${isActive ? "active" : ""}`}
                      onClick={() => onOpenCite(citeKey)}
                      title="Mở khung đối chiếu đoạn gốc và PDF"
                    >
                      <NotebookCiteIcon size={14} active={isActive} />
                      <span>{doc?.shortLabel || cite.short_label || cite.chunk_id}</span>
                    </button>
                  );
                })}
              </div>
            )}

            <div className="reply-feedback">
              <div className="fb-actions">
                <button
                  type="button"
                  className={`fb-btn fb-ghost ${fb.liked ? "is-done" : ""}`}
                  disabled={!canLike}
                  onClick={handleMarkCorrect}
                >
                  {fb.liked ? "Đã đánh giá hữu ích" : "Hữu ích"}
                </button>
                <button
                  type="button"
                  className={`fb-btn ${webSelectOpen ? "is-web-active" : ""}`}
                  disabled={!canWebSearch || isBusy}
                  onClick={() => setWebSelectOpen((v) => !v)}
                >
                  {webSelectOpen ? "Đóng chọn câu hỏi" : "Tra cứu sâu Internet"}
                </button>
              </div>
            </div>
          </div>

          {webSelectOpen && (
            <WebSearchReviewCard
              items={eligibleWebItems}
              submitting={isBusy}
              onConfirm={handleConfirmWebSearchSelection}
              onCancel={() => setWebSelectOpen(false)}
            />
          )}

          {items.length > 1 && (
            <div className="task-dots" aria-hidden="true">
              {items.map((t, i) => (
                <button
                  type="button"
                  key={t.task_id}
                  className={`task-dot ${i === safeIdx ? "active" : ""} ${
                    taskFeedback[t.task_id]?.liked ? "liked" : ""
                  }`}
                  title={`Câu ${i + 1}`}
                  onClick={() => setTaskIdx(i)}
                  tabIndex={-1}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    );
  }

  return null;
}
