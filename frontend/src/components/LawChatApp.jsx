import React, { useCallback, useEffect, useRef, useState } from "react";
import { QUICK_SUGGESTIONS } from "../data/lawDocs";
import {
  cancelChatRequest,
  createPipelineRequestId,
  mapCitationToDoc,
  runChatExecute,
  runChatRewrite,
  runChatWebSearch,
} from "../services/pipelineApi";
import { submitNode1Review } from "../services/node1Api";
import {
  authLogout,
  authMe,
  deleteCloudSession,
  fetchStorageStatus,
  listCloudSessions,
  pruneExpiredGuestSessions,
  saveCloudSession,
} from "../services/sessionApi";
import { ChatMessage } from "./ChatMessage";
import {
  ArrowRightIcon,
  DocIcon,
  MenuIcon,
  SendIcon,
  SidebarToggleIcon,
  StopIcon,
} from "./Icons";
import { LoginModal } from "./LoginModal";
import { ReferenceDrawer } from "./ReferenceDrawer";
import { Sidebar } from "./Sidebar";

const GUEST_SESSIONS_KEY = "edu_rag_guest_sessions_v1";
const GUEST_DOCS_KEY = "edu_rag_guest_docs_v1";
const AUTH_STORAGE_KEY = "edu_rag_auth_v1";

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

function makeUserDisplay(userObj) {
  const safeEmail = String(userObj?.email || "user@edu.vn");
  const safeUsername = String(userObj?.username || "").trim();
  const fullName = String(userObj?.full_name || "").trim();
  const displayName =
    fullName ||
    safeUsername ||
    safeEmail
      .split("@")[0]
      .replace(/[._-]/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase());
  const initials =
    displayName
      .split(/\s+/)
      .filter(Boolean)
      .map((w) => w[0])
      .slice(-2)
      .join("")
      .toUpperCase() || "LG";
  return {
    name: displayName,
    username: safeUsername,
    email: safeUsername ? `@${safeUsername} · ${safeEmail}` : safeEmail,
    initials,
  };
}

function buildNewBlankSession(isGuest) {
  const uid = createPipelineRequestId().slice(0, 12);
  const now = Date.now();
  return {
    id: isGuest ? `guest-${uid}` : `s-${uid}`,
    group: "today",
    title: "Cuộc trò chuyện mới",
    date: "Vừa xong",
    updatedAt: now,
    lastActivityAt: now,
    contextDocs: [],
    messages: [],
    conversationSummary: "",
    conversationHistory: [],
  };
}

function loadInitialGuestSessions() {
  const saved = loadStoredJson(GUEST_SESSIONS_KEY, null);
  const cleaned = pruneExpiredGuestSessions(saved).filter(
    (s) =>
      s &&
      typeof s === "object" &&
      !s.isDemo &&
      Array.isArray(s.messages) &&
      !s.messages.some((m) => m.role === "sample_ai")
  );
  return cleaned.length > 0 ? cleaned : [buildNewBlankSession(true)];
}

function formatCloudSession(c) {
  const rawTs = c.lastActivityAt;
  const ts = typeof rawTs === "number" ? rawTs : Date.parse(rawTs || "");
  const epoch = Number.isFinite(ts) ? ts : Date.now();
  return {
    ...c,
    group: "today",
    updatedAt: epoch,
    lastActivityAt: rawTs || epoch,
    date: Number.isFinite(ts) ? new Date(ts).toLocaleDateString("vi-VN") : "Đã lưu",
  };
}

