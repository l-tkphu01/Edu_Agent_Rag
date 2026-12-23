import React, { useCallback, useEffect, useState } from "react";
import {
  addPendingReviewChunk,
  addQdrantChunk,
  adminLogin,
  adminLogout,
  adminMe,
  analyzeDocumentForIngest,
  deleteAdminFeedback,
  deletePendingReviewChunk,
  deleteQdrantChunk,
  fetchAdminChunks,
  fetchAdminFeedback,
  fetchAdminLogs,
  fetchAdminOcrStatus,
  fetchAdminOverview,
  fetchPendingReviewDetail,
  fetchPendingReviews,
  fetchScheduledExpiries,
  rollbackAdminBatch,
  runScheduledExpiries,
  setAdminUnauthorizedHandler,
  submitIngestDecision,
  updateAdminFeedbackReview,
  updatePendingReviewChunk,
  updateQdrantChunk,
  uploadPdfForOcrAndAnalyze,
} from "../services/adminApi";
import { BrandBookIcon, ChevronLeftIcon, ChevronRightIcon, ClockIcon, DocIcon, PlusIcon } from "./Icons";
import { LegalMarkdownView } from "./LegalMarkdownView";
import "../styles/admin.css";

const STATUS_LABEL = {
  active: "Còn hiệu lực",
  amended: "Đã sửa đổi",
  expired: "Hết hiệu lực",
};

const MODE_LABEL = {
  REPLACE_FULL_ARTICLE: "Thay thế cả Điều",
  AMEND_PARTIAL_ATTACH_REF: "Sửa / bổ sung 1 phần",
  INSERT_NEW: "Chỉ thêm mới",
};

const EVENT_LABEL = {
  INITIAL_INGEST: "Nạp kho đầu",
  REVIEW_CREATED: "Chờ duyệt",
  BATCH_APPLIED: "Đã duyệt nạp",
  BATCH_CANCELLED: "Đã hủy lô",
  BATCH_ROLLBACK: "Hoàn tác",
  SCHEDULED_EXPIRY_RUN: "Chạy hẹn giờ",
  CHUNK_ADDED: "Thêm chunk",
  CHUNK_UPDATED: "Sửa chunk",
  CHUNK_DELETED: "Xóa chunk",
};

const FEEDBACK_STATUS_LABEL = {
  pending: "Chờ rà soát",
  reviewed: "Đã rà soát",
  resolved: "Đã xử lý",
};

const OCR_ENGINE_LABEL = {
  auto: "Tự động (VietOCR)",
  vietocr: "VietOCR",
  tesseract: "Tesseract",
};

const OCR_MODE_LABEL = {
  balanced: "Cân bằng",
  high: "Chính xác cao",
  fast: "Nhanh",
};

