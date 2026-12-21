import React, { useState } from "react";
import { LAW_DOCS } from "../data/lawDocs";
import { getCitationKey, runChatWebSearch } from "../services/pipelineApi";
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  ClockIcon,
  NotebookCiteIcon,
  StopIcon,
} from "./Icons";
import { Node1ReviewCard } from "./Node1ReviewCard";
import { PerplexityRichText } from "./InlineCitation";
import { WebSearchReviewCard } from "./WebSearchReviewCard";

function renderFormattedText(text) {
  const str = String(text || "");
  const parts = str.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((seg, idx) => {
    if (seg.startsWith("**") && seg.endsWith("**") && seg.length > 4) {
      return <strong key={idx}>{seg.slice(2, -2)}</strong>;
    }
    return <React.Fragment key={idx}>{seg}</React.Fragment>;
  });
}

function AnswerPlainBlocks({ text }) {
  const lines = String(text || "")
    .split(/\n+/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (!lines.length) return null;

  const blocks = [];
  let bullets = [];
  const flushBullets = () => {
    if (bullets.length) {
      blocks.push({ type: "ul", items: bullets });
      bullets = [];
    }
  };
  lines.forEach((line) => {
    if (/^[-•*]\s+/.test(line)) {
      bullets.push(line.replace(/^[-•*]\s+/, ""));
    } else {
      flushBullets();
      blocks.push({ type: "p", text: line });
    }
  });
  flushBullets();

  return blocks.map((b, idx) =>
    b.type === "ul" ? (
      <ul key={idx}>
        {b.items.map((item, i) => (
          <li key={i}>{renderFormattedText(item)}</li>
        ))}
      </ul>
    ) : (
      <p key={idx}>{renderFormattedText(b.text)}</p>
    )
  );
}

const ANSWER_STATUS_MAP = {
  sufficient: { label: "Đủ căn cứ", cls: "ok" },
  partial: { label: "Bổ sung một phần", cls: "warn" },
  insufficient: { label: "Chưa đủ căn cứ", cls: "muted" },
  error: { label: "Lỗi tra cứu", cls: "err" },
  skipped: { label: "Đã bỏ qua", cls: "muted" },
};

const VERIFY_STATUS_LABEL = {
  pass: "Đã kiểm duyệt trích dẫn",
  pass_after_rewrite: "Đã kiểm duyệt (viết lại 1 lần)",
  pruned: "Đã lọc ý thiếu trích dẫn",
  pruned_after_rewrite: "Đã lọc sau viết lại",
};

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
  docMap = LAW_DOCS,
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
  const [webResultsByTask, setWebResultsByTask] = useState({});
  const [webSelectOpen, setWebSelectOpen] = useState(false);
  const [webBatchRunning, setWebBatchRunning] = useState(false);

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
            <span className="loading-text">
              {message.label || "Đang phân tích câu hỏi…"}
            </span>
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
        truncatedItemCount={message.truncatedItemCount || 0}
        rawItemCount={message.rawItemCount || 0}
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

  /* Phản hồi thật từ pipeline 2 -> 3 -> 6 -> 10c -> 10a */
  if (message.role === "pipeline_ai") {
    const items = message.answerItems || [];
    const safeIdx = Math.min(taskIdx, Math.max(0, items.length - 1));
    const activeItem = items[safeIdx];
    if (!activeItem) return null;

    const fb = taskFeedback[activeItem.task_id] || { liked: false };
    const statusInfo = ANSWER_STATUS_MAP[activeItem.answer_status] || ANSWER_STATUS_MAP.insufficient;
    const verifyLabel = VERIFY_STATUS_LABEL[activeItem.verification?.status] || "";
    const citations = activeItem.citations || [];
    const canLike = activeItem.status === "ok" && activeItem.answer_status !== "error";

    const webState = webResultsByTask[activeItem.task_id] || null;
    const eligibleWebItems = items
      .filter((it) => it.status !== "skipped" && Boolean(String(it.q_main || "").trim()))
      .map((it) => ({
        task_id: it.task_id,
        q_main: String(it.q_main || "").trim(),
        answer_status: it.answer_status,
        needs_web_search: Boolean(it.needs_web_search),
        hasWebResult: Boolean(webResultsByTask[it.task_id]?.data),
      }));
    const canWebSearch = eligibleWebItems.length > 0;
    const hasAnyWebResult = items.some((it) => Boolean(webResultsByTask[it.task_id]?.data));

    const handleMarkCorrectReal = () => {
      setTaskFeedback((prev) => ({
        ...prev,
        [activeItem.task_id]: { ...prev[activeItem.task_id], liked: true },
      }));
      onNotify(`Đã ghi nhận đánh giá đúng cho câu ${safeIdx + 1}`);
    };

    const handleConfirmWebSearchSelection = async (selectedItems) => {
      if (!selectedItems.length || webBatchRunning) return;
      const selectedIds = selectedItems.map((it) => it.task_id);
      setWebSelectOpen(false);
      setWebBatchRunning(true);

      // Chuyển sang câu đầu tiên trong danh sách vừa chọn nếu câu đang mở không nằm trong đó
      if (!selectedIds.includes(activeItem.task_id)) {
        const firstIdx = items.findIndex((it) => it.task_id === selectedIds[0]);
        if (firstIdx >= 0) setTaskIdx(firstIdx);
      }

      setWebResultsByTask((prev) => {
        const next = { ...prev };
        selectedItems.forEach((it) => {
          next[it.task_id] = {
            loading: true,
            error: "",
            data: prev[it.task_id]?.data || null,
          };
        });
        return next;
      });

      const settled = await Promise.allSettled(
        selectedItems.map((it) =>
          runChatWebSearch({
            query: it.q_main,
            taskId: it.task_id,
            useMock: Boolean(message.isMock),
          }).then((data) => ({ taskId: it.task_id, data }))
        )
      );

      const okCount = settled.filter((e) => e.status === "fulfilled").length;
      const errCount = settled.length - okCount;
      setWebResultsByTask((prev) => {
        const next = { ...prev };
        settled.forEach((entry, idx) => {
          const tid = selectedItems[idx].task_id;
          if (entry.status === "fulfilled") {
            next[tid] = { loading: false, error: "", data: entry.value.data };
          } else {
            next[tid] = {
              loading: false,
              error: entry.reason?.message || "Lỗi tra cứu web.",
              data: prev[tid]?.data || null,
            };
          }
        });
        return next;
      });

      setWebBatchRunning(false);
      if (errCount === 0) {
        onNotify(`Đã tra cứu web cho ${okCount} câu đã chọn`);
      } else {
        onNotify(`Tra cứu web xong: ${okCount} thành công, ${errCount} lỗi`);
      }
    };

    return (
      <div className="msg-ai">
        <div className="ai-avatar">L</div>
        <div className="ai-card">
          <div className="ai-meta-line">
            <span className="ai-name-wrap">
              <span className="ai-name">LuậtGD</span>
              <span className={`status-pill ${statusInfo.cls}`}>{statusInfo.label}</span>
              {verifyLabel && <span className="status-pill verify">{verifyLabel}</span>}
              {message.isMock && <span className="status-pill mock">Mock</span>}
            </span>
            <TaskStepper total={items.length} index={safeIdx} onChange={setTaskIdx} />
          </div>

          <div className="task-panel" key={activeItem.task_id}>
            <div className="trace-drawer">
              <div className="trace-drawer-title">Trả lời câu hỏi:</div>
              <ul className="trace-list">
                <li>{activeItem.q_main}</li>
              </ul>
            </div>

            <div className="ai-prose">
              {activeItem.status === "skipped" ? (
                <p>Yêu cầu này bị bỏ qua do không hợp lệ hoặc ngoài phạm vi tra cứu.</p>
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

            {activeItem.missing_info_note && (
              <div className="task-web-note">
                <ClockIcon size={13} />
                <span>{activeItem.missing_info_note}</span>
              </div>
            )}

            {citations.length > 0 && (
              <div className="source-strip">
                <span className="source-strip-lbl">Nguồn</span>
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
                      title="Mở trích dẫn đoạn gốc luật"
                    >
                      <NotebookCiteIcon size={14} active={isActive} />
                      <span>{doc?.shortLabel || cite.short_label || cite.chunk_id}</span>
                    </button>
                  );
                })}
              </div>
            )}

            {message.allListDone && (
              <div className="checklist-strip">
                <span>
                  Hoàn tất {(message.completedTasks || []).length}/{items.length} câu
                  {message.historySaved ? " · Đã lưu ngữ cảnh hội thoại cho lượt tiếp theo" : ""}
                </span>
              </div>
            )}

            {webState?.loading && (
              <div className="task-web-note">
                <ClockIcon size={13} />
                <span>Đang tra cứu web trên 5 nguồn pháp luật ([MỚI NHẤT])…</span>
              </div>
            )}

            {webState?.error && (
              <div className="review-error" style={{ marginTop: 10 }}>
                {webState.error}
              </div>
            )}

            {webState?.data && (
              <div
                style={{
                  marginTop: 12,
                  padding: "12px 14px",
                  borderRadius: 10,
                  background: "#f8fafc",
                  border: "1px solid var(--line)",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    marginBottom: 6,
                    fontSize: 12,
                    color: "var(--ink-muted)",
                  }}
                >
                  <strong style={{ color: "var(--ink)" }}>
                    Kết quả Tra cứu Web ({webState.data.search_query})
                  </strong>
                  <span>{webState.data.elapsed_ms} ms</span>
                </div>

                <div className="ai-prose" style={{ fontSize: 13.5 }}>
                  <PerplexityRichText
                    text={webState.data.answer_text}
                    webSources={webState.data.sources || []}
                  />
                </div>

                {webState.data.missing_info_note && (
                  <div
                    style={{
                      marginTop: 8,
                      fontSize: 12.2,
                      color: "#92400e",
                      background: "#fffbeb",
                      border: "1px solid #fde68a",
                      borderRadius: 8,
                      padding: "6px 10px",
                    }}
                  >
                    {webState.data.missing_info_note}
                  </div>
                )}

                {(webState.data.sources || []).length > 0 && (
                  <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 6 }}>
                    {(webState.data.sources || []).map((src, sIdx) => (
                      <a
                        key={`${src.url}-${sIdx}`}
                        href={src.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 8,
                          padding: "6px 10px",
                          borderRadius: 8,
                          background: "#fff",
                          border: "1px solid var(--line)",
                          color: "var(--ink)",
                          textDecoration: "none",
                          fontSize: 12.3,
                        }}
                      >
                        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          <strong>{src.domain}</strong> · {src.title}
                        </span>
                        <span
                          style={{
                            flexShrink: 0,
                            fontSize: 11,
                            padding: "2px 7px",
                            borderRadius: 999,
                            background: src.source_tier === "official" ? "#ecfdf5" : "#fffbeb",
                            color: src.source_tier === "official" ? "#047857" : "#b45309",
                            border: `1px solid ${src.source_tier === "official" ? "#a7f3d0" : "#fde68a"}`,
                          }}
                        >
                          {src.source_tier === "official" ? "Chính thống" : "Tham khảo · đối chiếu vbpl.vn"}
                        </span>
                      </a>
                    ))}
                  </div>
                )}

                <div style={{ marginTop: 8, fontSize: 11.4, color: "var(--ink-muted)" }}>
                  {webState.data.disclaimer}
                </div>
              </div>
            )}

            <div className="reply-feedback">
              <span>Thông tin câu {safeIdx + 1} có đúng với bạn không?</span>
              <div className="fb-actions">
                <button
                  type="button"
                  className={`fb-btn ${fb.liked ? "is-done" : ""}`}
                  disabled={!canLike}
                  onClick={handleMarkCorrectReal}
                >
                  {fb.liked ? "✓ Đã ghi nhận" : "✓ Đúng rồi"}
                </button>
                <button
                  type="button"
                  className={`fb-btn ${webSelectOpen || webState?.data || hasAnyWebResult ? "is-web-active" : ""}`}
                  disabled={!canWebSearch || webBatchRunning}
                  onClick={() => setWebSelectOpen((v) => !v)}
                  title="Mở danh sách để tự chọn câu hỏi cần tìm trên vbpl.vn, congbao.chinhphu.vn, moj.gov.vn, thuvienphapluat.vn, luatvietnam.vn kèm [MỚI NHẤT]"
                >
                  {webBatchRunning
                    ? "Đang tìm web…"
                    : webSelectOpen
                      ? "Đóng danh sách chọn web"
                      : hasAnyWebResult
                        ? "Chọn câu tìm web [MỚI NHẤT]"
                        : "Tra cứu sâu Internet"}
                </button>
              </div>
            </div>
          </div>

          {webSelectOpen && (
            <WebSearchReviewCard
              items={eligibleWebItems}
              submitting={webBatchRunning}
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
                  className={`task-dot ${i === safeIdx ? "active" : ""} ${taskFeedback[t.task_id]?.liked ? "liked" : ""}`}
                  title={webResultsByTask[t.task_id]?.data ? `Câu ${i + 1} (đã có kết quả web)` : `Câu ${i + 1}`}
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

  /* Phản hồi AI tách riêng từng cặp Câu hỏi -> Câu trả lời (dữ liệu mẫu) */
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
