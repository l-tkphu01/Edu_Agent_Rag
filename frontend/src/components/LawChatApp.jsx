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
import { DocIcon, MenuIcon, SendIcon, StopIcon } from "./Icons";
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
  return {
    id: isGuest ? `guest-${uid}` : `s-${uid}`,
    group: "today",
    title: "Cuộc trò chuyện mới",
    date: "Vừa xong",
    contextDocs: [],
    messages: [],
    conversationSummary: "",
    conversationHistory: [],
    lastActivityAt: Date.now(),
  };
}

function seedDemoSessions() {
  return INITIAL_SESSIONS.map((s) => ({
    ...s,
    isDemo: true,
    conversationSummary: "",
    conversationHistory: [],
    lastActivityAt: Date.now(),
  }));
}

export function LawChatApp() {
  const [sessions, setSessions] = useState(() => {
    const saved = loadStoredJson(GUEST_SESSIONS_KEY, null);
    const cleaned = pruneExpiredGuestSessions(saved);
    return cleaned.length > 0 ? cleaned : seedDemoSessions();
  });
  const [activeSessionId, setActiveSessionId] = useState(() => {
    const saved = loadStoredJson(GUEST_SESSIONS_KEY, null);
    const cleaned = pruneExpiredGuestSessions(saved);
    return cleaned.length > 0 ? cleaned[0].id : INITIAL_SESSIONS[0].id;
  });
  const [input, setInput] = useState("");
  const [refOpen, setRefOpen] = useState(false);
  const [refWidthPx, setRefWidthPx] = useState(390);
  const [isResizingRef, setIsResizingRef] = useState(false);
  const [refTab, setRefTab] = useState("chunk");
  const [activeCiteId, setActiveCiteId] = useState("lgd-85-k4");
  const [pdfZoom, setPdfZoom] = useState(1);
  const [mobileSideOpen, setMobileSideOpen] = useState(false);
  // Mặc định là Khách (lưu riêng trong localStorage máy này); chỉ đồng bộ Supabase khi đã đăng nhập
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

  // Bản đồ trích dẫn thật từ backend (chunk_id::start:end -> doc cho ReferenceDrawer & Sidebar)
  const [realDocs, setRealDocs] = useState(() => {
    const saved = loadStoredJson(GUEST_DOCS_KEY, {});
    return saved && typeof saved === "object" ? saved : {};
  });

  // Kiểm tra trạng thái backend Supabase & khôi phục token đã lưu (nếu có)
  useEffect(() => {
    fetchStorageStatus().then((st) => {
      if (st) setStorageInfo(st);
    });
    const savedAuth = loadStoredJson(AUTH_STORAGE_KEY, null);
    if (savedAuth?.accessToken) {
      authMe(savedAuth.accessToken).then(async (verifiedUser) => {
        if (!verifiedUser) {
          window.localStorage.removeItem(AUTH_STORAGE_KEY);
          return;
        }
        setAccessToken(savedAuth.accessToken);
        setUser(makeUserDisplay(verifiedUser));
        setLoggedIn(true);
        try {
          const cloud = await listCloudSessions(savedAuth.accessToken);
          const mergedDocs = {};
          const formatted = cloud.map((c) => {
            Object.assign(mergedDocs, c.realDocs || {});
            return {
              ...c,
              group: "today",
              date: c.lastActivityAt ? new Date(c.lastActivityAt).toLocaleDateString("vi-VN") : "Đã lưu",
            };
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
  }, []);

  // Ở chế độ Khách (chưa đăng nhập): chỉ lưu cục bộ trong localStorage và tự xóa phiên quá 30 ngày
  useEffect(() => {
    if (loggedIn) return;
    try {
      const cleaned = pruneExpiredGuestSessions(sessions).slice(0, 30);
      window.localStorage.setItem(GUEST_SESSIONS_KEY, JSON.stringify(cleaned));
    } catch {
      // Bỏ qua nếu trình duyệt chặn localStorage hoặc hết dung lượng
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
  // Trạng thái lượt gọi backend đang chạy (không lưu vào phiên nếu người dùng bấm Tạm dừng)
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
          lastActivityAt: Date.now(),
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
        accessToken: loggedIn ? accessToken : "",
        isGuest: !loggedIn,
        guestConversationSummary: !loggedIn ? activeSession?.conversationSummary || "" : "",
        guestConversationHistory: !loggedIn ? activeSession?.conversationHistory || [] : [],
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

      // Lấy bản phiên mới nhất từ sessionsRef và khớp cả loadingMsgId lẫn msgId (chống lỗi snapshot cũ nuốt mất aiMsg)
      const mergedDocs = [...(latestSession.contextDocs || [])];
      newCiteKeys.forEach((k) => {
        if (!mergedDocs.includes(k)) mergedDocs.push(k);
      });
      const nextMsgs = latestSession.messages.map((m) =>
        m.id === loadingMsgId || m.id === msgId ? aiMsg : m
      );
      const updatedSessionSnapshot = {
        ...latestSession,
        contextDocs: mergedDocs,
        messages: nextMsgs,
        conversationSummary: nextSummary,
        conversationHistory: nextHistory,
        lastActivityAt: Date.now(),
      };
      setSessions((prev) => prev.map((s) => (s.id === sessionId ? updatedSessionSnapshot : s)));

      // Nếu đã đăng nhập Supabase: đồng bộ nguyên phiên chat (chỉ docs của phiên đó) lên Postgres
      if (loggedIn && accessToken) {
        const docsSubset = {};
        (updatedSessionSnapshot.contextDocs || []).forEach((k) => {
          if (updatedAllDocs[k]) docsSubset[k] = updatedAllDocs[k];
        });
        saveCloudSession(accessToken, updatedSessionSnapshot, docsSubset).catch((err) => {
          showToast(`Chưa đồng bộ được Supabase: ${err.message}`);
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
    setRefOpen(false);
    setMobileSideOpen(false);
    inputRef.current?.focus();
    showToast("Đã tạo phiên mới (context sạch hoàn toàn)");
  };

  const handleDeleteSession = async (sessionId) => {
    if (isLoading) handleStopLoading();
    if (loggedIn && accessToken) {
      try {
        const deleted = await deleteCloudSession(accessToken, sessionId);
        if (!deleted) {
          showToast("Không xóa được phiên trên máy chủ (có thể phiên không tồn tại).");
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
        return [blank];
      }
      if (activeSessionId === sessionId) {
        setActiveSessionId(remaining[0].id);
      }
      return remaining;
    });
    showToast("Đã xóa phiên chat");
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

  const handleAuthenticated = async ({ accessToken: token, user: authUser }) => {
    const display = makeUserDisplay(authUser);
    setAccessToken(token);
    setUser(display);
    setLoggedIn(true);
    setLoginOpen(false);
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
        return {
          ...c,
          group: "today",
          date: c.lastActivityAt ? new Date(c.lastActivityAt).toLocaleDateString("vi-VN") : "Đã lưu",
        };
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
    showToast(`Xin chào ${display.name} — đang đồng bộ Supabase`);
  };

  const handleLogout = async () => {
    await authLogout(accessToken);
    window.localStorage.removeItem(AUTH_STORAGE_KEY);
    setAccessToken("");
    setUser(null);
    setLoggedIn(false);
    const saved = loadStoredJson(GUEST_SESSIONS_KEY, null);
    const cleaned = pruneExpiredGuestSessions(saved);
    const nextSessions = cleaned.length > 0 ? cleaned : seedDemoSessions();
    setSessions(nextSessions);
    setActiveSessionId(nextSessions[0].id);
    setRealDocs(loadStoredJson(GUEST_DOCS_KEY, {}));
    showToast("Đã chuyển sang chế độ Khách (lưu trên máy)");
  };

  const storageLabel = loggedIn
    ? `Supabase PostgreSQL · tự xóa sau ${storageInfo.retention_days || 30} ngày`
    : `Lưu trên máy (Khách · tự xóa sau ${storageInfo.retention_days || 30} ngày)`;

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
        storageLabel={storageLabel}
        onSelectSession={handleSelectSession}
        onDeleteSession={handleDeleteSession}
        onNewChat={handleNewChat}
        onOpenCite={handleOpenCite}
        loggedIn={loggedIn}
        user={user || { name: "Khách", email: "Lưu cục bộ trên máy", initials: "KH" }}
        onOpenLogin={() => setLoginOpen(true)}
        onLogout={handleLogout}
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
                <img
                  src="/logos/legal-education-horizontal-brand.svg"
                  alt="Legal Education — Luật Giáo dục Việt Nam"
                  className="welcome-brand-banner"
                />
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
