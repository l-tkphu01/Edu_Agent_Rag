import React, { useCallback, useEffect, useRef, useState } from "react";
import { INITIAL_SESSIONS, LAW_DOCS, QUICK_SUGGESTIONS } from "../data/lawDocs";
import {
  cancelNode1Request,
  createRequestId,
  runNode1QueryRewrite,
  submitNode1Review,
} from "../services/node1Api";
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

export function LawChatApp({ onOpenAdmin }) {
  const [sessions, setSessions] = useState(INITIAL_SESSIONS);
  const [activeSessionId, setActiveSessionId] = useState(INITIAL_SESSIONS[0].id);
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

  // Trạng thái lượt gọi Node 1 đang chạy (không lưu vào phiên nếu người dùng bấm Tạm dừng)
  const [pendingTurn, setPendingTurn] = useState(null);
  const [elapsedSec, setElapsedSec] = useState(0);
  const activeReqRef = useRef(null);
  const scrollEndRef = useRef(null);
  const inputRef = useRef(null);
  const toastTimerRef = useRef(null);

  const activeSession = sessions.find((s) => s.id === activeSessionId) || null;
  const isLoading = pendingTurn !== null;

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
        cancelNode1Request(activeReqRef.current.requestId);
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

    const restoredQuery = active.query;
    activeReqRef.current = null;
    active.controller.abort();
    cancelNode1Request(active.requestId);

    // Không lưu bất kỳ tin nhắn, kết quả hay lịch sử nào khi người dùng bấm Tạm dừng
    setPendingTurn(null);
    setInput(restoredQuery);
    inputRef.current?.focus();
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

    const requestId = createRequestId();
    const controller = new AbortController();
    activeReqRef.current = { requestId, controller, query, sessionId: targetSessionId };

    // Giữ câu hỏi ở trạng thái tạm (pendingTurn), CHƯA ghi vào session cho đến khi Node 1 trả kết quả
    setPendingTurn({ sessionId: targetSessionId, query });
    setInput("");
    if (inputRef.current) inputRef.current.style.height = "auto";

    try {
      const res = await runNode1QueryRewrite({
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
            contextAnchor: res.output?.context_anchor || "",
            aiItems,
            maxItems: meta?.max_list_items || 5,
            maxUserEditChars: meta?.max_user_edit_chars || 150,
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
            error: `Không kết nối được backend Node 1: ${err.message}`,
            retryQuery: query,
          },
        ],
        query.length > 44 ? `${query.slice(0, 44)}…` : query
      );
    }
  };

  const handleConfirmReview = async (msgId, { aiItems, items, userNote }) => {
    if (!activeSession) return;
    const reviewResult = await submitNode1Review({
      action: "confirm",
      aiItems,
      items,
      userNote,
    });
    replaceMessage(activeSession.id, msgId, {
      id: `up-${Date.now()}`,
      role: "updating",
      queries: reviewResult.sub_queries || items.map((it) => it.text),
      userNote: reviewResult.user_note || "",
    });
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

  const activeDoc = LAW_DOCS[activeCiteId] || LAW_DOCS["lgd-85-k4"];
  const visibleMessages = activeSession?.messages || [];
  const showPendingHere = pendingTurn && pendingTurn.sessionId === activeSession?.id;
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
                      elapsedSec={elapsedSec}
                      activeCiteId={activeCiteId}
                      refOpen={refOpen}
                      onOpenCite={handleOpenCite}
                      onStopLoading={handleStopLoading}
                    />
                    <ChatMessage
                      message={{ id: "pending-ai", role: "loading" }}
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