function formatElapsedMMSS(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const mm = String(Math.floor(s / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

function todayIsoVN() {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function AdminApp({ onOpenChat }) {
  // Cổng xác thực Admin riêng biệt (chỉ lưu token trong sessionStorage — đóng tab tự đăng xuất)
  const [authChecking, setAuthChecking] = useState(true);
  const [adminUser, setAdminUser] = useState(null);
  const [loginUser, setLoginUser] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginSecret, setLoginSecret] = useState("");
  const [loginError, setLoginError] = useState("");
  const [loggingIn, setLoggingIn] = useState(false);

  const [tab, setTab] = useState("ingest");
  const [overview, setOverview] = useState(null);
  const [pendingList, setPendingList] = useState([]);
  const [selectedSessionId, setSelectedSessionId] = useState("");
  const [reviewDetail, setReviewDetail] = useState(null);

  // Form nạp văn bản mới (hỗ trợ cả PDF gốc qua OCR DocExtract lẫn Markdown .md)
  const [ingestMode, setIngestMode] = useState("pdf");
  const [ocrStatus, setOcrStatus] = useState(null);
  const [pdfFile, setPdfFile] = useState(null);
  const [ocrEngine, setOcrEngine] = useState("auto");
  const [ocrMode, setOcrMode] = useState("balanced");
  const [ocrAutoAnalyze, setOcrAutoAnalyze] = useState(true);
  const [ocrRunning, setOcrRunning] = useState(false);
  const [ocrElapsedSec, setOcrElapsedSec] = useState(0);
  const [ocrSummary, setOcrSummary] = useState(null);

  const [filename, setFilename] = useState("");
  const [soHieu, setSoHieu] = useState("");
  const [lawName, setLawName] = useState("");
  const [effectiveDate, setEffectiveDate] = useState("");
  const [markdownText, setMarkdownText] = useState("");
  const [analyzing, setAnalyzing] = useState(false);

  // Chỉnh sửa / thêm / xóa chunk trong Hàng chờ duyệt
  const [pendingEditId, setPendingEditId] = useState("");
  const [pendingEditTitle, setPendingEditTitle] = useState("");
  const [pendingEditText, setPendingEditText] = useState("");
  const [pendingSaving, setPendingSaving] = useState(false);
  const [pendingAddOpen, setPendingAddOpen] = useState(false);
  const [pendingAddTitle, setPendingAddTitle] = useState("");
  const [pendingAddText, setPendingAddText] = useState("");

  // Chỉnh sửa / thêm / xóa chunk trực tiếp trong Kho Qdrant
  const [qEditOpen, setQEditOpen] = useState(false);
  const [qEditTitle, setQEditTitle] = useState("");
  const [qEditStatus, setQEditStatus] = useState("active");
  const [qEditText, setQEditText] = useState("");
  const [qSaving, setQSaving] = useState(false);
  const [qAddOpen, setQAddOpen] = useState(false);
  const [qAddLawName, setQAddLawName] = useState("");
  const [qAddSoHieu, setQAddSoHieu] = useState("");
  const [qAddTitle, setQAddTitle] = useState("");
  const [qAddStatus, setQAddStatus] = useState("active");
  const [qAddIssueDate, setQAddIssueDate] = useState("");
  const [qAddText, setQAddText] = useState("");

  // Trạng thái quyết định trong màn hình duyệt
  const [newSelectedIds, setNewSelectedIds] = useState([]);
  const [ocrApprovedIds, setOcrApprovedIds] = useState([]);
  const [showAutoPass, setShowAutoPass] = useState(false);
  const [ocrFilter, setOcrFilter] = useState("");
  const [updChoices, setUpdChoices] = useState({});
  const [expChoices, setExpChoices] = useState({});
  const [adminNote, setAdminNote] = useState("");
  const [deciding, setDeciding] = useState(false);

  // Trạng thái duyệt kho Qdrant
  const [chunkType, setChunkType] = useState("parent");
  const [chunkStatus, setChunkStatus] = useState("");
  const [chunkLaw, setChunkLaw] = useState("");
  const [chunkQuery, setChunkQuery] = useState("");
  const [chunkOffset, setChunkOffset] = useState(0);
  const [chunksData, setChunksData] = useState({ items: [], total: 0, law_names: [] });
  const [activeChunk, setActiveChunk] = useState(null);
  const [loadingChunks, setLoadingChunks] = useState(false);

  // Log & Hẹn giờ
  const [logsData, setLogsData] = useState({ events: [] });
  const [scheduledItems, setScheduledItems] = useState([]);

  // Đánh giá Hữu ích & Góp ý rà soát
  const [fbType, setFbType] = useState("");
  const [fbSource, setFbSource] = useState("");
  const [fbStatus, setFbStatus] = useState("");
  const [fbQuery, setFbQuery] = useState("");
  const [fbData, setFbData] = useState({
    items: [],
    total: 0,
    stats: {
      total: 0,
      helpful_count: 0,
      report_count: 0,
      pending_reports_count: 0,
      local_count: 0,
      web_count: 0,
    },
  });
  const [loadingFb, setLoadingFb] = useState(false);
  const [activeFb, setActiveFb] = useState(null);
  const [fbEditStatus, setFbEditStatus] = useState("reviewed");
  const [fbEditNote, setFbEditNote] = useState("");
  const [savingFb, setSavingFb] = useState(false);

  const [errorMsg, setErrorMsg] = useState("");
  const [toast, setToast] = useState("");

  const showToast = useCallback((msg) => {
    setToast(msg);
    setTimeout(() => setToast(""), 2800);
  }, []);

  const refreshOverview = useCallback(async () => {
    try {
      const [ov, pr, ocr] = await Promise.all([
        fetchAdminOverview(),
        fetchPendingReviews(),
        fetchAdminOcrStatus().catch(() => null),
      ]);
      setOverview(ov);
      setPendingList(pr.items || []);
      if (ocr) setOcrStatus(ocr);
    } catch (err) {
      setErrorMsg(err.message);
    }
  }, []);

  const loadReviewDetail = useCallback(async (sessionId) => {
    if (!sessionId) {
      setReviewDetail(null);
      return;
    }
    try {
      const detail = await fetchPendingReviewDetail(sessionId);
      setReviewDetail(detail);
      setSelectedSessionId(sessionId);

      // Tự động đánh dấu cho qua toàn bộ chunk NEW đạt chuẩn; mặc định CHẶN toàn bộ OCR_REVIEW
      setNewSelectedIds((detail.auto_pass || []).map((it) => it.review_id));
      setOcrApprovedIds([]);
      setOcrFilter("");

      const updMap = {};
      (detail.attention_required?.UPDATE_REPLACE || []).forEach((it) => {
        updMap[it.review_id] = { selected: true, chosen_mode: it.recommended_mode };
      });
      setUpdChoices(updMap);

      const expMap = {};
      (detail.attention_required?.EXPIRE || []).forEach((it) => {
        expMap[it.review_id] = { selected: true, expiry_settings: { ...(it.expiry_settings || {}) } };
      });
      setExpChoices(expMap);
      setShowAutoPass(false);
      setAdminNote("");
    } catch (err) {
      setErrorMsg(err.message);
    }
  }, []);

  const loadChunks = useCallback(
    async (opts = {}) => {
      setLoadingChunks(true);
      try {
        const res = await fetchAdminChunks({
          lawName: opts.lawName ?? chunkLaw,
          status: opts.status ?? chunkStatus,
          type: opts.type ?? chunkType,
          q: opts.q ?? chunkQuery,
          limit: 25,
          offset: opts.offset ?? chunkOffset,
          refresh: Boolean(opts.refresh),
        });
        setChunksData(res);
      } catch (err) {
        setErrorMsg(err.message);
      } finally {
        setLoadingChunks(false);
      }
    },
    [chunkLaw, chunkStatus, chunkType, chunkQuery, chunkOffset]
  );

  const loadLogs = useCallback(async () => {
    try {
      const [lg, sch] = await Promise.all([fetchAdminLogs(120), fetchScheduledExpiries()]);
      setLogsData(lg);
      setScheduledItems(sch.items || []);
    } catch (err) {
      setErrorMsg(err.message);
    }
  }, []);

  const loadFeedback = useCallback(
    async (opts = {}) => {
      setLoadingFb(true);
      try {
        const res = await fetchAdminFeedback({
          type: opts.type ?? fbType,
          sourceMode: opts.sourceMode ?? fbSource,
          reviewStatus: opts.reviewStatus ?? fbStatus,
          q: opts.q ?? fbQuery,
          limit: 50,
          offset: 0,
        });
        setFbData(res);
      } catch (err) {
        setErrorMsg(err.message);
      } finally {
        setLoadingFb(false);
      }
    },
    [fbType, fbSource, fbStatus, fbQuery]
  );

  useEffect(() => {
    setAdminUnauthorizedHandler(() => {
      setAdminUser(null);
      setLoginError("Phiên Admin đã hết hạn hoặc không hợp lệ. Vui lòng đăng nhập lại.");
    });
    adminMe().then((info) => {
      setAdminUser(info);
      setAuthChecking(false);
    });
    return () => setAdminUnauthorizedHandler(null);
  }, []);

  useEffect(() => {
    if (!adminUser) return;
    refreshOverview();
  }, [adminUser, refreshOverview]);

  useEffect(() => {
    if (!adminUser) return;
    if (tab === "chunks") loadChunks();
    if (tab === "logs") loadLogs();
    if (tab === "feedback") loadFeedback();
    if (tab === "review" && !reviewDetail && pendingList.length > 0) {
      loadReviewDetail(pendingList[0].session_id);
    }
  }, [adminUser, tab, loadChunks, loadLogs, loadFeedback, reviewDetail, pendingList, loadReviewDetail]);

  useEffect(() => {
    if (!ocrRunning) {
      setOcrElapsedSec(0);
      return;
    }
    setOcrElapsedSec(0);
    const tid = setInterval(() => {
      setOcrElapsedSec((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(tid);
  }, [ocrRunning]);

  const handleAdminLoginSubmit = async (e) => {
    e.preventDefault();
    setLoginError("");
    setLoggingIn(true);
    try {
      const res = await adminLogin({
        username: loginUser.trim(),
        password: loginPassword,
        secretKey: loginSecret.trim(),
      });
      setAdminUser(res.admin);
      setLoginPassword("");
      setLoginSecret("");
      setErrorMsg("");
    } catch (err) {
      setLoginError(err.message || "Đăng nhập Admin thất bại.");
    } finally {
      setLoggingIn(false);
    }
  };

  const handleAdminLogout = async () => {
    await adminLogout();
    setAdminUser(null);
    setOverview(null);
    setPendingList([]);
    setReviewDetail(null);
    setChunksData({ items: [], total: 0, law_names: [] });
    setLogsData({ events: [] });
    setLoginError("");
  };

  const handleUploadFile = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setFilename(file.name);
    const reader = new FileReader();
    reader.onload = () => {
      setMarkdownText(String(reader.result || ""));
    };
    reader.readAsText(file, "utf-8");
  };

  const handleSelectPdf = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setPdfFile(file);
    setOcrSummary(null);
    setErrorMsg("");
  };

  const readFileAsBase64 = (file) =>
    new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || "");
        const idx = res.indexOf(",");
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => reject(new Error("Không đọc được tệp PDF."));
      reader.readAsDataURL(file);
    });

  const handleRunPdfOcr = async (e) => {
    e.preventDefault();
    setErrorMsg("");
    if (!pdfFile) {
      setErrorMsg("Vui lòng chọn tệp PDF gốc để chạy OCR.");
      return;
    }
    if (pdfFile.size > 40 * 1024 * 1024) {
      setErrorMsg("Tệp PDF vượt quá 40 MB.");
      return;
    }
    setOcrRunning(true);
    setOcrSummary(null);
    try {
      const pdfBase64 = await readFileAsBase64(pdfFile);
      const data = await uploadPdfForOcrAndAnalyze({
        filename: pdfFile.name,
        pdf_base64: pdfBase64,
        engine: ocrEngine,
        mode: ocrMode,
        lang: "vie+eng",
        auto_analyze: ocrAutoAnalyze,
        acknowledge_signature: true,
        so_hieu: soHieu.trim(),
        original_law_name: lawName.trim(),
        effective_date: effectiveDate.trim(),
        today_iso: todayIsoVN(),
      });

      if (data.status === "OCR_DONE") {
        setMarkdownText(data.ocr?.markdown_text || "");
        setFilename(data.filename || `${pdfFile.name.replace(/\.pdf$/i, "")}.md`);
        setOcrSummary({
          pageCount: data.ocr?.page_count || 0,
          warnings: data.ocr?.warnings || [],
          elapsedMs: data.ocr?.elapsed_ms || 0,
        });
        setIngestMode("md");
        showToast(`Đã trích xuất Markdown (${data.ocr?.page_count || 0} trang)`);
      } else {
        await refreshOverview();
        await loadReviewDetail(data.session_id);
        setTab("review");
        setPdfFile(null);
        showToast("Đã chạy OCR, tách Markdown và phân tích bằng Agentic DeepSeek");
      }
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setOcrRunning(false);
    }
  };

  const applyPendingReviewUpdate = (updatedDetail) => {
    setReviewDetail(updatedDetail);
    setNewSelectedIds((updatedDetail.auto_pass || []).map((it) => it.review_id));
  };

  const openPendingChunkEditor = (chunkId, title, fullText) => {
    setPendingEditId(chunkId);
    setPendingEditTitle(title || "");
    setPendingEditText(fullText || "");
  };

  const handleSavePendingChunk = async () => {
    if (!reviewDetail || !pendingEditId) return;
    setPendingSaving(true);
    setErrorMsg("");
    try {
      const res = await updatePendingReviewChunk({
        session_id: reviewDetail.session_id,
        chunk_id: pendingEditId,
        law_clause_title: pendingEditTitle.trim(),
        text: pendingEditText,
        mark_ocr_fixed: true,
      });
      applyPendingReviewUpdate(res.review);
      setPendingEditId("");
      showToast(`Đã lưu sửa chunk ${pendingEditId}`);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setPendingSaving(false);
    }
  };

  const handleAddPendingChunk = async () => {
    if (!reviewDetail) return;
    if (!pendingAddText.trim()) {
      setErrorMsg("Vui lòng nhập nội dung chunk mới.");
      return;
    }
    setPendingSaving(true);
    setErrorMsg("");
    try {
      const res = await addPendingReviewChunk({
        session_id: reviewDetail.session_id,
        law_clause_title: pendingAddTitle.trim() || "Điều bổ sung thủ công",
        text: pendingAddText,
      });
      applyPendingReviewUpdate(res.review);
      setPendingAddOpen(false);
      setPendingAddTitle("");
      setPendingAddText("");
      showToast(`Đã thêm chunk ${res.added?.new_chunk_id || ""}`);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setPendingSaving(false);
    }
  };

  const handleDeletePendingChunk = async (chunkId) => {
    if (!reviewDetail || !window.confirm(`Xóa chunk '${chunkId}' khỏi lô chờ duyệt?`)) return;
    setErrorMsg("");
    try {
      const res = await deletePendingReviewChunk({
        session_id: reviewDetail.session_id,
        chunk_id: chunkId,
      });
      applyPendingReviewUpdate(res.review);
      if (pendingEditId === chunkId) setPendingEditId("");
      showToast(`Đã xóa chunk ${chunkId}`);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const openQdrantChunkEditor = (chunk) => {
    setQEditOpen(true);
    setQEditTitle(chunk.law_clause_title || "");
    setQEditStatus(chunk.status || "active");
    setQEditText(chunk.text || "");
  };

  const handleSaveQdrantChunk = async () => {
    if (!activeChunk) return;
    setQSaving(true);
    setErrorMsg("");
    try {
      const isSem = Boolean(activeChunk.parent_chunk_id);
      const res = await updateQdrantChunk({
        chunk_id: activeChunk.chunk_id,
        is_semantic: isSem,
        law_clause_title: isSem ? undefined : qEditTitle.trim(),
        status: qEditStatus,
        text: qEditText,
      });
      setActiveChunk({ ...activeChunk, ...res.chunk });
      setQEditOpen(false);
      await loadChunks({ refresh: true });
      await refreshOverview();
      showToast(res.re_embedded ? "Đã sửa & nhúng lại vector trên Qdrant" : "Đã cập nhật metadata chunk");
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setQSaving(false);
    }
  };

  const handleAddQdrantChunk = async () => {
    if (!qAddText.trim()) {
      setErrorMsg("Vui lòng nhập nội dung chunk mới.");
      return;
    }
    setQSaving(true);
    setErrorMsg("");
    try {
      const res = await addQdrantChunk({
        original_law_name: qAddLawName.trim(),
        so_hieu: qAddSoHieu.trim(),
        law_clause_title: qAddTitle.trim() || "Điều bổ sung thủ công",
        status: qAddStatus,
        issue_date: qAddIssueDate.trim(),
        text: qAddText,
      });
      setQAddOpen(false);
      setQAddLawName("");
      setQAddSoHieu("");
      setQAddTitle("");
      setQAddText("");
      await loadChunks({ refresh: true });
      await refreshOverview();
      showToast(`Đã thêm chunk ${res.chunk?.chunk_id || ""} vào Qdrant`);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setQSaving(false);
    }
  };

  const handleDeleteQdrantChunk = async (chunk) => {
    if (!chunk) return;
    const isSem = Boolean(chunk.parent_chunk_id);
    const msg = isSem
      ? `Xóa Semantic chunk '${chunk.chunk_id}' khỏi Qdrant?`
      : `Xóa Parent chunk '${chunk.chunk_id}' và toàn bộ Semantic con khỏi Qdrant?`;
    if (!window.confirm(msg)) return;
    setErrorMsg("");
    try {
      const res = await deleteQdrantChunk({
        chunk_id: chunk.chunk_id,
        is_semantic: isSem,
        delete_children: true,
      });
      setActiveChunk(null);
      setQEditOpen(false);
      await loadChunks({ refresh: true });
      await refreshOverview();
      showToast(`Đã xóa ${res.deleted_count} điểm khỏi Qdrant`);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleAnalyze = async (e) => {
    e.preventDefault();
    setErrorMsg("");
    if (!markdownText.trim()) {
      setErrorMsg("Vui lòng chọn tệp .md hoặc dán nội dung văn bản luật.");
      return;
    }
    setAnalyzing(true);
    try {
      const data = await analyzeDocumentForIngest({
        filename,
        so_hieu: soHieu.trim(),
        original_law_name: lawName.trim(),
        effective_date: effectiveDate.trim(),
        today_iso: todayIsoVN(),
        markdown_text: markdownText,
      });
      await refreshOverview();
      await loadReviewDetail(data.session_id);
      setTab("review");
      showToast("Đã phân tích xong — vui lòng duyệt trước khi nạp");
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setAnalyzing(false);
    }
  };

  const handleDecision = async (decisionType) => {
    if (!reviewDetail) return;
    setErrorMsg("");
    setDeciding(true);
    try {
      const approvedUpdates = (reviewDetail.attention_required?.UPDATE_REPLACE || []).map((it) => {
        const ch = updChoices[it.review_id] || { selected: true, chosen_mode: it.recommended_mode };
        return {
          review_id: it.review_id,
          selected: ch.selected,
          chosen_mode: ch.chosen_mode,
        };
      });

      const approvedExpiries = (reviewDetail.attention_required?.EXPIRE || []).map((it) => {
        const ch = expChoices[it.review_id] || { selected: true, expiry_settings: it.expiry_settings };
        return {
          review_id: it.review_id,
          selected: ch.selected,
          expiry_settings: ch.expiry_settings,
        };
      });

      const res = await submitIngestDecision({
        session_id: reviewDetail.session_id,
        decision: decisionType,
        approved_new_ids: decisionType === "apply_batch" ? newSelectedIds : [],
        approved_ocr_ids: decisionType === "apply_batch" ? ocrApprovedIds : [],
        approved_updates: approvedUpdates,
        approved_expiries: approvedExpiries,
        admin_note: adminNote.trim(),
      });

      setReviewDetail(null);
      setSelectedSessionId("");
      await refreshOverview();
      await loadLogs();
      showToast(
        decisionType === "apply_batch"
          ? `Đã nạp ${res.applied_summary.inserted_parents} Parent, cập nhật ${res.applied_summary.replaced_full_articles + res.applied_summary.partial_attached_refs} mục`
          : "Đã hủy lô nạp (không thay đổi Qdrant)"
      );
      setTab("logs");
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setDeciding(false);
    }
  };

  const handleRollback = async (batchId) => {
    if (!window.confirm(`Hoàn tác toàn bộ thay đổi của lô ${batchId}?`)) return;
    setErrorMsg("");
    try {
      await rollbackAdminBatch(batchId, "Hoàn tác từ giao diện Admin");
      await refreshOverview();
      await loadLogs();
      showToast(`Đã hoàn tác lô ${batchId}`);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleRunScheduled = async () => {
    setErrorMsg("");
    try {
      const res = await runScheduledExpiries(todayIsoVN());
      await refreshOverview();
      await loadLogs();
      showToast(`Đã kích hoạt ${res.result.activated_items} mục hết hiệu lực đến hạn`);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleOpenFeedback = (item) => {
    setActiveFb(item);
    setFbEditStatus(item.review_status || "reviewed");
    setFbEditNote(item.admin_note || "");
  };

  const handleSaveFeedbackReview = async () => {
    if (!activeFb) return;
    setSavingFb(true);
    setErrorMsg("");
    try {
      const res = await updateAdminFeedbackReview({
        feedbackId: activeFb.feedback_id,
        reviewStatus: fbEditStatus,
        adminNote: fbEditNote.trim(),
      });
      setActiveFb((prev) => (prev ? { ...prev, ...res.item } : null));
      await loadFeedback();
      await refreshOverview();
      showToast("Đã cập nhật trạng thái rà soát");
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setSavingFb(false);
    }
  };

  const handleDeleteFeedback = async (feedbackId) => {
    if (!window.confirm("Xóa mục đánh giá / góp ý này?")) return;
    setErrorMsg("");
    try {
      await deleteAdminFeedback(feedbackId);
      if (activeFb?.feedback_id === feedbackId) setActiveFb(null);
      await loadFeedback();
      await refreshOverview();
      showToast("Đã xóa mục góp ý");
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const toggleNewId = (revId) => {
    setNewSelectedIds((prev) =>
      prev.includes(revId) ? prev.filter((id) => id !== revId) : [...prev, revId]
    );
  };

  const toggleOcrId = (revId) => {
    setOcrApprovedIds((prev) =>
      prev.includes(revId) ? prev.filter((id) => id !== revId) : [...prev, revId]
    );
  };

  const attn = reviewDetail?.attention_required || {
    OCR_REVIEW: [],
    UPDATE_REPLACE: [],
    EXPIRE: [],
    SKIPPED: [],
    validation_errors: [],
    total_attention: 0,
  };
  const ocrListAll = attn.OCR_REVIEW || [];
  const ocrFiltered = ocrFilter.trim()
    ? ocrListAll.filter((it) => {
        const q = ocrFilter.trim().toLowerCase();
        return (
          String(it.new_chunk_id || "").toLowerCase().includes(q) ||
          String(it.original_law_name || "").toLowerCase().includes(q) ||
          String(it.reason || "").toLowerCase().includes(q) ||
          (it.snippets || []).join(" ").toLowerCase().includes(q)
        );
      })
    : ocrListAll;
  const autoPassItems = reviewDetail?.auto_pass || [];
  const selectedNewCount = autoPassItems.filter((it) => newSelectedIds.includes(it.review_id)).length;
  const selectedOcrCount = ocrListAll.filter((it) => ocrApprovedIds.includes(it.review_id)).length;
  const selectedUpdateCount = (attn.UPDATE_REPLACE || []).filter((it) =>
    updChoices[it.review_id] ? updChoices[it.review_id].selected : true
  ).length;
  const selectedExpiryCount = (attn.EXPIRE || []).filter((it) =>
    expChoices[it.review_id] ? expChoices[it.review_id].selected : true
  ).length;
  const totalSelectedApplyCount =
    selectedNewCount + selectedOcrCount + selectedUpdateCount + selectedExpiryCount;

  const tabTitles = {
    ingest: "Nạp văn bản luật mới",
    review: "Hàng chờ duyệt chunking",
    chunks: "Kho chunk Qdrant",
    feedback: "Đánh giá & Góp ý người dùng",
    logs: "Nhật ký Admin",
  };

  if (authChecking) {
    return (
      <div className="admin-login-page">
        <div className="admin-checking-text">Đang kiểm tra phiên quản trị…</div>
      </div>
    );
  }

  if (!adminUser) {
    return (
      <div className="admin-login-page">
        <form onSubmit={handleAdminLoginSubmit} className="admin-login-card">
          <div className="admin-login-brand">
            <img
              src="/logos/legal-education-round-home.svg"
              alt="Logo Legal Education"
              className="brand-logo-round"
            />
            <div>
              <h3 className="admin-login-title">Cổng Quản Trị Hệ Thống</h3>
              <div className="admin-login-sub">
                Quản lý nạp, kiểm tra OCR và duyệt văn bản luật Legal Education
              </div>
            </div>
          </div>

          <label className="field">
            Tài khoản Admin
            <input
              type="text"
              autoComplete="username"
              value={loginUser}
              placeholder="Nhập tên tài khoản quản trị"
              onChange={(e) => setLoginUser(e.target.value)}
              required
            />
          </label>
          <label className="field">
            Mật khẩu Admin
            <input
              type="password"
              autoComplete="current-password"
              value={loginPassword}
              placeholder="Nhập mật khẩu quản trị"
              onChange={(e) => setLoginPassword(e.target.value)}
              required
            />
          </label>
          <label className="field">
            Khóa bí mật (Secret Key)
            <input
              type="password"
              autoComplete="off"
              value={loginSecret}
              placeholder="Nhập Admin Secret Key"
              onChange={(e) => setLoginSecret(e.target.value)}
              required
            />
          </label>

          {loginError && <div className="admin-error">{loginError}</div>}

          <div className="admin-login-actions">
            <button type="button" className="btn-sm" onClick={onOpenChat}>
              Về trang tra cứu
            </button>
            <button type="submit" className="btn-sm ok" disabled={loggingIn}>
              {loggingIn ? "Đang xác thực…" : "Đăng nhập Admin"}
            </button>
          </div>
        </form>
      </div>
    );
  }

  return (
    <div className="admin-shell">
      <aside className="sidebar" aria-label="Điều hướng quản trị chunking">
        <div className="brand-header">
          <div className="brand">
            <img
              src="/logos/legal-education-round-home.svg"
              alt="Logo Legal Education"
              className="brand-logo-round"
            />
            <span className="brand-text">
              <span className="brand-name">Legal Education</span>
              <span className="brand-sub">Quản trị kho luật</span>
            </span>
          </div>
        </div>

        <nav className="admin-nav">
          <button
            type="button"
            className={`admin-nav-btn ${tab === "ingest" ? "active" : ""}`}
            onClick={() => setTab("ingest")}
          >
            <span className="admin-nav-left">
              <PlusIcon size={15} />
              <span>Nạp văn bản</span>
            </span>
          </button>

          <button
            type="button"
            className={`admin-nav-btn ${tab === "review" ? "active" : ""}`}
            onClick={() => setTab("review")}
          >
            <span className="admin-nav-left">
              <DocIcon size={15} />
              <span>Hàng chờ duyệt</span>
            </span>
            {pendingList.length > 0 && (
              <span className="admin-nav-count">{pendingList.length}</span>
            )}
          </button>

          <button
            type="button"
            className={`admin-nav-btn ${tab === "chunks" ? "active" : ""}`}
            onClick={() => setTab("chunks")}
          >
            <span className="admin-nav-left">
              <BrandBookIcon size={15} />
              <span>Kho Chunk</span>
            </span>
          </button>

          <button
            type="button"
            className={`admin-nav-btn ${tab === "feedback" ? "active" : ""}`}
            onClick={() => setTab("feedback")}
          >
            <span className="admin-nav-left">
              <DocIcon size={15} />
              <span>Đánh giá & Góp ý</span>
            </span>
            {(overview?.pending_feedback_count || 0) > 0 && (
              <span className="admin-nav-count">{overview.pending_feedback_count}</span>
            )}
          </button>

          <button
            type="button"
            className={`admin-nav-btn ${tab === "logs" ? "active" : ""}`}
            onClick={() => setTab("logs")}
          >
            <span className="admin-nav-left">
              <ClockIcon size={15} />
              <span>Nhật ký Admin</span>
            </span>
          </button>
        </nav>

        <div className="side-footer">
          <div
            style={{
              fontSize: 11.5,
              color: "var(--ink-muted)",
              padding: "6px 8px",
              marginBottom: 8,
              borderRadius: 8,
              background: "var(--bg-app)",
              border: "1px solid var(--line)",
            }}
          >
            Admin: <strong style={{ color: "var(--ink)" }}>{adminUser.username}</strong>
          </div>
          <button
            type="button"
            className="admin-switch-btn"
            style={{ marginBottom: 6, color: "#b91c1c" }}
            onClick={handleAdminLogout}
          >
            <span>Đăng xuất Admin</span>
          </button>
          <button type="button" className="admin-switch-btn" onClick={onOpenChat}>
            <ChevronLeftIcon size={14} />
            <span>Về giao diện hỏi đáp</span>
          </button>
        </div>
      </aside>

      <main className="admin-stage">
        <header className="chat-topbar">
          <div className="chat-title">{tabTitles[tab]}</div>
          {overview && (
            <span className={`status-pill ${overview.qdrant_ok ? "ok" : "danger"}`}>
              {overview.qdrant_ok ? `Qdrant: ${overview.collection_name}` : "Qdrant chưa kết nối"}
            </span>
          )}
        </header>

        <div className="admin-scroll">
          <div className="admin-content">
            {errorMsg && <div className="admin-error">{errorMsg}</div>}

            {/* ============== TAB 1: TỔNG QUAN & NẠP MỚI ============== */}
            {tab === "ingest" && (
              <>
                <div className="admin-stats">
                  <div className="admin-stat">
                    <div className="admin-stat-label">Tổng điểm Qdrant</div>
                    <div className="admin-stat-value">
                      {overview ? overview.total_points.toLocaleString("vi-VN") : "—"}
                    </div>
                    <div className="admin-stat-sub">
                      {overview ? `${overview.distinct_laws_count} văn bản luật` : ""}
                    </div>
                  </div>
                  <div className="admin-stat">
                    <div className="admin-stat-label">Parent / Semantic</div>
                    <div className="admin-stat-value">
                      {overview ? overview.parent_count.toLocaleString("vi-VN") : "—"}
                    </div>
                    <div className="admin-stat-sub">
                      {overview ? `${overview.semantic_count.toLocaleString("vi-VN")} semantic con` : ""}
                    </div>
                  </div>
                  <div className="admin-stat">
                    <div className="admin-stat-label">Hiệu lực</div>
                    <div className="admin-stat-value">
                      {overview ? overview.status_counts.active.toLocaleString("vi-VN") : "—"}
                    </div>
                    <div className="admin-stat-sub">
                      {overview
                        ? `${overview.status_counts.amended} sửa đổi · ${overview.status_counts.expired} hết hạn`
                        : ""}
                    </div>
                  </div>
                  <div className="admin-stat">
                    <div className="admin-stat-label">Chờ duyệt</div>
                    <div className="admin-stat-value">{overview ? overview.pending_review_count : "—"}</div>
                    <div className="admin-stat-sub">
                      {overview ? `${overview.pending_expiry_count} hẹn ngày hết hạn` : ""}
                    </div>
                  </div>
                </div>

                <div className="admin-card">
                  <div className="admin-card-head">
                    <div>
                      <h2 className="admin-card-title">Đưa văn bản luật mới vào hàng chờ duyệt</h2>
                      <div className="admin-stat-sub" style={{ marginTop: 4 }}>
                        OCR DocExtract:{" "}
                        <span className={`status-pill ${ocrStatus?.available ? "ok" : "warn"}`}>
                          {ocrStatus?.available ? "Sẵn sàng (VietOCR + Tesseract)" : "Chưa kết nối cổng 8000"}
                        </span>
                      </div>
                    </div>
                    <div className="ingest-mode-tabs">
                      <button
                        type="button"
                        className={`ingest-mode-btn ${ingestMode === "pdf" ? "active" : ""}`}
                        onClick={() => setIngestMode("pdf")}
                      >
                        Từ PDF gốc (OCR tự động)
                      </button>
                      <button
                        type="button"
                        className={`ingest-mode-btn ${ingestMode === "md" ? "active" : ""}`}
                        onClick={() => setIngestMode("md")}
                      >
                        Từ file Markdown (.md)
                      </button>
                    </div>
                  </div>

                  <div className="admin-form-grid">
                    <div className="admin-field">
                      <label htmlFor="admSoHieu">Số hiệu văn bản</label>
                      <input
                        id="admSoHieu"
                        className="admin-input"
                        placeholder="VD: 99/2026/TT-BGDĐT"
                        value={soHieu}
                        onChange={(e) => setSoHieu(e.target.value)}
                      />
                    </div>
                    <div className="admin-field">
                      <label htmlFor="admLawName">Tên văn bản</label>
                      <input
                        id="admLawName"
                        className="admin-input"
                        placeholder="Tên đầy đủ (tùy chọn nếu có trong nội dung)"
                        value={lawName}
                        onChange={(e) => setLawName(e.target.value)}
                      />
                    </div>
                    <div className="admin-field">
                      <label htmlFor="admEffDate">Ngày hiệu lực</label>
                      <input
                        id="admEffDate"
                        type="date"
                        className="admin-input"
                        value={effectiveDate}
                        onChange={(e) => setEffectiveDate(e.target.value)}
                      />
                    </div>
                  </div>

                  {ingestMode === "pdf" ? (
                    <form onSubmit={handleRunPdfOcr} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                      <div className="pdf-drop-box">
                        <div className="pdf-drop-meta">
                          <span className="pdf-drop-name">
                            {pdfFile ? pdfFile.name : "Chưa chọn tệp PDF gốc"}
                          </span>
                          {pdfFile && (
                            <span className="admin-stat-sub">
                              Dung lượng: {(pdfFile.size / (1024 * 1024)).toFixed(2)} MB
                            </span>
                          )}
                        </div>
                        <label className="admin-btn">
                          Chọn tệp .pdf
                          <input type="file" accept=".pdf,application/pdf" hidden onChange={handleSelectPdf} />
                        </label>
                      </div>

                      <div className="admin-form-grid" style={{ gridTemplateColumns: "1fr 1fr 1.4fr" }}>
                        <div className="admin-field">
                          <label>Công cụ OCR</label>
                          <select
                            className="admin-select"
                            value={ocrEngine}
                            onChange={(e) => setOcrEngine(e.target.value)}
                          >
                            <option value="auto">Tự động (ưu tiên VietOCR)</option>
                            <option value="vietocr">VietOCR (chuẩn dấu tiếng Việt)</option>
                            <option value="tesseract">Tesseract (nhanh)</option>
                          </select>
                        </div>
                        <div className="admin-field">
                          <label>Chế độ OCR</label>
                          <select
                            className="admin-select"
                            value={ocrMode}
                            onChange={(e) => setOcrMode(e.target.value)}
                          >
                            <option value="balanced">Cân bằng</option>
                            <option value="high">Chính xác cao</option>
                            <option value="fast">Nhanh</option>
                          </select>
                        </div>
                        <div className="admin-field" style={{ justifyContent: "flex-end" }}>
                          <label className="admin-check-row" style={{ paddingBottom: 8 }}>
                            <input
                              type="checkbox"
                              checked={ocrAutoAnalyze}
                              onChange={(e) => setOcrAutoAnalyze(e.target.checked)}
                            />
                            <span>Tự động phân tích & tạo lô duyệt bằng Agentic DeepSeek</span>
                          </label>
                        </div>
                      </div>

                      {ocrRunning && (
                        <div className="ocr-progress-card" role="status" aria-live="polite">
                          <div className="ocr-progress-head">
                            <div className="ocr-progress-title-wrap">
                              <span className="gpt-dots" aria-hidden="true">
                                <span />
                                <span />
                                <span />
                              </span>
                              <div>
                                <div className="ocr-progress-title">Đang xử lý văn bản PDF</div>
                                {pdfFile && (
                                  <div className="ocr-progress-file">{pdfFile.name}</div>
                                )}
                              </div>
                            </div>
                            <span className="ocr-progress-timer">
                              {formatElapsedMMSS(ocrElapsedSec)}
                            </span>
                          </div>

                          <div className="ocr-bar-track" aria-hidden="true">
                            <div className="ocr-bar-fill" />
                          </div>

                          <ol className="ocr-step-list">
                            <li className="ocr-step-item is-active">
                              <span className="ocr-step-dot" aria-hidden="true" />
                              <span>
                                <strong>Nhận diện chữ từ PDF (OCR)</strong> —{" "}
                                {OCR_ENGINE_LABEL[ocrEngine] || ocrEngine} ·{" "}
                                {OCR_MODE_LABEL[ocrMode] || ocrMode}
                              </span>
                            </li>
                            <li className="ocr-step-item">
                              <span className="ocr-step-dot" aria-hidden="true" />
                              <span>Trích xuất nội dung văn bản sang định dạng chuẩn</span>
                            </li>
                            {ocrAutoAnalyze && (
                              <li className="ocr-step-item">
                                <span className="ocr-step-dot" aria-hidden="true" />
                                <span>Phân tích điều luật & tạo hàng chờ duyệt tự động</span>
                              </li>
                            )}
                          </ol>

                          <div className="ocr-progress-note">
                            {ocrEngine === "tesseract" || ocrMode === "fast"
                              ? "Chế độ xử lý nhanh thường hoàn tất trong khoảng 30–90 giây tùy số trang. Vui lòng không đóng trang này."
                              : "Tài liệu scan nhiều trang (từ 30 trang) có thể mất khoảng 5–8 phút để nhận diện chuẩn dấu tiếng Việt. Nếu cần nhanh hơn, hãy chọn Tesseract và chế độ Nhanh."}
                          </div>
                        </div>
                      )}

                      <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                        <button
                          type="button"
                          className="admin-btn"
                          disabled={ocrRunning}
                          onClick={() => {
                            setPdfFile(null);
                            setSoHieu("");
                            setLawName("");
                            setEffectiveDate("");
                          }}
                        >
                          Xóa nhập
                        </button>
                        <button type="submit" className="admin-btn primary" disabled={ocrRunning || !pdfFile}>
                          {ocrRunning
                            ? "Đang xử lý OCR…"
                            : ocrAutoAnalyze
                            ? "Chạy OCR & Phân tích tự động"
                            : "Chỉ trích xuất Markdown"}
                        </button>
                      </div>
                    </form>
                  ) : (
                    <form onSubmit={handleAnalyze} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                      {ocrSummary && (
                        <div className="ocr-progress-bar">
                          <span>
                            Đã trích xuất OCR {ocrSummary.pageCount} trang ({(ocrSummary.elapsedMs / 1000).toFixed(1)}s). Kiểm tra lại nội dung Markdown bên dưới rồi bấm Phân tích.
                          </span>
                        </div>
                      )}
                      <div className="admin-card-head">
                        <label htmlFor="admMd" style={{ fontSize: 12, fontWeight: 600, color: "var(--ink-secondary)" }}>
                          Nội dung Markdown {filename ? `(${filename})` : ""}
                        </label>
                        <label className="admin-btn sm">
                          Chọn tệp .md
                          <input type="file" accept=".md,.txt" hidden onChange={handleUploadFile} />
                        </label>
                      </div>
                      <textarea
                        id="admMd"
                        className="admin-textarea"
                        placeholder="Dán nội dung điều luật hoặc chọn tệp .md ở góc phải..."
                        value={markdownText}
                        onChange={(e) => setMarkdownText(e.target.value)}
                      />
                      <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                        <button
                          type="button"
                          className="admin-btn"
                          onClick={() => {
                            setMarkdownText("");
                            setFilename("");
                            setOcrSummary(null);
                            setSoHieu("");
                            setLawName("");
                            setEffectiveDate("");
                          }}
                        >
                          Xóa nhập
                        </button>
                        <button type="submit" className="admin-btn primary" disabled={analyzing}>
                          {analyzing ? "Đang phân tích…" : "Phân tích & Chờ duyệt"}
                        </button>
                      </div>
                    </form>
                  )}
                </div>
              </>
            )}

            {/* ============== TAB 2: HÀNG CHỜ DUYỆT ============== */}
            {tab === "review" && (
              <>
                {pendingList.length === 0 ? (
                  <div className="admin-card">
                    <div className="admin-empty">Không có lô chunking nào đang chờ duyệt.</div>
                  </div>
                ) : (
                  <>
                    <div className="admin-card">
                      <h2 className="admin-card-title">Danh sách lô đang chờ ({pendingList.length})</h2>
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        {pendingList.map((item) => (
                          <button
                            type="button"
                            key={item.session_id}
                            className={`admin-list-btn ${selectedSessionId === item.session_id ? "active" : ""}`}
                            onClick={() => loadReviewDetail(item.session_id)}
                          >
                            <div>
                              <div style={{ fontWeight: 600, color: "var(--blue-950)" }}>
                                {item.new_document?.so_hieu || item.filename}
                              </div>
                              <div className="admin-stat-sub">{item.created_at} · {item.batch_id}</div>
                            </div>
                            <div className="admin-row">
                              {item.attention_count > 0 && (
                                <span className="status-pill warn">Cần lưu ý: {item.attention_count}</span>
                              )}
                              <span className="status-pill active">Hợp lệ: {item.auto_pass_count}</span>
                            </div>
                          </button>
                        ))}
                      </div>
                    </div>

                    {reviewDetail && (
                      <div className="admin-card">
                        <div className="admin-card-head">
                          <div>
                            <h2 className="admin-card-title">
                              {reviewDetail.review_batch?.new_document?.so_hieu || reviewDetail.filename}
                            </h2>
                            <div className="admin-stat-sub">
                              Mã lô: <span className="admin-mono">{reviewDetail.review_batch?.batch_id}</span>
                              {" · "}Phân tích: {reviewDetail.elapsed_ms} ms
                            </div>
                          </div>
                          <button
                            type="button"
                            className="admin-btn"
                            onClick={() => setPendingAddOpen((v) => !v)}
                          >
                            {pendingAddOpen ? "Đóng thêm chunk" : "+ Thêm chunk mới"}
                          </button>
                        </div>

                        {pendingAddOpen && (
                          <div className="chunk-inline-editor">
                            <strong>Thêm Parent Chunk thủ công vào lô chờ duyệt</strong>
                            <input
                              className="admin-input"
                              placeholder="Tiêu đề Điều / Khoản (VD: Điều 15. Quy định bổ sung)"
                              value={pendingAddTitle}
                              onChange={(e) => setPendingAddTitle(e.target.value)}
                            />
                            <textarea
                              className="admin-textarea"
                              style={{ minHeight: 130 }}
                              placeholder="Nhập toàn văn nội dung điều luật..."
                              value={pendingAddText}
                              onChange={(e) => setPendingAddText(e.target.value)}
                            />
                            <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                              <button
                                type="button"
                                className="admin-btn sm"
                                onClick={() => setPendingAddOpen(false)}
                              >
                                Hủy
                              </button>
                              <button
                                type="button"
                                className="admin-btn sm primary"
                                disabled={pendingSaving}
                                onClick={handleAddPendingChunk}
                              >
                                {pendingSaving ? "Đang thêm…" : "Thêm vào lô"}
                              </button>
                            </div>
                          </div>
                        )}

                        {/* Khu vực 1: Cần lưu ý / Bắt buộc rà soát */}
                        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                          <div className="admin-card-head">
                            <strong>Cần lưu ý ({attn.total_attention})</strong>
                          </div>

                          {attn.validation_errors.length > 0 && (
                            <div className="admin-error">
                              {attn.validation_errors.join(" | ")}
                            </div>
                          )}

                          {ocrListAll.length > 0 && (
                            <div className="review-item expire">
                              <div className="admin-card-head">
                                <div>
                                  <span className="status-pill danger" style={{ marginRight: 8 }}>
                                    Lỗi chính tả / OCR (chặn nạp DB)
                                  </span>
                                  <strong>
                                    {ocrListAll.length} chunk cần kiểm duyệt lại (đã chọn nạp: {ocrApprovedIds.length})
                                  </strong>
                                </div>
                                <input
                                  className="admin-input"
                                  style={{ width: 240 }}
                                  placeholder="Lọc theo chunk_id / luật / lỗi..."
                                  value={ocrFilter}
                                  onChange={(e) => setOcrFilter(e.target.value)}
                                />
                              </div>

                              <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 420, overflowY: "auto" }}>
                                {ocrFiltered.slice(0, 150).map((item) => {
                                  const checked = ocrApprovedIds.includes(item.review_id);
                                  return (
                                    <div
                                      key={item.review_id}
                                      style={{
                                        border: "1px solid var(--danger-border)",
                                        borderRadius: 8,
                                        padding: "10px 12px",
                                        background: "var(--bg-app)",
                                        display: "flex",
                                        flexDirection: "column",
                                        gap: 6,
                                      }}
                                    >
                                      <div className="admin-card-head">
                                        <label className="admin-row" style={{ cursor: "pointer", fontWeight: 600 }}>
                                          <input
                                            type="checkbox"
                                            checked={checked}
                                            onChange={() => toggleOcrId(item.review_id)}
                                          />
                                          <span className="admin-mono">{item.new_chunk_id}</span>
                                          <span>{item.law_clause_title}</span>
                                        </label>
                                        <div className="chunk-item-actions">
                                          <span
                                            className={`status-pill ${
                                              item.severity === "fixed"
                                                ? "fixed"
                                                : item.severity === "high"
                                                ? "danger"
                                                : "warn"
                                            }`}
                                          >
                                            {item.severity === "fixed"
                                              ? "Đã sửa tay"
                                              : item.severity === "high"
                                              ? "Lỗi nặng"
                                              : "Cần xem"}
                                          </span>
                                          <button
                                            type="button"
                                            className="admin-btn sm"
                                            onClick={() =>
                                              openPendingChunkEditor(
                                                item.new_chunk_id,
                                                item.law_clause_title,
                                                item.full_text || item.text || item.text_preview
                                              )
                                            }
                                          >
                                            Sửa
                                          </button>
                                          <button
                                            type="button"
                                            className="admin-btn sm danger"
                                            onClick={() => handleDeletePendingChunk(item.new_chunk_id)}
                                          >
                                            Xóa
                                          </button>
                                        </div>
                                      </div>
                                      <div className="admin-stat-sub">{item.original_law_name}</div>
                                      <div style={{ fontSize: 12.6, color: "var(--ink)" }}>{item.reason}</div>
                                      {item.snippets && item.snippets.length > 0 && (
                                        <div style={{ fontSize: 12, color: "var(--danger-ink)", fontFamily: "var(--font-mono)" }}>
                                          Mẫu lỗi: {item.snippets.join(" | ")}
                                        </div>
                                      )}
                                      {pendingEditId === item.new_chunk_id ? (
                                        <div className="chunk-inline-editor">
                                          <input
                                            className="admin-input"
                                            value={pendingEditTitle}
                                            onChange={(e) => setPendingEditTitle(e.target.value)}
                                            placeholder="Tiêu đề Điều / Khoản"
                                          />
                                          <textarea
                                            className="admin-textarea"
                                            style={{ minHeight: 160 }}
                                            value={pendingEditText}
                                            onChange={(e) => setPendingEditText(e.target.value)}
                                          />
                                          <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                                            <button
                                              type="button"
                                              className="admin-btn sm"
                                              onClick={() => setPendingEditId("")}
                                            >
                                              Hủy
                                            </button>
                                            <button
                                              type="button"
                                              className="admin-btn sm primary"
                                              disabled={pendingSaving}
                                              onClick={handleSavePendingChunk}
                                            >
                                              {pendingSaving ? "Đang lưu…" : "Lưu sửa"}
                                            </button>
                                          </div>
                                        </div>
                                      ) : (
                                        <div className="admin-stat-sub">{item.text_preview}</div>
                                      )}
                                    </div>
                                  );
                                })}
                                {ocrFiltered.length > 150 && (
                                  <div className="admin-stat-sub">
                                    Đang hiển thị 150 / {ocrFiltered.length} chunk — nhập từ khóa ở ô lọc để xem các chunk khác.
                                  </div>
                                )}
                              </div>
                            </div>
                          )}

                          {attn.UPDATE_REPLACE.map((item) => {
                            const ch = updChoices[item.review_id] || {
                              selected: true,
                              chosen_mode: item.recommended_mode,
                            };
                            return (
                              <div className="review-item attention" key={item.review_id}>
                                <div className="admin-card-head">
                                  <label className="admin-row" style={{ cursor: "pointer", fontWeight: 600 }}>
                                    <input
                                      type="checkbox"
                                      checked={ch.selected}
                                      onChange={(e) =>
                                        setUpdChoices((prev) => ({
                                          ...prev,
                                          [item.review_id]: { ...ch, selected: e.target.checked },
                                        }))
                                      }
                                    />
                                    <span className="status-pill info">Thay thế / Bổ sung</span>
                                    <span>{item.new_chunk.law_clause_title}</span>
                                  </label>

                                  <select
                                    className="admin-select"
                                    style={{ width: 220 }}
                                    value={ch.chosen_mode}
                                    onChange={(e) =>
                                      setUpdChoices((prev) => ({
                                        ...prev,
                                        [item.review_id]: { ...ch, chosen_mode: e.target.value },
                                      }))
                                    }
                                  >
                                    {(item.allowed_modes || []).map((m) => (
                                      <option key={m} value={m}>
                                        {MODE_LABEL[m] || m}
                                      </option>
                                    ))}
                                  </select>
                                </div>

                                <div className="admin-stat-sub">{item.reason}</div>

                                <div className="diff-pair">
                                  <div className="diff-pane">
                                    <strong>Hiện có trong Qdrant</strong>
                                    {(item.old_chunks || []).map((o) => (
                                      <div key={o.chunk_id} style={{ marginBottom: 6 }}>
                                        <span className="admin-mono">{o.chunk_id}</span> · {STATUS_LABEL[o.current_status] || o.current_status}
                                        <div>{o.text_preview}</div>
                                      </div>
                                    ))}
                                  </div>
                                  <div className="diff-pane">
                                    <div className="admin-card-head" style={{ marginBottom: 6 }}>
                                      <strong style={{ marginBottom: 0 }}>Bản mới nạp vào</strong>
                                      <div className="chunk-item-actions">
                                        <button
                                          type="button"
                                          className="admin-btn sm"
                                          onClick={() =>
                                            openPendingChunkEditor(
                                              item.new_chunk.chunk_id,
                                              item.new_chunk.law_clause_title,
                                              item.full_text || item.new_chunk.text || item.new_chunk.text_preview
                                            )
                                          }
                                        >
                                          Sửa
                                        </button>
                                        <button
                                          type="button"
                                          className="admin-btn sm danger"
                                          onClick={() => handleDeletePendingChunk(item.new_chunk.chunk_id)}
                                        >
                                          Xóa
                                        </button>
                                      </div>
                                    </div>
                                    <span className="admin-mono">{item.new_chunk.chunk_id}</span>
                                    {pendingEditId === item.new_chunk.chunk_id ? (
                                      <div className="chunk-inline-editor">
                                        <input
                                          className="admin-input"
                                          value={pendingEditTitle}
                                          onChange={(e) => setPendingEditTitle(e.target.value)}
                                        />
                                        <textarea
                                          className="admin-textarea"
                                          style={{ minHeight: 150 }}
                                          value={pendingEditText}
                                          onChange={(e) => setPendingEditText(e.target.value)}
                                        />
                                        <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                                          <button
                                            type="button"
                                            className="admin-btn sm"
                                            onClick={() => setPendingEditId("")}
                                          >
                                            Hủy
                                          </button>
                                          <button
                                            type="button"
                                            className="admin-btn sm primary"
                                            disabled={pendingSaving}
                                            onClick={handleSavePendingChunk}
                                          >
                                            {pendingSaving ? "Đang lưu…" : "Lưu sửa"}
                                          </button>
                                        </div>
                                      </div>
                                    ) : (
                                      <div>{item.new_chunk.text_preview}</div>
                                    )}
                                  </div>
                                </div>
                              </div>
                            );
                          })}

                          {attn.EXPIRE.map((item) => {
                            const ch = expChoices[item.review_id] || {
                              selected: true,
                              expiry_settings: item.expiry_settings || {},
                            };
                            const es = ch.expiry_settings || {};
                            const updateExp = (patch) => {
                              setExpChoices((prev) => ({
                                ...prev,
                                [item.review_id]: {
                                  ...ch,
                                  expiry_settings: { ...es, ...patch },
                                },
                              }));
                            };
                            return (
                              <div className="review-item expire" key={item.review_id}>
                                <label className="admin-row" style={{ cursor: "pointer", fontWeight: 600 }}>
                                  <input
                                    type="checkbox"
                                    checked={ch.selected}
                                    onChange={(e) =>
                                      setExpChoices((prev) => ({
                                        ...prev,
                                        [item.review_id]: { ...ch, selected: e.target.checked },
                                      }))
                                    }
                                  />
                                  <span className="status-pill danger">Hết hiệu lực</span>
                                  <span>
                                    {item.target_law_code} ({item.affected_parent_count} Parent, {item.affected_semantic_count} Semantic)
                                  </span>
                                </label>

                                <div className="expiry-grid">
                                  <div className="admin-field">
                                    <label>Cách xử lý</label>
                                    <select
                                      className="admin-select"
                                      value={es.expiry_mode || "immediate"}
                                      onChange={(e) => updateExp({ expiry_mode: e.target.value })}
                                    >
                                      <option value="immediate">Hết hiệu lực ngay</option>
                                      <option value="scheduled">Hẹn ngày hết hiệu lực</option>
                                      <option value="keep_active">Giữ còn hiệu lực</option>
                                    </select>
                                  </div>
                                  <div className="admin-field">
                                    <label>Ngày hiệu lực</label>
                                    <input
                                      type="date"
                                      className="admin-input"
                                      value={es.effective_date || ""}
                                      onChange={(e) => updateExp({ effective_date: e.target.value })}
                                    />
                                  </div>
                                  <div className="admin-field">
                                    <label>Phạm vi</label>
                                    <select
                                      className="admin-select"
                                      value={es.scope || "specific_articles"}
                                      onChange={(e) => updateExp({ scope: e.target.value })}
                                    >
                                      <option value="full_law">Toàn văn bản</option>
                                      <option value="specific_articles">Từng Điều chỉ định</option>
                                    </select>
                                  </div>
                                </div>

                                <div className="admin-field">
                                  <label>Lý do</label>
                                  <input
                                    className="admin-input"
                                    value={es.expiry_reason || ""}
                                    onChange={(e) => updateExp({ expiry_reason: e.target.value })}
                                  />
                                </div>
                              </div>
                            );
                          })}

                          {attn.SKIPPED.length > 0 && (
                            <div className="review-item">
                              <strong>Trùng nội dung đã có ({attn.SKIPPED.length}) — sẽ bỏ qua</strong>
                              {attn.SKIPPED.map((s) => (
                                <div key={s.review_id} className="admin-stat-sub">
                                  <span className="admin-mono">{s.new_chunk_id}</span> trùng{" "}
                                  <span className="admin-mono">{s.existing_chunk_id}</span>
                                </div>
                              ))}
                            </div>
                          )}

                          {attn.total_attention === 0 && (
                            <div className="admin-stat-sub">
                              Không có luật sửa đổi, thay thế hoặc hết hiệu lực nào cần lưu ý.
                            </div>
                          )}
                        </div>

                        {/* Khu vực 2: Phù hợp — Tự động cho qua */}
                        <div className="review-item">
                          <div className="admin-card-head">
                            <div>
                              <strong>Chunk mới phù hợp ({newSelectedIds.length}/{autoPassItems.length})</strong>
                              <span className="admin-stat-sub" style={{ marginLeft: 8 }}>
                                Đạt chuẩn schema, tự động cho qua khi duyệt
                              </span>
                            </div>
                            <div className="admin-row">
                              {autoPassItems.length > 0 && (
                                <button
                                  type="button"
                                  className="admin-btn"
                                  onClick={() => setShowAutoPass((v) => !v)}
                                >
                                  {showAutoPass ? "Thu gọn" : "Xem danh sách"}
                                </button>
                              )}
                            </div>
                          </div>

                          {showAutoPass && (
                            <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 280, overflowY: "auto" }}>
                              <div className="admin-row">
                                <button
                                  type="button"
                                  className="admin-btn"
                                  onClick={() => setNewSelectedIds(autoPassItems.map((it) => it.review_id))}
                                >
                                  Chọn tất cả
                                </button>
                                <button
                                  type="button"
                                  className="admin-btn"
                                  onClick={() => setNewSelectedIds([])}
                                >
                                  Bỏ chọn tất cả
                                </button>
                              </div>
                              {autoPassItems.map((item) => (
                                <div
                                  key={item.review_id}
                                  style={{
                                    display: "flex",
                                    flexDirection: "column",
                                    gap: 6,
                                    padding: "7px 10px",
                                    borderRadius: 6,
                                    background: "#ffffff",
                                    border: "1px solid var(--line)",
                                  }}
                                >
                                  <div className="admin-card-head">
                                    <label
                                      style={{
                                        display: "flex",
                                        gap: 8,
                                        alignItems: "flex-start",
                                        fontSize: 12.6,
                                        cursor: "pointer",
                                      }}
                                    >
                                      <input
                                        type="checkbox"
                                        checked={newSelectedIds.includes(item.review_id)}
                                        onChange={() => toggleNewId(item.review_id)}
                                      />
                                      <span>
                                        <span className="admin-mono">{item.new_chunk_id}</span> · {item.law_clause_title} ({item.semantic_children_count} semantic)
                                      </span>
                                    </label>
                                    <div className="chunk-item-actions">
                                      <button
                                        type="button"
                                        className="admin-btn sm"
                                        onClick={() =>
                                          openPendingChunkEditor(
                                            item.new_chunk_id,
                                            item.law_clause_title,
                                            item.full_text || item.text || item.text_preview
                                          )
                                        }
                                      >
                                        Sửa
                                      </button>
                                      <button
                                        type="button"
                                        className="admin-btn sm danger"
                                        onClick={() => handleDeletePendingChunk(item.new_chunk_id)}
                                      >
                                        Xóa
                                      </button>
                                    </div>
                                  </div>
                                  {pendingEditId === item.new_chunk_id && (
                                    <div className="chunk-inline-editor">
                                      <input
                                        className="admin-input"
                                        value={pendingEditTitle}
                                        onChange={(e) => setPendingEditTitle(e.target.value)}
                                      />
                                      <textarea
                                        className="admin-textarea"
                                        style={{ minHeight: 140 }}
                                        value={pendingEditText}
                                        onChange={(e) => setPendingEditText(e.target.value)}
                                      />
                                      <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                                        <button
                                          type="button"
                                          className="admin-btn sm"
                                          onClick={() => setPendingEditId("")}
                                        >
                                          Hủy
                                        </button>
                                        <button
                                          type="button"
                                          className="admin-btn sm primary"
                                          disabled={pendingSaving}
                                          onClick={handleSavePendingChunk}
                                        >
                                          {pendingSaving ? "Đang lưu…" : "Lưu sửa"}
                                        </button>
                                      </div>
                                    </div>
                                  )}
                                </div>
                              ))}
                            </div>
                          )}
                        </div>

                        {/* Thanh duyệt cuối */}
                        <div className="admin-review-footer">
                          <input
                            className="admin-input"
                            style={{ maxWidth: 420 }}
                            placeholder="Ghi chú duyệt (tùy chọn)"
                            value={adminNote}
                            onChange={(e) => setAdminNote(e.target.value)}
                          />
                          <div className="admin-row">
                            <button
                              type="button"
                              className="admin-btn danger"
                              disabled={deciding}
                              onClick={() => handleDecision("cancel")}
                            >
                              Hủy lô
                            </button>
                            <button
                              type="button"
                              className="admin-btn primary"
                              disabled={deciding || totalSelectedApplyCount === 0}
                              onClick={() => handleDecision("apply_batch")}
                            >
                              {deciding
                                ? "Đang nạp vào Qdrant…"
                                : `Nạp các mục đã chọn (${totalSelectedApplyCount})`}
                            </button>
                          </div>
                        </div>
                      </div>
                    )}
                  </>
                )}
              </>
            )}

            {/* ============== TAB 3: KHO CHUNK QDRANT ============== */}
            {tab === "chunks" && (
              <>
                <div className="admin-card">
                  <div className="admin-form-grid">
                    <div className="admin-field">
                      <label>Loại chunk</label>
                      <select
                        className="admin-select"
                        value={chunkType}
                        onChange={(e) => {
                          setChunkType(e.target.value);
                          setChunkOffset(0);
                          loadChunks({ type: e.target.value, offset: 0 });
                        }}
                      >
                        <option value="parent">Parent (13 field)</option>
                        <option value="semantic">Semantic (5 field)</option>
                      </select>
                    </div>

                    <div className="admin-field">
                      <label>Trạng thái</label>
                      <select
                        className="admin-select"
                        value={chunkStatus}
                        onChange={(e) => {
                          setChunkStatus(e.target.value);
                          setChunkOffset(0);
                          loadChunks({ status: e.target.value, offset: 0 });
                        }}
                      >
                        <option value="">Tất cả</option>
                        <option value="active">Còn hiệu lực</option>
                        <option value="amended">Đã sửa đổi</option>
                        <option value="expired">Hết hiệu lực</option>
                      </select>
                    </div>

                    <div className="admin-field">
                      <label>Văn bản luật</label>
                      <select
                        className="admin-select"
                        value={chunkLaw}
                        onChange={(e) => {
                          setChunkLaw(e.target.value);
                          setChunkOffset(0);
                          loadChunks({ lawName: e.target.value, offset: 0 });
                        }}
                      >
                        <option value="">Tất cả văn bản</option>
                        {(chunksData.law_names || []).map((name) => (
                          <option key={name} value={name}>
                            {name}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="admin-row">
                    <input
                      className="admin-input"
                      style={{ flex: 1, minWidth: 220 }}
                      placeholder="Tìm theo chunk_id, Điều/Khoản hoặc nội dung..."
                      value={chunkQuery}
                      onChange={(e) => setChunkQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          setChunkOffset(0);
                          loadChunks({ q: chunkQuery, offset: 0 });
                        }
                      }}
                    />
                    <button
                      type="button"
                      className="admin-btn primary"
                      onClick={() => {
                        setChunkOffset(0);
                        loadChunks({ q: chunkQuery, offset: 0 });
                      }}
                    >
                      Tìm kiếm
                    </button>
                    <button
                      type="button"
                      className="admin-btn"
                      onClick={() => loadChunks({ refresh: true })}
                    >
                      Làm mới
                    </button>
                    <button
                      type="button"
                      className="admin-btn primary"
                      onClick={() => setQAddOpen((v) => !v)}
                    >
                      {qAddOpen ? "Đóng thêm" : "+ Thêm chunk mới"}
                    </button>
                  </div>

                  {qAddOpen && (
                    <div className="chunk-inline-editor">
                      <strong>Thêm Parent Chunk mới trực tiếp vào Qdrant</strong>
                      <div className="admin-form-grid">
                        <div className="admin-field">
                          <label>Tên văn bản luật</label>
                          <input
                            className="admin-input"
                            placeholder="VD: Luật Giáo dục (72/VBHN-VPQH)"
                            value={qAddLawName}
                            onChange={(e) => setQAddLawName(e.target.value)}
                          />
                        </div>
                        <div className="admin-field">
                          <label>Số hiệu</label>
                          <input
                            className="admin-input"
                            placeholder="VD: 72/VBHN-VPQH"
                            value={qAddSoHieu}
                            onChange={(e) => setQAddSoHieu(e.target.value)}
                          />
                        </div>
                        <div className="admin-field">
                          <label>Trạng thái</label>
                          <select
                            className="admin-select"
                            value={qAddStatus}
                            onChange={(e) => setQAddStatus(e.target.value)}
                          >
                            <option value="active">Còn hiệu lực</option>
                            <option value="amended">Đã sửa đổi</option>
                            <option value="expired">Hết hiệu lực</option>
                          </select>
                        </div>
                      </div>
                      <div className="admin-form-grid" style={{ gridTemplateColumns: "2fr 1fr" }}>
                        <div className="admin-field">
                          <label>Tiêu đề Điều / Khoản</label>
                          <input
                            className="admin-input"
                            placeholder="VD: Điều 85. Học bổng, trợ cấp xã hội"
                            value={qAddTitle}
                            onChange={(e) => setQAddTitle(e.target.value)}
                          />
                        </div>
                        <div className="admin-field">
                          <label>Ngày ban hành</label>
                          <input
                            type="date"
                            className="admin-input"
                            value={qAddIssueDate}
                            onChange={(e) => setQAddIssueDate(e.target.value)}
                          />
                        </div>
                      </div>
                      <textarea
                        className="admin-textarea"
                        style={{ minHeight: 150 }}
                        placeholder="Nhập nội dung đầy đủ của Parent Chunk (hệ thống tự nhúng vector BGE-M3 + BM25)..."
                        value={qAddText}
                        onChange={(e) => setQAddText(e.target.value)}
                      />
                      <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                        <button type="button" className="admin-btn sm" onClick={() => setQAddOpen(false)}>
                          Hủy
                        </button>
                        <button
                          type="button"
                          className="admin-btn sm primary"
                          disabled={qSaving}
                          onClick={handleAddQdrantChunk}
                        >
                          {qSaving ? "Đang nạp vào Qdrant…" : "Thêm vào Qdrant"}
                        </button>
                      </div>
                    </div>
                  )}

                  <div className="admin-table-wrap">
                    <table className="admin-table">
                      <thead>
                        <tr>
                          <th>chunk_id</th>
                          <th>Điều / Khoản</th>
                          <th>Trạng thái</th>
                          <th>Nội dung tóm tắt</th>
                        </tr>
                      </thead>
                      <tbody>
                        {loadingChunks ? (
                          <tr>
                            <td colSpan={4} className="admin-empty">Đang tải dữ liệu từ Qdrant…</td>
                          </tr>
                        ) : chunksData.items.length === 0 ? (
                          <tr>
                            <td colSpan={4} className="admin-empty">Không tìm thấy chunk phù hợp.</td>
                          </tr>
                        ) : (
                          chunksData.items.map((item) => (
                            <tr
                              key={item.chunk_id}
                              style={{ cursor: "pointer" }}
                              onClick={() => setActiveChunk(item)}
                            >
                              <td className="admin-mono">{item.chunk_id}</td>
                              <td>{item.law_clause_title || item.parent_chunk_id}</td>
                              <td>
                                <span className={`status-pill ${item.status}`}>
                                  {STATUS_LABEL[item.status] || item.status}
                                </span>
                              </td>
                              <td>
                                {String(item.text || "").replace(/\s+/g, " ").slice(0, 120)}
                                {String(item.text || "").length > 120 ? "…" : ""}
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>

                  <div className="admin-review-footer">
                    <span className="admin-stat-sub">
                      Hiển thị {chunksData.total === 0 ? 0 : chunkOffset + 1}–
                      {Math.min(chunkOffset + 25, chunksData.total)} / {chunksData.total.toLocaleString("vi-VN")} chunk
                    </span>
                    <div className="admin-row">
                      <button
                        type="button"
                        className="admin-btn"
                        disabled={chunkOffset === 0}
                        onClick={() => {
                          const next = Math.max(0, chunkOffset - 25);
                          setChunkOffset(next);
                          loadChunks({ offset: next });
                        }}
                      >
                        <ChevronLeftIcon size={14} /> Trước
                      </button>
                      <button
                        type="button"
                        className="admin-btn"
                        disabled={chunkOffset + 25 >= chunksData.total}
                        onClick={() => {
                          const next = chunkOffset + 25;
                          setChunkOffset(next);
                          loadChunks({ offset: next });
                        }}
                      >
                        Sau <ChevronRightIcon size={14} />
                      </button>
                    </div>
                  </div>
                </div>

                {activeChunk && (
                  <div className="admin-card">
                    <div className="admin-card-head">
                      <h2 className="admin-card-title">{activeChunk.chunk_id}</h2>
                      <div className="chunk-item-actions">
                        <button
                          type="button"
                          className="admin-btn"
                          onClick={() =>
                            qEditOpen ? setQEditOpen(false) : openQdrantChunkEditor(activeChunk)
                          }
                        >
                          {qEditOpen ? "Hủy sửa" : "Sửa chunk"}
                        </button>
                        <button
                          type="button"
                          className="admin-btn danger"
                          onClick={() => handleDeleteQdrantChunk(activeChunk)}
                        >
                          Xóa chunk
                        </button>
                        <button
                          type="button"
                          className="admin-btn"
                          onClick={() => {
                            setActiveChunk(null);
                            setQEditOpen(false);
                          }}
                        >
                          Đóng
                        </button>
                      </div>
                    </div>

                    {qEditOpen ? (
                      <div className="chunk-inline-editor">
                        <div className="admin-form-grid" style={{ gridTemplateColumns: "2fr 1fr" }}>
                          {!activeChunk.parent_chunk_id && (
                            <div className="admin-field">
                              <label>Tiêu đề Điều / Khoản</label>
                              <input
                                className="admin-input"
                                value={qEditTitle}
                                onChange={(e) => setQEditTitle(e.target.value)}
                              />
                            </div>
                          )}
                          <div className="admin-field">
                            <label>Trạng thái hiệu lực</label>
                            <select
                              className="admin-select"
                              value={qEditStatus}
                              onChange={(e) => setQEditStatus(e.target.value)}
                            >
                              <option value="active">Còn hiệu lực</option>
                              <option value="amended">Đã sửa đổi</option>
                              <option value="expired">Hết hiệu lực</option>
                            </select>
                          </div>
                        </div>
                        <div className="admin-field">
                          <label>Nội dung chunk</label>
                          <textarea
                            className="admin-textarea"
                            style={{ minHeight: 220 }}
                            value={qEditText}
                            onChange={(e) => setQEditText(e.target.value)}
                          />
                        </div>
                        <div className="admin-review-footer">
                          <span className="admin-stat-sub">
                            {qEditText.trim() !== String(activeChunk.text || "").trim()
                              ? "Nội dung thay đổi → hệ thống tự nhúng lại vector BGE-M3 + BM25 khi lưu."
                              : "Chỉ sửa tiêu đề/trạng thái → cập nhật metadata ngay lập tức ($0 re-embed)."}
                          </span>
                          <div className="admin-row">
                            <button
                              type="button"
                              className="admin-btn sm"
                              onClick={() => setQEditOpen(false)}
                            >
                              Hủy
                            </button>
                            <button
                              type="button"
                              className="admin-btn sm primary"
                              disabled={qSaving}
                              onClick={handleSaveQdrantChunk}
                            >
                              {qSaving ? "Đang lưu…" : "Lưu thay đổi"}
                            </button>
                          </div>
                        </div>
                      </div>
                    ) : (
                      <>
                        <div className="admin-meta-grid">
                          {Object.entries(activeChunk)
                            .filter(([k]) => k !== "text" && !k.startsWith("_"))
                            .map(([k, v]) => (
                              <div key={k}>
                                <div className="admin-meta-key">{k}</div>
                                <div>{Array.isArray(v) ? (v.length ? v.join(", ") : "[]") : String(v ?? "null")}</div>
                              </div>
                            ))}
                        </div>

                        <div className="admin-detail-legal">
                          <LegalMarkdownView text={activeChunk.text} />
                        </div>
                      </>
                    )}
                  </div>
                )}
              </>
            )}

            {/* ============== TAB 4: ĐÁNH GIÁ & GÓP Ý NGƯỜI DÙNG ============== */}
            {tab === "feedback" && (
              <>
                <div className="admin-stats">
                  <div className="admin-stat">
                    <div className="admin-stat-label">Tổng ghi nhận</div>
                    <div className="admin-stat-value">{fbData.stats?.total ?? 0}</div>
                    <div className="admin-stat-sub">
                      {fbData.stats?.local_count ?? 0} kho luật · {fbData.stats?.web_count ?? 0} web search
                    </div>
                  </div>
                  <div className="admin-stat">
                    <div className="admin-stat-label">Hữu ích</div>
                    <div className="admin-stat-value">{fbData.stats?.helpful_count ?? 0}</div>
                    <div className="admin-stat-sub">Lượt đánh giá tích cực</div>
                  </div>
                  <div className="admin-stat">
                    <div className="admin-stat-label">Góp ý kiểm tra</div>
                    <div className="admin-stat-value">{fbData.stats?.report_count ?? 0}</div>
                    <div className="admin-stat-sub">Thông tin cần kiểm chứng lại</div>
                  </div>
                  <div className="admin-stat">
                    <div className="admin-stat-label">Chờ rà soát</div>
                    <div className="admin-stat-value">{fbData.stats?.pending_reports_count ?? 0}</div>
                    <div className="admin-stat-sub">Góp ý chưa được duyệt</div>
                  </div>
                </div>

                <div className="admin-card">
                  <div className="admin-form-grid">
                    <div className="admin-field">
                      <label>Loại phản hồi</label>
                      <select
                        className="admin-select"
                        value={fbType}
                        onChange={(e) => {
                          setFbType(e.target.value);
                          loadFeedback({ type: e.target.value });
                        }}
                      >
                        <option value="">Tất cả</option>
                        <option value="inaccurate_report">Góp ý cần kiểm tra</option>
                        <option value="helpful">Hữu ích</option>
                      </select>
                    </div>
                    <div className="admin-field">
                      <label>Nguồn trả lời</label>
                      <select
                        className="admin-select"
                        value={fbSource}
                        onChange={(e) => {
                          setFbSource(e.target.value);
                          loadFeedback({ sourceMode: e.target.value });
                        }}
                      >
                        <option value="">Tất cả nguồn</option>
                        <option value="local">Kho luật (Local)</option>
                        <option value="web">Web Search</option>
                      </select>
                    </div>
                    <div className="admin-field">
                      <label>Trạng thái rà soát</label>
                      <select
                        className="admin-select"
                        value={fbStatus}
                        onChange={(e) => {
                          setFbStatus(e.target.value);
                          loadFeedback({ reviewStatus: e.target.value });
                        }}
                      >
                        <option value="">Tất cả trạng thái</option>
                        <option value="pending">Chờ rà soát</option>
                        <option value="reviewed">Đã rà soát</option>
                        <option value="resolved">Đã xử lý</option>
                      </select>
                    </div>
                  </div>

                  <div className="admin-row">
                    <input
                      className="admin-input"
                      style={{ flex: 1, minWidth: 220 }}
                      placeholder="Tìm theo câu hỏi, câu trả lời, góp ý hoặc người gửi..."
                      value={fbQuery}
                      onChange={(e) => setFbQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") loadFeedback({ q: fbQuery });
                      }}
                    />
                    <button
                      type="button"
                      className="admin-btn primary"
                      onClick={() => loadFeedback({ q: fbQuery })}
                    >
                      Tìm kiếm
                    </button>
                    <button
                      type="button"
                      className="admin-btn"
                      onClick={() => {
                        loadFeedback();
                        refreshOverview();
                      }}
                    >
                      Làm mới
                    </button>
                  </div>

                  <div className="admin-table-wrap">
                    <table className="admin-table">
                      <thead>
                        <tr>
                          <th>Thời gian</th>
                          <th>Loại</th>
                          <th>Nguồn</th>
                          <th>Câu hỏi</th>
                          <th>Chunk / Nguồn</th>
                          <th>Người gửi</th>
                          <th>Trạng thái</th>
                        </tr>
                      </thead>
                      <tbody>
                        {loadingFb ? (
                          <tr>
                            <td colSpan={7} className="admin-empty">Đang tải dữ liệu đánh giá…</td>
                          </tr>
                        ) : (fbData.items || []).length === 0 ? (
                          <tr>
                            <td colSpan={7} className="admin-empty">Chưa có đánh giá hoặc góp ý nào phù hợp.</td>
                          </tr>
                        ) : (
                          (fbData.items || []).map((item) => (
                            <tr
                              key={item.feedback_id}
                              className={activeFb?.feedback_id === item.feedback_id ? "admin-row-active" : ""}
                              style={{ cursor: "pointer" }}
                              onClick={() => handleOpenFeedback(item)}
                            >
                              <td style={{ whiteSpace: "nowrap" }}>
                                {String(item.created_at || "").replace("T", " ").slice(0, 16)}
                              </td>
                              <td>
                                <span
                                  className={`status-pill ${
                                    item.feedback_type === "helpful" ? "ok" : "warn"
                                  }`}
                                >
                                  {item.feedback_type === "helpful" ? "Hữu ích" : "Góp ý"}
                                </span>
                              </td>
                              <td>
                                <span className={`status-pill ${item.source_mode === "web" ? "info" : "active"}`}>
                                  {item.source_mode === "web" ? "Web search" : "Kho luật"}
                                </span>
                              </td>
                              <td>
                                <div className="fb-cell-q">{item.question || "—"}</div>
                                {item.user_comment && (
                                  <div className="admin-stat-sub">Góp ý: {item.user_comment}</div>
                                )}
                              </td>
                              <td>{(item.extracted_chunks || []).length} mục</td>
                              <td>{item.user_label || "Khách"}</td>
                              <td>
                                <span
                                  className={`status-pill ${
                                    item.review_status === "resolved"
                                      ? "ok"
                                      : item.review_status === "pending"
                                      ? "danger"
                                      : "info"
                                  }`}
                                >
                                  {FEEDBACK_STATUS_LABEL[item.review_status] || item.review_status}
                                </span>
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>

                {activeFb && (
                  <div className="admin-card">
                    <div className="admin-card-head">
                      <div>
                        <h2 className="admin-card-title">
                          {activeFb.feedback_type === "helpful"
                            ? "Chi tiết đánh giá Hữu ích"
                            : "Chi tiết góp ý cần kiểm tra tính chính xác"}
                        </h2>
                        <div className="admin-stat-sub">
                          <span className="admin-mono">{activeFb.feedback_id}</span>
                          {" · "}Nguồn: {activeFb.source_mode === "web" ? "Web Search" : "Kho luật (Local)"}
                          {" · "}Người gửi: {activeFb.user_label || "Khách"}
                        </div>
                      </div>
                      <button type="button" className="admin-btn" onClick={() => setActiveFb(null)}>
                        Đóng
                      </button>
                    </div>

                    <div className="fb-detail-block">
                      <div className="fb-detail-label">Câu hỏi của người dùng</div>
                      <div className="fb-detail-text">{activeFb.question || "—"}</div>
                    </div>

                    {activeFb.user_comment && (
                      <div className="fb-detail-block is-report-box">
                        <div className="fb-detail-label">Nội dung góp ý cần kiểm tra</div>
                        <div className="fb-detail-text">{activeFb.user_comment}</div>
                      </div>
                    )}

                    <div className="fb-detail-block">
                      <div className="fb-detail-label">Câu trả lời hệ thống đã hiển thị</div>
                      <div className="admin-detail-legal">
                        <LegalMarkdownView text={activeFb.answer_text || "—"} />
                      </div>
                    </div>

                    <div className="fb-detail-block">
                      <div className="fb-detail-label">
                        {activeFb.source_mode === "web"
                          ? `Nguồn web đã trích xuất (${(activeFb.extracted_chunks || []).length})`
                          : `Các Parent Chunk đã trích xuất (${(activeFb.extracted_chunks || []).length})`}
                      </div>
                      {(activeFb.extracted_chunks || []).length === 0 ? (
                        <div className="admin-stat-sub">Không có nguồn/chunk đính kèm.</div>
                      ) : activeFb.source_mode === "web" ? (
                        <div className="fb-chunk-list">
                          {(activeFb.extracted_chunks || []).map((src, idx) => (
                            <div key={`${src.url}-${idx}`} className="fb-chunk-card">
                              <div className="admin-card-head">
                                <strong>{src.title || src.domain || `Nguồn ${idx + 1}`}</strong>
                                {src.tier_label && <span className="status-pill info">{src.tier_label}</span>}
                              </div>
                              {src.url && (
                                <a
                                  href={src.url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="fb-web-link"
                                >
                                  {src.url}
                                </a>
                              )}
                              {src.snippet && <div className="admin-stat-sub">{src.snippet}</div>}
                            </div>
                          ))}
                        </div>
                      ) : (
                        <div className="fb-chunk-list">
                          {(activeFb.extracted_chunks || []).map((ch, idx) => (
                            <details key={`${ch.chunk_id}-${idx}`} className="fb-chunk-card" open={idx === 0}>
                              <summary className="fb-chunk-summary">
                                <span className="admin-mono">{ch.chunk_id || `chunk-${idx + 1}`}</span>
                                <span className="fb-chunk-title">
                                  {ch.short_label || ch.article || ch.law_name}
                                </span>
                                {ch.law_name && <span className="admin-stat-sub">{ch.law_name}</span>}
                              </summary>
                              <div className="fb-chunk-body">
                                {ch.quote_snippet && (
                                  <div className="fb-quote-box">
                                    <strong>Đoạn trích dẫn:</strong> {ch.quote_snippet}
                                  </div>
                                )}
                                <div className="admin-detail-legal">
                                  <LegalMarkdownView text={ch.parent_text || "Không có nội dung Parent Chunk."} />
                                </div>
                              </div>
                            </details>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="admin-review-footer">
                      <div className="fb-admin-controls">
                        <select
                          className="admin-select"
                          style={{ width: 180 }}
                          value={fbEditStatus}
                          onChange={(e) => setFbEditStatus(e.target.value)}
                        >
                          <option value="pending">Chờ rà soát</option>
                          <option value="reviewed">Đã rà soát</option>
                          <option value="resolved">Đã xử lý</option>
                        </select>
                        <input
                          className="admin-input"
                          style={{ flex: 1, minWidth: 240 }}
                          placeholder="Ghi chú rà soát của Admin (tùy chọn)..."
                          value={fbEditNote}
                          onChange={(e) => setFbEditNote(e.target.value)}
                        />
                      </div>
                      <div className="admin-row">
                        <button
                          type="button"
                          className="admin-btn danger"
                          disabled={savingFb}
                          onClick={() => handleDeleteFeedback(activeFb.feedback_id)}
                        >
                          Xóa
                        </button>
                        <button
                          type="button"
                          className="admin-btn primary"
                          disabled={savingFb}
                          onClick={handleSaveFeedbackReview}
                        >
                          {savingFb ? "Đang lưu…" : "Lưu rà soát"}
                        </button>
                      </div>
                    </div>
                  </div>
                )}
              </>
            )}

            {/* ============== TAB 5: NHẬT KÝ ADMIN ============== */}
            {tab === "logs" && (
              <>
                {scheduledItems.length > 0 && (
                  <div className="admin-card">
                    <div className="admin-card-head">
                      <h2 className="admin-card-title">Lịch hẹn hết hiệu lực ({scheduledItems.length})</h2>
                      <button type="button" className="admin-btn primary" onClick={handleRunScheduled}>
                        Kích hoạt mục đến hạn
                      </button>
                    </div>
                    <div className="admin-table-wrap">
                      <table className="admin-table">
                        <thead>
                          <tr>
                            <th>Văn bản</th>
                            <th>Ngày hiệu lực</th>
                            <th>Phạm vi</th>
                            <th>Trạng thái</th>
                          </tr>
                        </thead>
                        <tbody>
                          {scheduledItems.map((m, idx) => (
                            <tr key={`${m.batch_id}-${idx}`}>
                              <td>{m.target_law_code}</td>
                              <td>{m.effective_date}</td>
                              <td>{m.scope === "full_law" ? "Toàn văn bản" : "Từng Điều"}</td>
                              <td>{m.status === "activated" ? "Đã kích hoạt" : "Đang chờ"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                <div className="admin-card">
                  <div className="admin-card-head">
                    <h2 className="admin-card-title">Lịch sử quản trị</h2>
                    <button type="button" className="admin-btn" onClick={loadLogs}>
                      Làm mới
                    </button>
                  </div>

                  <div className="admin-table-wrap">
                    <table className="admin-table">
                      <thead>
                        <tr>
                          <th>Thời gian</th>
                          <th>Loại</th>
                          <th>Nội dung</th>
                          <th>Mã lô</th>
                          <th>Thao tác</th>
                        </tr>
                      </thead>
                      <tbody>
                        {logsData.events.length === 0 ? (
                          <tr>
                            <td colSpan={5} className="admin-empty">Chưa có bản ghi nhật ký.</td>
                          </tr>
                        ) : (
                          logsData.events.map((ev) => (
                            <tr key={ev.event_id}>
                              <td style={{ whiteSpace: "nowrap" }}>{ev.timestamp}</td>
                              <td>
                                <span
                                  className={`status-pill ${
                                    ev.event_type === "BATCH_APPLIED" || ev.event_type === "INITIAL_INGEST"
                                      ? "ok"
                                      : ev.event_type === "BATCH_CANCELLED" || ev.event_type === "BATCH_ROLLBACK"
                                      ? "danger"
                                      : "info"
                                  }`}
                                >
                                  {EVENT_LABEL[ev.event_type] || ev.event_type}
                                </span>
                              </td>
                              <td>
                                <div style={{ fontWeight: 600 }}>{ev.title}</div>
                                <div className="admin-stat-sub">{ev.summary}</div>
                              </td>
                              <td className="admin-mono">{ev.batch_id || "—"}</td>
                              <td>
                                {ev.can_rollback ? (
                                  <button
                                    type="button"
                                    className="admin-btn danger"
                                    onClick={() => handleRollback(ev.batch_id)}
                                  >
                                    Hoàn tác
                                  </button>
                                ) : ev.rolled_back ? (
                                  <span className="admin-stat-sub">Đã hoàn tác</span>
                                ) : (
                                  "—"
                                )}
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      </main>

      {toast && (
        <div className="toast" role="status" aria-live="polite">
          {toast}
        </div>
      )}
    </div>
  );
}
