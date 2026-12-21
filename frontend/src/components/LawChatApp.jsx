import React, { useCallback, useEffect, useRef, useState } from "react";
import { INITIAL_SESSIONS, LAW_DOCS, QUICK_SUGGESTIONS } from "../data/lawDocs";
import {
  cancelChatRequest,
  createPipelineRequestId,
  getCitationKey,
  mapCitationToDoc,
  runChatExecute,
  runChatRewrite,
} from "../services/pipelineApi";
import { submitNode1Review } from "../services/node1Api";
import { ChatMessage } from "./ChatMessage";
import { BrandBookIcon, DocIcon, MenuIcon, SendIcon, StopIcon } from "./Icons";
import { LoginModal } from "./LoginModal";
import { ReferenceDrawer } from "./ReferenceDrawer";
import { Sidebar } from "./Sidebar";

const DEFAULT_USER = {
  name: "Minh Nguyễn",
  email: "minh.nguyen@hcmue.edu.vn",
  initials: "MN",
};

const STORAGE_KEY_SESSIONS = "edu_rag_sessions_v1";
const STORAGE_KEY_DOCS = "edu_rag_real_docs_v1";

function loadStoredJson(key, fallback) {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    return parsed ?? fallback;
  } catch {
    return fallback;
  }
}

export function LawChatApp({ onOpenAdmin }) {
  const [sessions, setSessions] = useState(() => {
    const saved = loadStoredJson(STORAGE_KEY_SESSIONS, null);
    return Array.isArray(saved) && saved.length > 0 ? saved : INITIAL_SESSIONS;
  });
  const [activeSessionId, setActiveSessionId] = useState(() => {
    const saved = loadStoredJson(STORAGE_KEY_SESSIONS, null);
    return Array.isArray(saved) && saved.length > 0 ? saved[0].id : INITIAL_SESSIONS[0].id;
  });
  const [input, setInput] = useState("");
  const [refOpen, setRefOpen] = useState(false);
  const [refWidthPx, setRefWidthPx] = useState(390);
  const [isResizingRef, setIsResizingRef] = useState(false);
  const [refTab, setRefTab] = useState("chunk");
  const [activeCiteId, setActiveCiteId] = useState("lgd-85-k4");
  const [pdfZoom, setPdfZoom] = useState(1);
  const [mobileSideOpen, setMobileSideOpen] = useState(false);
  const [loggedIn, setLoggedIn] = useState(true);
  const [user, setUser] = useState(DEFAULT_USER);
  const [loginOpen, setLoginOpen] = useState(false);
  const [toast, setToast] = useState("");

  // Bản đồ trích dẫn thật từ backend (chunk_id::start:end -> doc cho ReferenceDrawer & Sidebar)
  const [realDocs, setRealDocs] = useState(() => {
    const saved = loadStoredJson(STORAGE_KEY_DOCS, {});
    return saved && typeof saved === "object" ? saved : {};
  });

  useEffect(() => {
    try {
      // Giữ tối đa 20 phiên gần nhất trong localStorage tránh tràn quota trình duyệt
      window.localStorage.setItem(STORAGE_KEY_SESSIONS, JSON.stringify(sessions.slice(0, 20)));
    } catch {
      // Bỏ qua nếu trình duyệt chặn localStorage hoặc hết dung lượng
    }
  }, [sessions]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY_DOCS, JSON.stringify(realDocs));
    } catch {
      // Bỏ qua nếu hết dung lượng localStorage
    }
  }, [realDocs]);
  // Trạng thái lượt gọi backend đang chạy (không lưu vào phiên nếu người dùng bấm Tạm dừng)
  const [pendingTurn, setPendingTurn] = useState(null);
  const [elapsedSec, setElapsedSec] = useState(0);
  const activeReqRef = useRef(null);
  const scrollEndRef = useRef(null);
  const inputRef = useRef(null);
  const toastTimerRef = useRef(null);

  const activeSession = sessions.find((s) => s.id === activeSessionId) || null;
  const isLoading = pendingTurn !== null;
  const docMap = { ...LAW_DOCS, ...realDocs };

  const showToast = useCallback((msg) => {
    setToast(msg);
    clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => setToast(""), 2400);
  }, []);

  useEffect(() => {
    if (!isLoading) {
      setElapsedSec(0);
      return undefined;
    }
    const start = Date.now();
    const timer = setInterval(() => {
      setElapsedSec((Date.now() - start) / 1000);
    }, 100);
    return () => clearInterval(timer);
  }, [isLoading]);

  useEffect(() => {
    scrollEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeSession?.messages?.length, pendingTurn]);

  useEffect(() => {
    return () => {
      // Dọn dẹp request đang chạy nếu component bị gỡ
      if (activeReqRef.current) {
        activeReqRef.current.controller.abort();
        cancelChatRequest(activeReqRef.current.requestId);
      }
      clearTimeout(toastTimerRef.current);
    };
  }, []);

  const appendMessages = (sessionId, newMsgs, newTitleIfBlank) => {
    setSessions((prev) =>
      prev.map((s) => {
        if (s.id !== sessionId) return s;
        return {
          ...s,
          title: newTitleIfBlank && s.title === "Cuộc trò chuyện mới" ? newTitleIfBlank : s.title,
          messages: [...s.messages, ...newMsgs],
        };
      })
    );
  };

  const replaceMessage = (sessionId, msgId, replacement) => {
    setSessions((prev) =>
      prev.map((s) => {
        if (s.id !== sessionId) return s;
        return {
          ...s,
          messages: s.messages.map((m) => (m.id === msgId ? replacement : m)),
        };
      })
    );
  };

  const removeMessage = (sessionId, msgId) => {
    setSessions((prev) =>
      prev.map((s) => {
        if (s.id !== sessionId) return s;
        return { ...s, messages: s.messages.filter((m) => m.id !== msgId) };
      })
    );
  };

  const handleStopLoading = useCallback(() => {
    const active = activeReqRef.current;
    if (!active) return;

    activeReqRef.current = null;
    active.controller.abort();
    cancelChatRequest(active.requestId);

    // Không lưu bất kỳ tin nhắn, kết quả hay lịch sử nào khi người dùng bấm Tạm dừng
    setPendingTurn(null);
    if (active.phase === "rewrite") {
      setInput(active.query);
      inputRef.current?.focus();
    } else if (active.phase === "execute" && active.reviewMsg) {
      replaceMessage(active.sessionId, active.loadingMsgId, active.reviewMsg);
    }
    showToast("Đã tạm dừng — không lưu dữ liệu");
  }, [showToast]);

  const handleSend = async (rawText) => {
    const query = rawText.trim();
    if (!query || isLoading) return;

    const targetSessionId = activeSession ? activeSession.id : `s-${Date.now()}`;
    if (!activeSession) {
      setSessions((prev) => [
        {
          id: targetSessionId,
          group: "today",
          title: query.length > 44 ? `${query.slice(0, 44)}…` : query,
          date: "Vừa xong",
          contextDocs: [],
          messages: [],
        },
        ...prev,
      ]);
      setActiveSessionId(targetSessionId);
    }

    const requestId = createPipelineRequestId();
    const controller = new AbortController();
    activeReqRef.current = {
      phase: "rewrite",
      requestId,
      controller,
      query,
      sessionId: targetSessionId,
    };

    // Giữ câu hỏi ở trạng thái tạm (pendingTurn), CHƯA ghi vào session cho đến khi Node 1 trả kết quả
    setPendingTurn({
      sessionId: targetSessionId,
      query,
      label: "Đang phân tích câu hỏi…",
      phase: "rewrite",
    });
    setInput("");
    if (inputRef.current) inputRef.current.style.height = "auto";

    try {
      const res = await runChatRewrite({
        sessionId: targetSessionId,
        userQuery: query,
        requestId,
        signal: controller.signal,
        useMock: false,
      });

      // Nếu người dùng đã bấm Tạm dừng đúng lúc response vừa về -> bỏ qua hoàn toàn
      if (activeReqRef.current?.requestId !== requestId || res.status === "CANCELLED") {
        return;
      }

      activeReqRef.current = null;
      setPendingTurn(null);

      const meta = res.output?.node1_meta;
      const aiItems = res.output?.query_items || [];
      if (res.status !== "PASS" || !aiItems.length || meta?.status !== "ok") {
        const rawErr = meta?.error || res.error || "";
        const errMsg =
          rawErr.includes("Không tách được câu hỏi hợp lệ") || !rawErr
            ? "Tôi chưa phân tích được câu hỏi cần tra cứu, vui lòng nhập rõ ràng hơn"
            : rawErr;
        appendMessages(
          targetSessionId,
          [
            { id: `u-${requestId}`, role: "user", text: query },
            { id: `e-${requestId}`, role: "error", error: errMsg, retryQuery: query },
          ],
          query.length > 44 ? `${query.slice(0, 44)}…` : query
        );
        return;
      }

      appendMessages(
        targetSessionId,
        [
          { id: `u-${requestId}`, role: "user", text: query },
          {
            id: `r-${requestId}`,
            role: "review",
            origQuery: query,
            contextAnchor: res.output?.context_anchor || "",
            aiItems,
            maxItems: meta?.max_list_items || 5,
            maxUserEditChars: meta?.max_user_edit_chars || 150,
            rawItemCount: meta?.raw_item_count || aiItems.length,
            truncatedItemCount: meta?.truncated_item_count || 0,
          },
        ],
        query.length > 44 ? `${query.slice(0, 44)}…` : query
      );
    } catch (err) {
      if (err.name === "AbortError" || activeReqRef.current?.requestId !== requestId) {
        return;
      }
      activeReqRef.current = null;
      setPendingTurn(null);
      appendMessages(
        targetSessionId,
        [
          { id: `u-${requestId}`, role: "user", text: query },
          {
            id: `e-${requestId}`,
            role: "error",
            error: `Không kết nối được backend: ${err.message}`,
            retryQuery: query,
          },
        ],
        query.length > 44 ? `${query.slice(0, 44)}…` : query
      );
    }
  };

  const handleConfirmReview = async (msgId, { aiItems, items, userNote }) => {
    if (!activeSession || isLoading) return;
    const sessionId = activeSession.id;
    const reviewMsg = activeSession.messages.find((m) => m.id === msgId) || null;
    const origQuery = reviewMsg?.origQuery || items.map((it) => it.text).join(" ");
    const requestId = createPipelineRequestId();
    const turnId = `turn-${Date.now()}`;
    const controller = new AbortController();
    const loadingMsgId = `pipe-load-${requestId}`;

    activeReqRef.current = {
      phase: "execute",
      requestId,
      controller,
      sessionId,
      reviewMsg,
      loadingMsgId,
    };
    setPendingTurn({
      sessionId,
      query: "",
      phase: "execute",
      label: "Đang tra cứu kho luật & kiểm duyệt câu trả lời…",
    });
    replaceMessage(sessionId, msgId, {
      id: loadingMsgId,
      role: "loading",
      label: "Đang tra cứu kho luật & kiểm duyệt câu trả lời…",
    });

    try {
      const data = await runChatExecute({
        sessionId,
        turnId,
        userQuery: origQuery,
        aiItems,
        items,
        userNote,
        requestId,
        signal: controller.signal,
        useMock: false,
      });

      if (activeReqRef.current?.requestId !== requestId || data.status === "CANCELLED") {
        return;
      }

      activeReqRef.current = null;
      setPendingTurn(null);

      // Đăng ký toàn bộ trích dẫn thật vào realDocs và danh sách chip ngữ cảnh Sidebar
      const newDocs = {};
      const newCiteKeys = [];
      (data.answer_items || []).forEach((ans) => {
        (ans.citations || []).forEach((cite) => {
          const doc = mapCitationToDoc(cite);
          newDocs[doc.id] = doc;
          if (!newCiteKeys.includes(doc.id)) {
            newCiteKeys.push(doc.id);
          }
        });
      });
      if (Object.keys(newDocs).length > 0) {
        setRealDocs((prev) => ({ ...prev, ...newDocs }));
      }
      if (newCiteKeys.length > 0) {
        setSessions((prev) =>
          prev.map((s) => {
            if (s.id !== sessionId) return s;
            const merged = [...(s.contextDocs || [])];
            newCiteKeys.forEach((k) => {
              if (!merged.includes(k)) merged.push(k);
            });
            return { ...s, contextDocs: merged };
          })
        );
      }

      replaceMessage(sessionId, loadingMsgId, {
        id: `ai-${requestId}`,
        role: "pipeline_ai",
        answerItems: data.answer_items || [],
        summary: data.summary || null,
        checklistItems: data.checklist_items || [],
        completedTasks: data.completed_tasks || [],
        allListDone: Boolean(data.all_list_done),
        historySaved: Boolean(data.history_saved),
        elapsedMs: data.elapsed_ms || 0,
        isMock: Boolean(data.is_mock),
      });
    } catch (err) {
      if (err.name === "AbortError" || activeReqRef.current?.requestId !== requestId) {
        return;
      }
      activeReqRef.current = null;
      setPendingTurn(null);
      if (reviewMsg) {
        replaceMessage(sessionId, loadingMsgId, reviewMsg);
      }
      showToast(`Không chạy được tra cứu: ${err.message}`);
    }
  };

  const handleCancelReview = async (msgId) => {
    if (!activeSession) return;
    try {
      await submitNode1Review({ action: "cancel", aiItems: [], items: [], userNote: "" });
    } catch {
      // Hủy phía giao diện vẫn thực hiện ngay
    }
    removeMessage(activeSession.id, msgId);
    showToast("Đã hủy danh sách yêu cầu");
  };

  const handleRetryError = (retryQuery, errMsgId) => {
    if (!activeSession) return;
    removeMessage(activeSession.id, errMsgId);
    handleSend(retryQuery);
  };

  const handleNewChat = () => {
    if (isLoading) handleStopLoading();
    const blank = {
      id: `new-${Date.now()}`,
      group: "today",
      title: "Cuộc trò chuyện mới",
      date: "Vừa xong",
      contextDocs: [],
      messages: [],
    };
    setSessions((prev) => [blank, ...prev]);
    setActiveSessionId(blank.id);
    setRefOpen(false);
    setMobileSideOpen(false);
    inputRef.current?.focus();
  };

  const handleSelectSession = (id) => {
    if (isLoading) handleStopLoading();
    setActiveSessionId(id);
    setMobileSideOpen(false);
  };

  const handleOpenCite = (citeId) => {
    setActiveCiteId(citeId);
    setRefOpen(true);
    setMobileSideOpen(false);
  };

  // Giới hạn chiều rộng khung Trích dẫn: tối thiểu 320px, tối đa đúng 50% màn hình
  const clampRefWidth = useCallback((raw) => {
    const maxW = Math.floor(window.innerWidth * 0.5);
    const minW = Math.min(320, maxW);
    return Math.max(minW, Math.min(maxW, Math.round(raw)));
  }, []);

  useEffect(() => {
    const onWindowResize = () => setRefWidthPx((prev) => clampRefWidth(prev));
    window.addEventListener("resize", onWindowResize);
    return () => window.removeEventListener("resize", onWindowResize);
  }, [clampRefWidth]);

  const handleStartResize = useCallback(
    (e) => {
      e.preventDefault();
      setIsResizingRef(true);

      const onMove = (moveEvt) => {
        setRefWidthPx(clampRefWidth(window.innerWidth - moveEvt.clientX));
      };
      const onUp = () => {
        setIsResizingRef(false);
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [clampRefWidth]
  );

  const handleToggleRefWide = useCallback(() => {
    const maxW = Math.floor(window.innerWidth * 0.5);
    setRefWidthPx((prev) => (prev >= maxW - 12 ? clampRefWidth(390) : maxW));
  }, [clampRefWidth]);

  const refWide = typeof window !== "undefined" && refWidthPx >= Math.floor(window.innerWidth * 0.5) - 12;

  const handleCopyQuote = (doc) => {
    if (doc.isReal) {
      const snippet = doc.quoteSnippet || doc.parentText;
      const text = `${doc.docName}${doc.docCode ? ` (${doc.docCode})` : ""} - ${doc.locationTag}: "${snippet}"`;
      navigator.clipboard?.writeText(text).catch(() => {});
      showToast("Đã sao chép trích dẫn");
      return;
    }
    const matched = doc.clauses.find((c) => c.matched);
    const text = `${doc.docName} (${doc.docCode}) - ${doc.locationTag}: "${matched?.text || ""}"`;
    navigator.clipboard?.writeText(text).catch(() => {});
    showToast("Đã sao chép trích dẫn");
  };

  const handleLogin = (email) => {
    const namePart = email
      .split("@")[0]
      .replace(/[._-]/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase());
    const initials =
      namePart
        .split(" ")
        .map((w) => w[0])
        .slice(0, 2)
        .join("")
        .toUpperCase() || "LG";
    setUser({ name: namePart, email, initials });
    setLoggedIn(true);
    setLoginOpen(false);
    showToast(`Xin chào ${namePart}`);
  };

  const activeDoc = docMap[activeCiteId] || LAW_DOCS["lgd-85-k4"];
  const visibleMessages = activeSession?.messages || [];
  const showPendingHere =
    pendingTurn && pendingTurn.phase === "rewrite" && pendingTurn.sessionId === activeSession?.id;
  const isEmpty = !visibleMessages.length && !showPendingHere;

  const shellClasses = [
    "app-shell",
    refOpen ? "ref-open" : "",
    isResizingRef ? "is-resizing" : "",
    mobileSideOpen ? "side-mobile-open" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={shellClasses} style={{ "--ref-width": `${refWidthPx}px` }}>
      <Sidebar
        sessions={sessions}
        activeSession={activeSession}
        docMap={docMap}
        onSelectSession={handleSelectSession}
        onNewChat={handleNewChat}
        onOpenCite={handleOpenCite}
        onOpenAdmin={onOpenAdmin}
        loggedIn={loggedIn}
        user={user}
        onOpenLogin={() => setLoginOpen(true)}
        onLogout={() => {
          setLoggedIn(false);
          showToast("Đã đăng xuất");
        }}
      />

      <main className="chat-stage" aria-label="Khung hỏi đáp">
        <header className="chat-topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="btn-mobile-menu"
              onClick={() => setMobileSideOpen((v) => !v)}
              aria-label="Mở thanh bên"
            >
              <MenuIcon />
            </button>
            <div className="chat-title">{activeSession?.title || "Cuộc trò chuyện mới"}</div>
          </div>

          <button
            type="button"
            className={`btn-ref-toggle ${refOpen ? "active" : ""}`}
            aria-expanded={refOpen}
            onClick={() => setRefOpen((v) => !v)}
          >
            <DocIcon size={15} />
            <span>{refOpen ? "Ẩn trích dẫn" : "Văn bản gốc PDF"}</span>
          </button>
        </header>

        <div className="chat-messages">
          <div className="chat-thread">
            {isEmpty ? (
              <div className="welcome">
                <div className="welcome-emblem">
                  <BrandBookIcon size={28} />
                </div>
                <h2>Bạn cần tra cứu quy định giáo dục nào?</h2>
                <p>
                  Đặt câu hỏi để tách rõ từng yêu cầu, chỉnh sửa trực tiếp trước khi tra cứu văn
                  bản luật.
                </p>
                <div className="suggestion-grid">
                  {QUICK_SUGGESTIONS.map((item, idx) => (
                    <button
                      type="button"
                      key={idx}
                      className="suggestion-btn"
                      onClick={() => handleSend(item.text)}
                    >
                      {item.text}
                      <small>{item.meta}</small>
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <>
                {visibleMessages.map((msg) => (
                  <ChatMessage
                    key={msg.id}
                    message={msg}
                    docMap={docMap}
                    elapsedSec={elapsedSec}
                    activeCiteId={activeCiteId}
                    refOpen={refOpen}
                    onOpenCite={handleOpenCite}
                    onStopLoading={handleStopLoading}
                    onConfirmReview={handleConfirmReview}
                    onCancelReview={handleCancelReview}
                    onRetryError={handleRetryError}
                    onNotify={showToast}
                  />
                ))}

                {showPendingHere && (
                  <>
                    <ChatMessage
                      message={{ id: "pending-user", role: "user", text: pendingTurn.query }}
                      docMap={docMap}
                      elapsedSec={elapsedSec}
                      activeCiteId={activeCiteId}
                      refOpen={refOpen}
                      onOpenCite={handleOpenCite}
                      onStopLoading={handleStopLoading}
                    />
                    <ChatMessage
                      message={{ id: "pending-ai", role: "loading", label: pendingTurn.label }}
                      docMap={docMap}
                      elapsedSec={elapsedSec}
                      activeCiteId={activeCiteId}
                      refOpen={refOpen}
                      onOpenCite={handleOpenCite}
                      onStopLoading={handleStopLoading}
                    />
                  </>
                )}
              </>
            )}
            <div ref={scrollEndRef} />
          </div>
        </div>

        <div className="composer-wrap">
          <div className="composer">
            <textarea
              ref={inputRef}
              rows={1}
              value={input}
              placeholder="Hỏi về học phí, sinh viên sư phạm, chuẩn giáo viên, miễn giảm…"
              onChange={(e) => {
                setInput(e.target.value);
                e.target.style.height = "auto";
                e.target.style.height = `${Math.min(128, e.target.scrollHeight)}px`;
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  if (!isLoading) handleSend(input);
                }
              }}
            />

            {isLoading ? (
              <button
                type="button"
                className="btn-send stop-mode"
                onClick={handleStopLoading}
                title="Tạm dừng"
                aria-label="Tạm dừng xử lý"
              >
                <StopIcon size={14} />
              </button>
            ) : (
              <button
                type="button"
                className="btn-send"
                disabled={!input.trim()}
                onClick={() => handleSend(input)}
                aria-label="Gửi câu hỏi"
              >
                <SendIcon />
              </button>
            )}
          </div>
        </div>
      </main>

      <ReferenceDrawer
        doc={activeDoc}
        open={refOpen}
        wide={refWide}
        isResizing={isResizingRef}
        activeTab={refTab}
        pdfZoom={pdfZoom}
        onStartResize={handleStartResize}
        onToggleWide={handleToggleRefWide}
        onClose={() => setRefOpen(false)}
        onTabChange={setRefTab}
        onZoomChange={setPdfZoom}
        onCopyQuote={handleCopyQuote}
        onNotify={showToast}
      />

      <LoginModal open={loginOpen} onClose={() => setLoginOpen(false)} onSubmit={handleLogin} />

      {toast && (
        <div className="toast" role="status" aria-live="polite">
          {toast}
        </div>
      )}
    </div>
  );
}
