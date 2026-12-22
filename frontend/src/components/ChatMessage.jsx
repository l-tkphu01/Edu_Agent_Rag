import React, { useEffect, useRef, useState } from "react";
import { getCitationKey, submitChatFeedback } from "../services/pipelineApi";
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

function buildLocalChunksSnapshot(citations = [], docMap = {}) {
  return (citations || []).map((cite) => {
    const citeKey = getCitationKey(cite);
    const doc = docMap[citeKey] || {};
    return {
      chunk_id: cite.chunk_id || doc.chunkId || "",
      law_name: cite.law_name || cite.original_law_name || doc.docName || "",
      doc_code: cite.doc_code || doc.docCode || "",
      article: cite.article || cite.law_clause_title || doc.article || "",
      clause: cite.clause || "",
      point: cite.point || "",
      short_label: doc.shortLabel || cite.short_label || cite.chunk_id || "",
      status: cite.status || doc.status || "",
      source_stage: cite.source_stage || doc.sourceStage || "",
      quote_snippet: cite.quote_snippet || doc.quoteSnippet || "",
      parent_text: cite.parent_text || doc.parentText || "",
      public_source_path: cite.public_source_path || "",
      source_url: cite.source_url || doc.sourceUrl || "",
    };
  });
}

function buildWebSourcesSnapshot(sources = []) {
  return (sources || []).map((src) => ({
    title: src.title || "",
    url: src.url || "",
    domain: src.domain || "",
    snippet: src.snippet || src.excerpt || "",
    tier: src.tier || src.source_tier || "",
    tier_label: src.tier_label || src.source_label || "",
  }));
}

const MAX_REPORT_COMMENT_CHARS = 500;