export function LawChatApp() {
  const [sessions, setSessions] = useState(loadInitialGuestSessions);
  const [activeSessionId, setActiveSessionId] = useState("");
  const [input, setInput] = useState("");
  const [refOpen, setRefOpen] = useState(false);
  const [refWidthPx, setRefWidthPx] = useState(420);
  const [isResizingRef, setIsResizingRef] = useState(false);
  const [refTab, setRefTab] = useState("chunk");
  const [activeCiteId, setActiveCiteId] = useState("");
  const [pdfZoom, setPdfZoom] = useState(1);
  const [sideCollapsed, setSideCollapsed] = useState(false);
  const [mobileSideOpen, setMobileSideOpen] = useState(false);

  const [accessToken, setAccessToken] = useState("");
  const [loggedIn, setLoggedIn] = useState(false);
  const [user, setUser] = useState(null);
  const [storageInfo, setStorageInfo] = useState({
    storage_backend: "sqlite_local",
    supabase_postgres_configured: false,
    supabase_auth_configured: false,
    smtp_configured: false,
    retention_days: 30,
  });
  const [loginOpen, setLoginOpen] = useState(false);
  const [toast, setToast] = useState("");

  const [realDocs, setRealDocs] = useState(() => {
    const saved = loadStoredJson(GUEST_DOCS_KEY, {});
    return saved && typeof saved === "object" ? saved : {};
  });

  const [pendingTurn, setPendingTurn] = useState(null);
  const [elapsedSec, setElapsedSec] = useState(0);
  const activeReqRef = useRef(null);
  const scrollEndRef = useRef(null);
  const inputRef = useRef(null);
  const toastTimerRef = useRef(null);
  const sessionsRef = useRef(sessions);
  const realDocsRef = useRef(realDocs);
  sessionsRef.current = sessions;
  realDocsRef.current = realDocs;

  const activeSession = sessions.find((s) => s.id === activeSessionId) || sessions[0] || null;
  const isLoading = pendingTurn !== null;

  useEffect(() => {
    if (activeSession && activeSession.id !== activeSessionId) {
      setActiveSessionId(activeSession.id);
    }
  }, [activeSession, activeSessionId]);

  useEffect(() => {
    let active = true;
    fetchStorageStatus().then((st) => {
      if (active && st) setStorageInfo(st);
    });
    const savedAuth = loadStoredJson(AUTH_STORAGE_KEY, null);
    if (savedAuth?.accessToken) {
      authMe(savedAuth.accessToken).then(async (verifiedUser) => {
        if (!active) return;
        if (!verifiedUser) {
          window.localStorage.removeItem(AUTH_STORAGE_KEY);
          return;
        }
        setAccessToken(savedAuth.accessToken);
        setUser(makeUserDisplay(verifiedUser));
        setLoggedIn(true);
        try {
          const cloud = await listCloudSessions(savedAuth.accessToken);
          if (!active) return;
          const mergedDocs = {};
          const formatted = cloud.map((c) => {
            Object.assign(mergedDocs, c.realDocs || {});
            return formatCloudSession(c);
          });
          setRealDocs(mergedDocs);
          if (formatted.length > 0) {
            setSessions(formatted);
            setActiveSessionId(formatted[0].id);
          } else {
            const first = buildNewBlankSession(false);
            setSessions([first]);
            setActiveSessionId(first.id);
          }
        } catch {
          // Bỏ qua lỗi mạng khi khôi phục danh sách phiên
        }
      });
    }
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (loggedIn) return;
    try {
      const cleaned = pruneExpiredGuestSessions(sessions).slice(0, 30);
      window.localStorage.setItem(GUEST_SESSIONS_KEY, JSON.stringify(cleaned));
    } catch {
      // Bỏ qua nếu trình duyệt chặn localStorage hoặc hết quota
    }
  }, [sessions, loggedIn]);

  useEffect(() => {
    if (loggedIn) return;
    try {
      window.localStorage.setItem(GUEST_DOCS_KEY, JSON.stringify(realDocs));
    } catch {
      // Bỏ qua nếu hết dung lượng localStorage
    }
  }, [realDocs, loggedIn]);

  const showToast = useCallback((msg) => {
    setToast(msg);
    clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => setToast(""), 2600);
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
      if (activeReqRef.current) {
        activeReqRef.current.controller.abort();
        cancelChatRequest(activeReqRef.current.requestId);
      }
      clearTimeout(toastTimerRef.current);
    };
  }, []);

  const appendMessages = (sessionId, newMsgs, newTitleIfBlank) => {
    const now = Date.now();
    setSessions((prev) =>
      prev.map((s) => {
        if (s.id !== sessionId) return s;
        return {
          ...s,
          title: newTitleIfBlank && s.title === "Cuộc trò chuyện mới" ? newTitleIfBlank : s.title,
          date: "Vừa xong",
          updatedAt: now,
          lastActivityAt: now,
          group: "today",
          messages: [...s.messages, ...newMsgs],
        };
      })
    );
  };

  const replaceMessage = (sessionId, msgId, replacement) => {
    const now = Date.now();
    setSessions((prev) =>
      prev.map((s) => {
        if (s.id !== sessionId) return s;
        return {
          ...s,
          updatedAt: now,
          lastActivityAt: now,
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

    setPendingTurn(null);
    if (active.phase === "rewrite") {
      setInput(active.query);
      inputRef.current?.focus();
    } else if (active.phase === "execute" && active.reviewMsg) {
      replaceMessage(active.sessionId, active.loadingMsgId, active.reviewMsg);
    } else if (active.phase === "web_search" && active.loadingMsgId) {
      removeMessage(active.sessionId, active.loadingMsgId);
    }
    showToast("Đã dừng xử lý — không lưu dữ liệu");
  }, [showToast]);

  const handleSend = async (rawText) => {
    const query = rawText.trim();
    if (!query || isLoading) return;

    let targetSessionId = activeSession?.id;
    if (!targetSessionId) {
      const blank = buildNewBlankSession(!loggedIn);
      blank.title = query.length > 48 ? `${query.slice(0, 48)}…` : query;
      targetSessionId = blank.id;
      setSessions((prev) => [blank, ...prev]);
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

    setPendingTurn({
      sessionId: targetSessionId,
      query,
      label: "Đang tra cứu…",
      phase: "rewrite",
    });
    setInput("");
    if (inputRef.current) inputRef.current.style.height = "auto";

    const shortTitle = query.length > 48 ? `${query.slice(0, 48)}…` : query;

    try {
      const res = await runChatRewrite({
        sessionId: targetSessionId,
        userQuery: query,
        requestId,
        signal: controller.signal,
        useMock: false,
        accessToken: loggedIn ? accessToken : "",
        isGuest: !loggedIn,
        guestConversationSummary: !loggedIn ? activeSession?.conversationSummary || "" : "",
        guestConversationHistory: !loggedIn ? activeSession?.conversationHistory || [] : [],
      });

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
            ? "Tôi chưa phân tích được câu hỏi cần tra cứu, vui lòng nhập rõ ràng hơn."
            : rawErr;
        appendMessages(
          targetSessionId,
          [
            { id: `u-${requestId}`, role: "user", text: query },
            { id: `e-${requestId}`, role: "error", error: errMsg, retryQuery: query },
          ],
          shortTitle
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
        shortTitle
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
            error: `Không kết nối được máy chủ: ${err.message}`,
            retryQuery: query,
          },
        ],
        shortTitle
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
      label: "Đang tra cứu…",
    });
    replaceMessage(sessionId, msgId, {
      id: loadingMsgId,
      role: "loading",
      phase: "execute",
      label: "Đang tra cứu…",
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
        accessToken: loggedIn ? accessToken : "",
        isGuest: !loggedIn,
        guestConversationSummary: !loggedIn ? activeSession?.conversationSummary || "" : "",
        guestConversationHistory: !loggedIn ? activeSession?.conversationHistory || [] : [],
      });

      if (activeReqRef.current?.requestId !== requestId || data.status === "CANCELLED") {
        return;
      }

      activeReqRef.current = null;
      setPendingTurn(null);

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
      const updatedAllDocs = { ...realDocsRef.current, ...newDocs };
      if (Object.keys(newDocs).length > 0) {
        realDocsRef.current = updatedAllDocs;
        setRealDocs(updatedAllDocs);
      }

      const aiMsg = {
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
      };

      const latestSession =
        sessionsRef.current.find((s) => s.id === sessionId) || activeSession;
      const nextSummary = data.history_saved
        ? String(data.conversation_summary || "")
        : latestSession?.conversationSummary || "";
      const nextHistory = data.history_saved
        ? Array.isArray(data.conversation_history)
          ? data.conversation_history
          : latestSession?.conversationHistory || []
        : latestSession?.conversationHistory || [];

      const mergedDocs = [...(latestSession.contextDocs || [])];
      newCiteKeys.forEach((k) => {
        if (!mergedDocs.includes(k)) mergedDocs.push(k);
      });
      const now = Date.now();
      const nextMsgs = latestSession.messages.map((m) =>
        m.id === loadingMsgId || m.id === msgId ? aiMsg : m
      );
      const updatedSessionSnapshot = {
        ...latestSession,
        date: "Vừa xong",
        updatedAt: now,
        lastActivityAt: now,
        contextDocs: mergedDocs,
        messages: nextMsgs,
        conversationSummary: nextSummary,
        conversationHistory: nextHistory,
      };
      setSessions((prev) => prev.map((s) => (s.id === sessionId ? updatedSessionSnapshot : s)));

      if (loggedIn && accessToken) {
        const docsSubset = {};
        (updatedSessionSnapshot.contextDocs || []).forEach((k) => {
          if (updatedAllDocs[k]) docsSubset[k] = updatedAllDocs[k];
        });
        saveCloudSession(accessToken, updatedSessionSnapshot, docsSubset).catch((err) => {
          showToast(`Chưa lưu được phiên lên tài khoản: ${err.message}`);
        });
      }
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

  const handleRunWebSearch = async (selectedItems, { isMock = false } = {}) => {
    if (!activeSession || !selectedItems?.length || isLoading) return;

    const sessionId = activeSession.id;
    const requestId = createPipelineRequestId();
    const controller = new AbortController();
    const loadingMsgId = `web-load-${Date.now()}`;

    activeReqRef.current = {
      phase: "web_search",
      requestId,
      controller,
      sessionId,
      loadingMsgId,
    };

    setPendingTurn({
      sessionId,
      phase: "web_search",
      label: "Đang tra cứu sâu Internet",
    });

    appendMessages(sessionId, [
      {
        id: loadingMsgId,
        role: "loading",
        phase: "web_search",
        label: "Đang tra cứu sâu Internet",
      },
    ]);

    try {
      const settled = await Promise.allSettled(
        selectedItems.map((it) =>
          runChatWebSearch({
            query: it.q_main,
            taskId: it.task_id,
            sessionId,
            useMock: Boolean(isMock),
            signal: controller.signal,
          }).then((data) => ({ taskId: it.task_id, data }))
        )
      );

      if (activeReqRef.current?.requestId !== requestId) {
        return;
      }

      activeReqRef.current = null;
      setPendingTurn(null);

      const webItems = settled.map((entry, idx) => {
        const srcItem = selectedItems[idx];
        if (entry.status === "fulfilled") {
          return {
            task_id: srcItem.task_id || `web-${idx + 1}`,
            q_main: srcItem.q_main,
            status: "ok",
            answer_text: entry.value.data.answer_text || "",
            sources: entry.value.data.sources || [],
            error: "",
          };
        }
        return {
          task_id: srcItem.task_id || `web-${idx + 1}`,
          q_main: srcItem.q_main,
          status: "error",
          answer_text: "",
          sources: [],
          error: entry.reason?.message || "Không thể tra cứu sâu Internet cho câu hỏi này.",
        };
      });

      const okCount = webItems.filter((it) => it.status === "ok").length;
      const errCount = webItems.length - okCount;

      const webAiMsg = {
        id: `web-ai-${Date.now()}`,
        role: "web_ai",
        isMock: Boolean(isMock),
        answerItems: webItems,
      };

      const now = Date.now();
      const baseSession =
        sessionsRef.current.find((s) => s.id === sessionId) || activeSession;
      const updatedSessionSnapshot = {
        ...baseSession,
        updatedAt: now,
        lastActivityAt: now,
        messages: (baseSession.messages || []).map((m) =>
          m.id === loadingMsgId ? webAiMsg : m
        ),
      };

      setSessions((prev) =>
        prev.map((s) => (s.id === sessionId ? updatedSessionSnapshot : s))
      );

      if (loggedIn && accessToken) {
        const docsSubset = {};
        const allDocs = realDocsRef.current || {};
        (updatedSessionSnapshot.contextDocs || []).forEach((k) => {
          if (allDocs[k]) docsSubset[k] = allDocs[k];
        });
        saveCloudSession(accessToken, updatedSessionSnapshot, docsSubset).catch(() => {});
      }

      if (errCount === 0) {
        showToast(`Đã tra cứu sâu Internet cho ${okCount} câu hỏi`);
      } else {
        showToast(`Tra cứu xong: ${okCount} thành công, ${errCount} lỗi`);
      }
    } catch (err) {
      if (err?.name === "AbortError" || activeReqRef.current?.requestId !== requestId) {
        return;
      }
      activeReqRef.current = null;
      setPendingTurn(null);
      removeMessage(sessionId, loadingMsgId);
      showToast(`Không tra cứu được Internet: ${err.message}`);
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
    const blank = buildNewBlankSession(!loggedIn);
    setSessions((prev) => [blank, ...prev]);
    setActiveSessionId(blank.id);
    setActiveCiteId("");
    setRefOpen(false);
    setMobileSideOpen(false);
    inputRef.current?.focus();
    showToast("Đã tạo phiên mới");
  };

  const handleDeleteSession = async (sessionId) => {
    if (isLoading && activeReqRef.current?.sessionId === sessionId) {
      handleStopLoading();
    }
    if (loggedIn && accessToken) {
      try {
        const deleted = await deleteCloudSession(accessToken, sessionId);
        if (!deleted) {
          showToast("Không xóa được phiên trên máy chủ.");
        }
      } catch (err) {
        showToast(`Chưa xóa được phiên trên máy chủ: ${err.message}`);
        return;
      }
    }
    setSessions((prev) => {
      const remaining = prev.filter((s) => s.id !== sessionId);
      if (remaining.length === 0) {
        const blank = buildNewBlankSession(!loggedIn);
        setActiveSessionId(blank.id);
        setActiveCiteId("");
        setRefOpen(false);
        return [blank];
      }
      if (activeSessionId === sessionId) {
        setActiveSessionId(remaining[0].id);
        setActiveCiteId("");
        setRefOpen(false);
      }
      return remaining;
    });
    showToast("Đã xóa phiên chat");
  };

  const handleSelectSession = (id) => {
    if (isLoading) handleStopLoading();
    setActiveSessionId(id);
    const chosen = sessions.find((s) => s.id === id);
    if (chosen && (!chosen.contextDocs || chosen.contextDocs.length === 0)) {
      setActiveCiteId("");
    }
    setMobileSideOpen(false);
  };

  const handleOpenCite = (citeId) => {
    setActiveCiteId(citeId);
    setRefTab("chunk");
    setRefOpen(true);
    setMobileSideOpen(false);
  };

  const clampRefWidth = useCallback((raw) => {
    const maxW = Math.floor(window.innerWidth * 0.5);
    const minW = Math.min(340, maxW);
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
    setRefWidthPx((prev) => (prev >= maxW - 12 ? clampRefWidth(420) : maxW));
  }, [clampRefWidth]);

  const refWide =
    typeof window !== "undefined" && refWidthPx >= Math.floor(window.innerWidth * 0.5) - 12;

  const handleCopyQuote = (doc) => {
    if (!doc) return;
    const snippet = doc.quoteSnippet || doc.parentText || "";
    const name = String(doc.docName || "").trim();
    const code = String(doc.docCode || "").trim();
    const title = code && !name.toLowerCase().includes(code.toLowerCase()) ? `${name} (${code})` : name;
    const text = `${title} - ${doc.locationTag || doc.article}: "${snippet}"`;
    navigator.clipboard?.writeText(text).catch(() => {});
    showToast("Đã sao chép trích dẫn");
  };

  const handleAuthenticated = async ({ accessToken: token, user: authUser }) => {
    const display = makeUserDisplay(authUser);
    setAccessToken(token);
    setUser(display);
    setLoggedIn(true);
    setLoginOpen(false);
    setActiveCiteId("");
    setRefOpen(false);
    try {
      window.localStorage.setItem(
        AUTH_STORAGE_KEY,
        JSON.stringify({
          accessToken: token,
          email: authUser?.email,
          full_name: authUser?.full_name,
          username: authUser?.username,
        })
      );
      const cloud = await listCloudSessions(token);
      const mergedDocs = {};
      const formatted = cloud.map((c) => {
        Object.assign(mergedDocs, c.realDocs || {});
        return formatCloudSession(c);
      });
      setRealDocs(mergedDocs);
      if (formatted.length > 0) {
        setSessions(formatted);
        setActiveSessionId(formatted[0].id);
      } else {
        const blank = buildNewBlankSession(false);
        setSessions([blank]);
        setActiveSessionId(blank.id);
      }
    } catch (err) {
      showToast(`Đã đăng nhập nhưng lỗi tải phiên: ${err.message}`);
    }
    showToast(`Xin chào ${display.name}`);
  };

  const handleLogout = async () => {
    await authLogout(accessToken);
    window.localStorage.removeItem(AUTH_STORAGE_KEY);
    setAccessToken("");
    setUser(null);
    setLoggedIn(false);
    setActiveCiteId("");
    setRefOpen(false);
    const nextSessions = loadInitialGuestSessions();
    setSessions(nextSessions);
    setActiveSessionId(nextSessions[0].id);
    setRealDocs(loadStoredJson(GUEST_DOCS_KEY, {}));
    showToast("Đã chuyển sang chế độ Khách (lưu trên máy)");
  };

  const storageLabel = loggedIn
    ? `Đã đồng bộ tài khoản · Lưu ${storageInfo.retention_days || 30} ngày`
    : `Chế độ khách · Lưu trên máy ${storageInfo.retention_days || 30} ngày`;

  const activeDoc = activeCiteId ? realDocs[activeCiteId] || null : null;
  const visibleMessages = activeSession?.messages || [];
  const showPendingHere =
    pendingTurn && pendingTurn.phase === "rewrite" && pendingTurn.sessionId === activeSession?.id;
  const isEmpty = visibleMessages.length === 0 && !showPendingHere;

  const shellClasses = [
    "app-shell",
    sideCollapsed ? "side-collapsed" : "",
    refOpen ? "ref-open" : "",
    isResizingRef ? "is-resizing" : "",
    mobileSideOpen ? "side-mobile-open" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={shellClasses} style={{ "--ref-width": `${refWidthPx}px` }}>
      <div
        className="mobile-backdrop"
        onClick={() => setMobileSideOpen(false)}
        aria-hidden="true"
      />

      <Sidebar
        sessions={sessions}
        activeSession={activeSession}
        docMap={realDocs}
        storageLabel={storageLabel}
        onSelectSession={handleSelectSession}
        onDeleteSession={handleDeleteSession}
        onNewChat={handleNewChat}
        onOpenCite={handleOpenCite}
        onToggleCollapse={() => setSideCollapsed((v) => !v)}
        loggedIn={loggedIn}
        user={user || { name: "Khách", email: "Lưu cục bộ trên máy", initials: "KH" }}
        onOpenLogin={() => setLoginOpen(true)}
        onLogout={handleLogout}
      />

      <main className="chat-stage" aria-label="Khung hỏi đáp pháp luật">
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
            {sideCollapsed && (
              <button
                type="button"
                className="btn-side-expand"
                onClick={() => setSideCollapsed(false)}
                title="Mở rộng thanh bên"
                aria-label="Mở rộng thanh bên"
              >
                <SidebarToggleIcon size={16} />
              </button>
            )}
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
              <div className="hero-workspace">
                <div className="hero-brand-row">
                  <img
                    src="/logos/legal-education-horizontal-brand.svg"
                    alt="Legal Education — Luật Giáo dục Việt Nam"
                    className="welcome-brand-banner"
                  />
                  <h1 className="hero-title">Tra cứu Pháp luật Giáo dục Việt Nam</h1>
                  <p className="hero-subtitle">
                    Hỏi đáp pháp luật giáo dục Việt Nam từ mầm non đến đại học — câu trả lời ngắn
                    gọn, rõ ràng và dẫn thẳng tới văn bản gốc.
                  </p>
                </div>

                <div className="hero-composer">
                  <textarea
                    ref={inputRef}
                    rows={2}
                    value={input}
                    placeholder="Nhập câu hỏi..."
                    onChange={(e) => {
                      setInput(e.target.value);
                      e.target.style.height = "auto";
                      e.target.style.height = `${Math.min(160, Math.max(58, e.target.scrollHeight))}px`;
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        if (!isLoading && input.trim()) handleSend(input);
                      }
                    }}
                  />
                  <div className="hero-composer-bar" style={{ justifyContent: "flex-end" }}>
                    <button
                      type="button"
                      className="btn-hero-submit"
                      disabled={!input.trim() || isLoading}
                      onClick={() => handleSend(input)}
                    >
                      <span>Tra cứu</span>
                      <ArrowRightIcon size={15} />
                    </button>
                  </div>
                </div>

                <div className="prompt-list" aria-label="Gợi ý câu hỏi nhanh">
                  {QUICK_SUGGESTIONS.map((item) => (
                    <button
                      type="button"
                      key={item.id}
                      className="prompt-row"
                      onClick={() => handleSend(item.text)}
                    >
                      <span className="prompt-tag">{item.tag}</span>
                      <span className="prompt-text">{item.text}</span>
                      <span className="prompt-arrow" aria-hidden="true">
                        <ArrowRightIcon size={14} />
                      </span>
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
                    sessionId={activeSession?.id || ""}
                    accessToken={accessToken}
                    docMap={realDocs}
                    elapsedSec={elapsedSec}
                    activeCiteId={activeCiteId}
                    refOpen={refOpen}
                    isBusy={isLoading}
                    onOpenCite={handleOpenCite}
                    onStopLoading={handleStopLoading}
                    onConfirmReview={handleConfirmReview}
                    onCancelReview={handleCancelReview}
                    onRunWebSearch={handleRunWebSearch}
                    onRetryError={handleRetryError}
                    onNotify={showToast}
                  />
                ))}

                {showPendingHere && (
                  <>
                    <ChatMessage
                      message={{ id: "pending-user", role: "user", text: pendingTurn.query }}
                      sessionId={activeSession?.id || ""}
                      docMap={realDocs}
                      elapsedSec={elapsedSec}
                      activeCiteId={activeCiteId}
                      refOpen={refOpen}
                      onOpenCite={handleOpenCite}
                      onStopLoading={handleStopLoading}
                    />
                    <ChatMessage
                      message={{
                        id: "pending-ai",
                        role: "loading",
                        phase: "rewrite",
                        label: pendingTurn.label,
                      }}
                      sessionId={activeSession?.id || ""}
                      docMap={realDocs}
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

        {!isEmpty && (
          <div className="composer-wrap">
            <div className="composer">
              <textarea
                ref={inputRef}
                rows={1}
                value={input}
                placeholder="Nhập câu hỏi..."
                onChange={(e) => {
                  setInput(e.target.value);
                  e.target.style.height = "auto";
                  e.target.style.height = `${Math.min(132, e.target.scrollHeight)}px`;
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
                  title="Dừng xử lý ngay"
                  aria-label="Dừng xử lý"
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
        )}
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
      />

      <LoginModal
        open={loginOpen}
        supabaseReady={Boolean(storageInfo.supabase_auth_configured)}
        smtpReady={Boolean(storageInfo.smtp_configured)}
        onClose={() => setLoginOpen(false)}
        onAuthenticated={handleAuthenticated}
      />

      {toast && (
        <div className="toast" role="status" aria-live="polite">
          {toast}
        </div>
      )}
    </div>
  );
}
