import React, { useState } from "react";
import { LAW_DOCS } from "../data/lawDocs";
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  ClockIcon,
  NotebookCiteIcon,
  StopIcon,
} from "./Icons";
import { Node1ReviewCard } from "./Node1ReviewCard";

function InlineParts({ parts, activeCiteId, refOpen, onOpenCite }) {
  return parts.map((part, idx) => {
    if (typeof part === "string") return <React.Fragment key={idx}>{part}</React.Fragment>;
    if (part.strong) return <strong key={idx}>{part.strong}</strong>;
    if (part.cite) {
      const doc = LAW_DOCS[part.cite];
      if (!doc) return null;
      const isActive = refOpen && activeCiteId === part.cite;
      return (
        <button
          type="button"
          key={idx}
          className={`law-cite ${isActive ? "active" : ""}`}
          onClick={() => onOpenCite(part.cite)}
          title="Mở trích dẫn đoạn gốc luật"
        >
          <NotebookCiteIcon size={14} active={isActive} />
          <span>{doc.shortLabel}</span>
        </button>
      );
    }
    return null;
  });
}

/**
 * Bộ điều hướng Back / Next để xem riêng từng câu hỏi -> từng câu trả lời.
 */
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
  elapsedSec,
  activeCiteId,
  refOpen,
  onOpenCite,
  onStopLoading,
  onConfirmReview,
  onCancelReview,
  onRetryError,
  onNotify,
}) {
  const [taskIdx, setTaskIdx] = useState(0);
  // Đánh giá & trạng thái Tra cứu sâu Internet TÁCH BIỆT hoàn toàn theo từng taskId
  const [taskFeedback, setTaskFeedback] = useState({});

  if (message.role === "user") {
    return <div className="msg-user">{message.text}</div>;
  }

  if (message.role === "loading") {
    return (
      <div className="msg-ai">
        <div className="ai-avatar">L</div>
        <div className="ai-card loading-card">
          <div className="loading-left">
            <span className="dot-loader" aria-hidden="true">
              <span />
              <span />
              <span />
            </span>
            <span className="loading-text">Đang phân tích câu hỏi…</span>
            <span className="loading-timer">{elapsedSec.toFixed(1)}s</span>
          </div>
          <button type="button" className="btn-stop" onClick={onStopLoading}>
            <StopIcon size={12} />
            <span>Tạm dừng</span>
          </button>
        </div>
      </div>
    );
  }

  if (message.role === "error") {
    return (
      <div className="msg-ai">
        <div className="ai-avatar">L</div>
        <div className="ai-card error-card">
          <span>{message.error}</span>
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
        onConfirm={(payload) => onConfirmReview(message.id, payload)}
        onCancel={() => onCancelReview(message.id)}
      />
    );
  }

  if (message.role === "updating") {
    const queries = message.queries || [];
    const safeIdx = Math.min(taskIdx, Math.max(0, queries.length - 1));
    const currentQuery = queries[safeIdx] || "";
    const fb = taskFeedback[`q-${safeIdx}`] || {};

    return (
      <div className="msg-ai">
        <div className="ai-avatar">L</div>
        <div className="ai-card updating-card">
          <div className="ai-meta-line">
            <span className="ai-name">LuậtGD</span>
            <TaskStepper total={queries.length} index={safeIdx} onChange={setTaskIdx} />
          </div>

          <div className="task-panel" key={`up-${safeIdx}`}>
            {currentQuery && (
              <div className="trace-drawer">
                <div className="trace-drawer-title">Trả lời câu hỏi:</div>
                <ul className="trace-list">
                  <li>{currentQuery}</li>
                </ul>
              </div>
            )}

            <div className="updating-banner">
              <span className="updating-badge">
                <ClockIcon size={13} />
                Đang cập nhật
              </span>
              <span className="updating-desc">
                Luồng xử lý riêng cho câu {safeIdx + 1} (sau Node 1) đang được hoàn thiện.
              </span>
            </div>

            {message.userNote && (
              <div style={{ fontSize: 12.2, color: "var(--ink-muted)" }}>
                <strong>Ghi chú:</strong> {message.userNote}
              </div>
            )}

            <div className="reply-feedback">
              <span>Đánh giá riêng cho câu {safeIdx + 1}:</span>
              <div className="fb-actions">
                <button
                  type="button"
                  className={`fb-btn ${fb.liked ? "is-done" : ""}`}
                  disabled
                  title="Sẽ bật khi có câu trả lời cho câu hỏi này"
                >
                  ✓ Đúng rồi
                </button>
                <button
                  type="button"
                  className="fb-btn"
                  onClick={() =>
                    onNotify(`Tra cứu sâu Internet riêng cho câu ${safeIdx + 1} đang cập nhật`)
                  }
                >
                  Tra cứu sâu Internet
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }

  /* Phản hồi AI tách riêng từng cặp Câu hỏi -> Câu trả lời */
  const tasks = message.tasks || [];
  const safeIdx = Math.min(taskIdx, Math.max(0, tasks.length - 1));
  const activeTask = tasks[safeIdx];
  if (!activeTask) return null;

  const fb = taskFeedback[activeTask.id] || { liked: false, webTriggered: false };

  const handleMarkCorrect = () => {
    setTaskFeedback((prev) => ({
      ...prev,
      [activeTask.id]: { ...prev[activeTask.id], liked: true },
    }));
    onNotify(`Đã ghi nhận đánh giá đúng cho câu ${safeIdx + 1}`);
  };

  const handleWebSearchTask = () => {
    setTaskFeedback((prev) => ({
      ...prev,
      [activeTask.id]: { ...prev[activeTask.id], webTriggered: true },
    }));
    onNotify(`Đang cập nhật: Tra cứu sâu Internet riêng cho câu ${safeIdx + 1}`);
  };

  return (
    <div className="msg-ai">
      <div className="ai-avatar">L</div>
      <div className="ai-card">
        <div className="ai-meta-line">
          <span className="ai-name">LuậtGD</span>
          <TaskStepper total={tasks.length} index={safeIdx} onChange={setTaskIdx} />
        </div>

        <div className="task-panel" key={activeTask.id}>
          <div className="trace-drawer">
            <div className="trace-drawer-title">Trả lời câu hỏi:</div>
            <ul className="trace-list">
              <li>{activeTask.question}</li>
            </ul>
          </div>

          <div className="ai-prose">
            {activeTask.blocks.map((block, bIdx) => {
              if (block.type === "p") {
                return (
                  <p key={bIdx}>
                    <InlineParts
                      parts={block.parts}
                      activeCiteId={activeCiteId}
                      refOpen={refOpen}
                      onOpenCite={onOpenCite}
                    />
                  </p>
                );
              }
              if (block.type === "ul") {
                return (
                  <ul key={bIdx}>
                    {block.items.map((row, rIdx) => (
                      <li key={rIdx}>
                        <InlineParts
                          parts={row}
                          activeCiteId={activeCiteId}
                          refOpen={refOpen}
                          onOpenCite={onOpenCite}
                        />
                      </li>
                    ))}
                  </ul>
                );
              }
              return null;
            })}
          </div>

          {activeTask.sources?.length > 0 && (
            <div className="source-strip">
              <span className="source-strip-lbl">Nguồn</span>
              {activeTask.sources.map((cid) => {
                const doc = LAW_DOCS[cid];
                if (!doc) return null;
                const isActive = refOpen && activeCiteId === cid;
                return (
                  <button
                    type="button"
                    key={cid}
                    className={`source-card-btn ${isActive ? "active" : ""}`}
                    onClick={() => onOpenCite(cid)}
                  >
                    <NotebookCiteIcon size={14} active={isActive} />
                    <span>{doc.shortLabel}</span>
                    <small>Tr. {doc.page}</small>
                  </button>
                );
              })}
            </div>
          )}

          {fb.webTriggered && (
            <div className="task-web-note">
              <ClockIcon size={13} />
              <span>
                Đang cập nhật: luồng tra cứu sâu Internet riêng cho câu {safeIdx + 1}.
              </span>
            </div>
          )}

          <div className="reply-feedback">
            <span>Thông tin câu {safeIdx + 1} có đúng với bạn không?</span>
            <div className="fb-actions">
              <button
                type="button"
                className={`fb-btn ${fb.liked ? "is-done" : ""}`}
                onClick={handleMarkCorrect}
              >
                {fb.liked ? "✓ Đã ghi nhận" : "✓ Đúng rồi"}
              </button>
              <button
                type="button"
                className={`fb-btn ${fb.webTriggered ? "is-web-active" : ""}`}
                onClick={handleWebSearchTask}
              >
                Tra cứu sâu Internet
              </button>
            </div>
          </div>
        </div>

        {tasks.length > 1 && (
          <div className="task-dots" aria-hidden="true">
            {tasks.map((t, i) => (
              <button
                type="button"
                key={t.id}
                className={`task-dot ${i === safeIdx ? "active" : ""} ${taskFeedback[t.id]?.liked ? "liked" : ""}`}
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