export function ChatMessage({
  message,
  sessionId = "",
  accessToken = "",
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
}) {
  const [taskIdx, setTaskIdx] = useState(0);
  const [taskFeedback, setTaskFeedback] = useState({});
  const [reportState, setReportState] = useState({});
  const [webSelectOpen, setWebSelectOpen] = useState(false);
  const fadeTimersRef = useRef([]);

  useEffect(() => {
    return () => {
      fadeTimersRef.current.forEach((tid) => clearTimeout(tid));
      fadeTimersRef.current = [];
    };
  }, []);

  const markHelpful = (activeItem, sourceMode) => {
    const taskId = activeItem?.task_id;
    if (!taskId || taskFeedback[taskId]?.liked) return;
    setTaskFeedback((prev) => ({
      ...prev,
      [taskId]: { ...prev[taskId], liked: true, phase: "shown" },
    }));
    const tFade = setTimeout(() => {
      setTaskFeedback((prev) => ({
        ...prev,
        [taskId]: { ...prev[taskId], liked: true, phase: "fading" },
      }));
    }, 1100);
    const tHide = setTimeout(() => {
      setTaskFeedback((prev) => ({
        ...prev,
        [taskId]: { ...prev[taskId], liked: true, phase: "hidden" },
      }));
    }, 1750);
    fadeTimersRef.current.push(tFade, tHide);

    const extractedChunks =
      sourceMode === "web"
        ? buildWebSourcesSnapshot(activeItem.sources || [])
        : buildLocalChunksSnapshot(activeItem.citations || [], docMap);

    // Lưu đánh giá Hữu ích ngầm vào CSDL để Admin xem (không hiện toast theo yêu cầu)
    submitChatFeedback({
      feedbackType: "helpful",
      sourceMode,
      question: activeItem.q_main || "",
      answerText: activeItem.answer_text || "",
      extractedChunks,
      sessionId,
      turnId: message.id || "",
      taskId,
      accessToken,
    }).catch(() => {});
  };

  const toggleReportForm = (taskId) => {
    if (!taskId) return;
    setReportState((prev) => {
      const cur = prev[taskId] || { open: false, comment: "", submitting: false, submitted: false, error: "" };
      if (cur.submitted) return prev;
      return {
        ...prev,
        [taskId]: { ...cur, open: !cur.open, error: "" },
      };
    });
  };

  const updateReportComment = (taskId, value) => {
    const trimmed = String(value || "").slice(0, MAX_REPORT_COMMENT_CHARS);
    setReportState((prev) => ({
      ...prev,
      [taskId]: {
        ...(prev[taskId] || { open: true, submitting: false, submitted: false, error: "" }),
        comment: trimmed,
        error: "",
      },
    }));
  };

  const submitReport = async (activeItem, sourceMode) => {
    const taskId = activeItem?.task_id;
    if (!taskId) return;
    const cur = reportState[taskId] || { comment: "", submitting: false, submitted: false };
    if (cur.submitting || cur.submitted) return;

    setReportState((prev) => ({
      ...prev,
      [taskId]: { ...cur, open: true, submitting: true, error: "" },
    }));

    const extractedChunks =
      sourceMode === "web"
        ? buildWebSourcesSnapshot(activeItem.sources || [])
        : buildLocalChunksSnapshot(activeItem.citations || [], docMap);

    try {
      await submitChatFeedback({
        feedbackType: "inaccurate_report",
        sourceMode,
        question: activeItem.q_main || "",
        answerText: activeItem.answer_text || "",
        extractedChunks,
        sessionId,
        turnId: message.id || "",
        taskId,
        userComment: cur.comment || "",
        accessToken,
      });
      setReportState((prev) => ({
        ...prev,
        [taskId]: {
          open: false,
          comment: "",
          submitting: false,
          submitted: true,
          phase: "shown",
          error: "",
        },
      }));
      const tFade = setTimeout(() => {
        setReportState((prev) => ({
          ...prev,
          [taskId]: { ...prev[taskId], phase: "fading" },
        }));
      }, 1100);
      const tHide = setTimeout(() => {
        setReportState((prev) => ({
          ...prev,
          [taskId]: { ...prev[taskId], phase: "hidden" },
        }));
      }, 1750);
      fadeTimersRef.current.push(tFade, tHide);
    } catch (err) {
      setReportState((prev) => ({
        ...prev,
        [taskId]: {
          ...cur,
          open: true,
          submitting: false,
          submitted: false,
          error: err.message || "Không gửi được góp ý, vui lòng thử lại.",
        },
      }));
    }
  };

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

    const fb = taskFeedback[activeItem.task_id] || { liked: false, phase: "idle" };
    const rp = reportState[activeItem.task_id] || {
      open: false,
      comment: "",
      submitting: false,
      submitted: false,
      phase: "idle",
      error: "",
    };
    const canLike = activeItem.status === "ok";
    const showHelpfulBtn = fb.phase !== "hidden";
    const showReportControl = !rp.submitted || rp.phase !== "hidden";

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

            {canLike && (showHelpfulBtn || showReportControl) && (
              <div className="reply-feedback">
                <div className="fb-actions">
                  {showHelpfulBtn && (
                    <button
                      type="button"
                      className={`fb-btn fb-ghost ${fb.liked ? "is-done" : ""} ${
                        fb.phase === "fading" ? "is-fading" : ""
                      }`}
                      disabled={!canLike || fb.liked}
                      onClick={() => markHelpful(activeItem, "web")}
                    >
                      {fb.liked ? "Đã đánh dấu hữu ích" : "Hữu ích"}
                    </button>
                  )}
                  {rp.submitted ? (
                    rp.phase !== "hidden" && (
                      <span
                        className={`fb-report-done ${
                          rp.phase === "fading" ? "is-fading" : ""
                        }`}
                      >
                        Đã ghi nhận góp ý để quản trị viên rà soát
                      </span>
                    )
                  ) : (
                    <button
                      type="button"
                      className={`fb-btn ${rp.open ? "is-web-active" : ""}`}
                      onClick={() => toggleReportForm(activeItem.task_id)}
                    >
                      Góp ý
                    </button>
                  )}
                </div>

                {!rp.open && !rp.submitted && (
                  <div className="fb-report-hint">
                    Nếu thông tin chưa đúng vui lòng góp ý để chúng tôi rà soát lại
                  </div>
                )}

                {rp.open && !rp.submitted && (
                  <div className="fb-report-panel">
                    <textarea
                      className="fb-report-textarea"
                      placeholder="Mô tả điểm chưa chính xác hoặc văn bản cần đối chiếu lại (không bắt buộc)..."
                      value={rp.comment}
                      onChange={(e) => updateReportComment(activeItem.task_id, e.target.value)}
                    />
                    {rp.error && <div className="fb-report-error">{rp.error}</div>}
                    <div className="fb-report-foot">
                      <div className="fb-actions">
                        <button
                          type="button"
                          className="btn-sm"
                          disabled={rp.submitting}
                          onClick={() => toggleReportForm(activeItem.task_id)}
                        >
                          Hủy
                        </button>
                        <button
                          type="button"
                          className="btn-sm ok"
                          disabled={rp.submitting}
                          onClick={() => submitReport(activeItem, "web")}
                        >
                          {rp.submitting ? "Đang gửi…" : "Gửi góp ý"}
                        </button>
                      </div>
                    </div>
                  </div>
                )}
              </div>
            )}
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

    const fb = taskFeedback[activeItem.task_id] || { liked: false, phase: "idle" };
    const rp = reportState[activeItem.task_id] || {
      open: false,
      comment: "",
      submitting: false,
      submitted: false,
      phase: "idle",
      error: "",
    };
    const citations = activeItem.citations || [];
    const canLike = activeItem.status === "ok" && activeItem.answer_status !== "error";
    const showHelpfulBtn = fb.phase !== "hidden";

    const eligibleWebItems = items
      .filter((it) => it.status !== "skipped" && Boolean(String(it.q_main || "").trim()))
      .map((it) => ({
        task_id: it.task_id,
        q_main: String(it.q_main || "").trim(),
      }));
    const canWebSearch = eligibleWebItems.length > 0 && Boolean(onRunWebSearch);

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
                {showHelpfulBtn && (
                  <button
                    type="button"
                    className={`fb-btn fb-ghost ${fb.liked ? "is-done" : ""} ${
                      fb.phase === "fading" ? "is-fading" : ""
                    }`}
                    disabled={!canLike || fb.liked}
                    onClick={() => markHelpful(activeItem, "local")}
                  >
                    {fb.liked ? "Đã đánh dấu hữu ích" : "Hữu ích"}
                  </button>
                )}
                <button
                  type="button"
                  className={`fb-btn ${webSelectOpen ? "is-web-active" : ""}`}
                  disabled={!canWebSearch || isBusy}
                  onClick={() => setWebSelectOpen((v) => !v)}
                >
                  {webSelectOpen ? "Đóng chọn câu hỏi" : "Tra cứu sâu Internet"}
                </button>
                {canLike &&
                  (rp.submitted ? (
                    rp.phase !== "hidden" && (
                      <span
                        className={`fb-report-done ${
                          rp.phase === "fading" ? "is-fading" : ""
                        }`}
                      >
                        Đã ghi nhận góp ý để quản trị viên rà soát
                      </span>
                    )
                  ) : (
                    <button
                      type="button"
                      className={`fb-btn ${rp.open ? "is-web-active" : ""}`}
                      onClick={() => toggleReportForm(activeItem.task_id)}
                    >
                      Góp ý
                    </button>
                  ))}
              </div>

              {canLike && !rp.open && !rp.submitted && (
                <div className="fb-report-hint">
                  Nếu thông tin chưa đúng vui lòng góp ý để chúng tôi rà soát lại
                </div>
              )}

              {rp.open && !rp.submitted && (
                <div className="fb-report-panel">
                  <textarea
                    className="fb-report-textarea"
                    placeholder="Mô tả điểm chưa chính xác hoặc văn bản cần đối chiếu lại (không bắt buộc)..."
                    value={rp.comment}
                    onChange={(e) => updateReportComment(activeItem.task_id, e.target.value)}
                  />
                  {rp.error && <div className="fb-report-error">{rp.error}</div>}
                  <div className="fb-report-foot">
                    <div className="fb-actions">
                      <button
                        type="button"
                        className="btn-sm"
                        disabled={rp.submitting}
                        onClick={() => toggleReportForm(activeItem.task_id)}
                      >
                        Hủy
                      </button>
                      <button
                        type="button"
                        className="btn-sm ok"
                        disabled={rp.submitting}
                        onClick={() => submitReport(activeItem, "local")}
                      >
                        {rp.submitting ? "Đang gửi…" : "Gửi góp ý"}
                      </button>
                    </div>
                  </div>
                </div>
              )}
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
