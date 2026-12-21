import React, { useCallback, useEffect, useState } from "react";
import {
  adminLogin,
  adminLogout,
  adminMe,
  analyzeDocumentForIngest,
  fetchAdminChunks,
  fetchAdminLogs,
  fetchAdminOverview,
  fetchPendingReviewDetail,
  fetchPendingReviews,
  fetchScheduledExpiries,
  rollbackAdminBatch,
  runScheduledExpiries,
  setAdminUnauthorizedHandler,
  submitIngestDecision,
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
};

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

  // Form nạp văn bản mới
  const [filename, setFilename] = useState("");
  const [soHieu, setSoHieu] = useState("");
  const [lawName, setLawName] = useState("");
  const [effectiveDate, setEffectiveDate] = useState("");
  const [markdownText, setMarkdownText] = useState("");
  const [analyzing, setAnalyzing] = useState(false);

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
  const [errorMsg, setErrorMsg] = useState("");
  const [toast, setToast] = useState("");

  const showToast = useCallback((msg) => {
    setToast(msg);
    setTimeout(() => setToast(""), 2800);
  }, []);

  const refreshOverview = useCallback(async () => {
    try {
      const [ov, pr] = await Promise.all([fetchAdminOverview(), fetchPendingReviews()]);
      setOverview(ov);
      setPendingList(pr.items || []);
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
    if (tab === "review" && !reviewDetail && pendingList.length > 0) {
      loadReviewDetail(pendingList[0].session_id);
    }
  }, [adminUser, tab, loadChunks, loadLogs, reviewDetail, pendingList, loadReviewDetail]);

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

  const tabTitles = {
    ingest: "Nạp văn bản luật mới",
    review: "Hàng chờ duyệt chunking",
    chunks: "Kho chunk Qdrant",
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

                <form className="admin-card" onSubmit={handleAnalyze}>
                  <div className="admin-card-head">
                    <h2 className="admin-card-title">Đưa văn bản luật mới vào hàng chờ duyệt</h2>
                    <label className="admin-btn">
                      Chọn tệp .md
                      <input type="file" accept=".md,.txt" hidden onChange={handleUploadFile} />
                    </label>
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
                        placeholder="Tên đầy đủ (tùy chọn nếu có frontmatter)"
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

                  <div className="admin-field">
                    <label htmlFor="admMd">
                      Nội dung Markdown {filename ? `(${filename})` : ""}
                    </label>
                    <textarea
                      id="admMd"
                      className="admin-textarea"
                      placeholder="Dán nội dung điều luật hoặc chọn tệp .md ở góc phải..."
                      value={markdownText}
                      onChange={(e) => setMarkdownText(e.target.value)}
                    />
                  </div>

                  <div className="admin-row" style={{ justifyContent: "flex-end" }}>
                    <button
                      type="button"
                      className="admin-btn"
                      onClick={() => {
                        setMarkdownText("");
                        setFilename("");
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
                        </div>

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
                                        <span className={`status-pill ${item.severity === "high" ? "danger" : "warn"}`}>
                                          {item.severity === "high" ? "Lỗi nặng" : "Cần xem"}
                                        </span>
                                      </div>
                                      <div className="admin-stat-sub">{item.original_law_name}</div>
                                      <div style={{ fontSize: 12.6, color: "var(--ink)" }}>{item.reason}</div>
                                      {item.snippets && item.snippets.length > 0 && (
                                        <div style={{ fontSize: 12, color: "var(--danger-ink)", fontFamily: "var(--font-mono)" }}>
                                          Mẫu lỗi: {item.snippets.join(" | ")}
                                        </div>
                                      )}
                                      <div className="admin-stat-sub">{item.text_preview}</div>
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
                                    <strong>Bản mới nạp vào</strong>
                                    <span className="admin-mono">{item.new_chunk.chunk_id}</span>
                                    <div>{item.new_chunk.text_preview}</div>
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
                                <label
                                  key={item.review_id}
                                  style={{
                                    display: "flex",
                                    gap: 8,
                                    alignItems: "flex-start",
                                    fontSize: 12.6,
                                    cursor: "pointer",
                                    padding: "6px 8px",
                                    borderRadius: 6,
                                    background: "#ffffff",
                                    border: "1px solid var(--line)",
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
                              disabled={deciding}
                              onClick={() => handleDecision("apply_batch")}
                            >
                              {deciding ? "Đang nạp vào Qdrant…" : "Duyệt hàng loạt"}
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
                  </div>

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
                      <button type="button" className="admin-btn" onClick={() => setActiveChunk(null)}>
                        Đóng
                      </button>
                    </div>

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
                  </div>
                )}
              </>
            )}

            {/* ============== TAB 4: NHẬT KÝ ADMIN ============== */}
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
