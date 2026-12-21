import React, { useEffect, useRef } from "react";
import { CloseIcon, ExpandIcon, NotebookCiteIcon } from "./Icons";

export function ReferenceDrawer({
  doc,
  open,
  wide,
  isResizing,
  activeTab,
  pdfZoom,
  onStartResize,
  onToggleWide,
  onClose,
  onTabChange,
  onZoomChange,
  onCopyQuote,
  onNotify,
}) {
  const matchedRef = useRef(null);

  useEffect(() => {
    if (open && activeTab === "chunk" && matchedRef.current) {
      matchedRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [open, activeTab, doc?.id]);

  if (!doc) return null;

  return (
    <aside className="ref-panel" aria-label="Khung trích dẫn đoạn gốc luật và PDF">
      {open && (
        <div
          className={`ref-resizer ${isResizing ? "active" : ""}`}
          role="separator"
          aria-orientation="vertical"
          aria-label="Kéo để thay đổi độ rộng khung trích dẫn (tối đa 50%)"
          title="Kéo sang trái để mở rộng (tối đa 50%)"
          onPointerDown={onStartResize}
        >
          <span className="ref-resizer-pill" aria-hidden="true">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
              <path
                d="M7 8.5L3.5 12L7 15.5M17 8.5L20.5 12L17 15.5"
                stroke="currentColor"
                strokeWidth="2.1"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <path
                d="M10.5 7V17M13.5 7V17"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
              />
            </svg>
          </span>
        </div>
      )}
      <div className="ref-head">
        <div className="ref-head-title">
          <NotebookCiteIcon size={17} />
          <span>Trích dẫn đoạn gốc luật</span>
        </div>
        <div className="ref-head-actions">
          <button
            type="button"
            className="icon-btn"
            onClick={onToggleWide}
            title={wide ? "Thu gọn khung" : "Mở rộng khung"}
            aria-label="Mở rộng khung đối chiếu"
          >
            <ExpandIcon size={14} />
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            title="Đóng khung"
            aria-label="Đóng khung trích dẫn"
          >
            <CloseIcon size={15} />
          </button>
        </div>
      </div>

      <div className="ref-loc">
        <div className="ref-doc-title">
          {doc.docName}
          {doc.docCode ? ` (${doc.docCode})` : ""}
        </div>
        <div className="ref-crumb">
          {doc.isReal ? (
            <strong>{doc.locationTag || doc.article}</strong>
          ) : (
            <>
              <span>{doc.chapter}</span> › <span>{doc.section}</span> ›{" "}
              <strong>{doc.locationTag}</strong>
            </>
          )}
        </div>
        <div className="ref-badges">
          <span className="ref-badge valid">{doc.status}</span>
          {doc.issuedDate && <span className="ref-badge">Ban hành {doc.issuedDate}</span>}
          {doc.isReal ? (
            <>
              {doc.sourceStage && <span className="ref-badge">Nguồn: {doc.sourceStage}</span>}
              {doc.replacedFromChunkId && (
                <span className="ref-badge">Thay thế bản cũ</span>
              )}
            </>
          ) : (
            <span className="ref-badge">
              Trang {doc.page}/{doc.totalPages}
            </span>
          )}
        </div>
      </div>

      <div className="ref-tabs" role="tablist">
        <button
          type="button"
          className={`ref-tab ${activeTab === "chunk" ? "active" : ""}`}
          role="tab"
          aria-selected={activeTab === "chunk"}
          onClick={() => onTabChange("chunk")}
        >
          Trích dẫn đoạn gốc luật
        </button>
        <button
          type="button"
          className={`ref-tab ${activeTab === "pdf" ? "active" : ""}`}
          role="tab"
          aria-selected={activeTab === "pdf"}
          onClick={() => onTabChange("pdf")}
        >
          File gốc PDF
        </button>
      </div>

      <div className="ref-body">
        {activeTab === "chunk" ? (
          <div className="chunk-view">
            <div className="chunk-article-head">{doc.article}</div>
            {doc.isReal ? (
              <div className="chunk-text">
                {doc.quoteVerified &&
                doc.quoteStart >= 0 &&
                doc.quoteEnd > doc.quoteStart &&
                doc.quoteEnd <= doc.parentText.length ? (
                  <div className="clause real-parent-text">
                    {doc.parentText.slice(0, doc.quoteStart)}
                    <span ref={matchedRef} className="quote-outline-inline">
                      {doc.parentText.slice(doc.quoteStart, doc.quoteEnd)}
                    </span>
                    {doc.parentText.slice(doc.quoteEnd)}
                  </div>
                ) : (
                  <>
                    <div className="clause real-parent-text">{doc.parentText}</div>
                    {doc.quoteSnippet && (
                      <div ref={matchedRef} className="clause matched">
                        {doc.quoteSnippet}
                      </div>
                    )}
                  </>
                )}
              </div>
            ) : (
              <div className="chunk-text">
                {doc.clauses.map((c) => (
                  <div
                    key={c.id}
                    ref={c.matched ? matchedRef : null}
                    className={`clause ${c.matched ? "matched" : ""}`}
                  >
                    <strong>{c.label}</strong> {c.text}
                  </div>
                ))}
              </div>
            )}
            <div className="chunk-actions">
              <button
                type="button"
                className="btn-chunk-action primary"
                onClick={() => onTabChange("pdf")}
              >
                {doc.isReal
                  ? doc.pdfUrl
                    ? "Mở File gốc PDF →"
                    : "Xem thông tin nguồn gốc →"
                  : `Xem vị trí trong PDF gốc (Tr. ${doc.page}) →`}
              </button>
              <button type="button" className="btn-chunk-action" onClick={() => onCopyQuote(doc)}>
                Sao chép trích dẫn
              </button>
            </div>
          </div>
        ) : doc.isReal ? (
          <div className="pdf-view">
            {doc.pdfUrl ? (
              <>
                <div className="pdf-toolbar">
                  <div className="pdf-tool-grp">
                    <span>{doc.docCode || doc.docName}</span>
                  </div>
                  <div className="pdf-tool-grp">
                    <a
                      className="pdf-btn"
                      href={doc.pdfUrl}
                      target="_blank"
                      rel="noreferrer"
                      style={{ textDecoration: "none" }}
                    >
                      Mở tab mới
                    </a>
                    <a
                      className="pdf-btn"
                      href={doc.pdfUrl}
                      download
                      style={{ textDecoration: "none" }}
                    >
                      Tải
                    </a>
                  </div>
                </div>
                <iframe
                  className="real-pdf-frame"
                  src={doc.pdfUrl}
                  title={`PDF gốc ${doc.docName}`}
                />
              </>
            ) : (
              <div className="pdf-fallback-box">
                <p>Văn bản gốc này hiện chưa có bản xem trước PDF trực tiếp trong kho.</p>
                {doc.sourceUrl && (
                  <a
                    className="btn-chunk-action primary"
                    href={doc.sourceUrl}
                    target="_blank"
                    rel="noreferrer"
                    style={{ textDecoration: "none", display: "inline-block" }}
                  >
                    Mở trang nguồn văn bản gốc →
                  </a>
                )}
              </div>
            )}
          </div>
        ) : (
          <div className="pdf-view">
            <div className="pdf-toolbar">
              <div className="pdf-tool-grp">
                <button
                  type="button"
                  className="pdf-btn"
                  onClick={() => onNotify(`Chuyển tới trang ${Math.max(1, doc.page - 1)}`)}
                >
                  ◄
                </button>
                <span>
                  Tr. {doc.page} / {doc.totalPages}
                </span>
                <button
                  type="button"
                  className="pdf-btn"
                  onClick={() =>
                    onNotify(`Chuyển tới trang ${Math.min(doc.totalPages, doc.page + 1)}`)
                  }
                >
                  ►
                </button>
              </div>
              <div className="pdf-tool-grp">
                <button
                  type="button"
                  className="pdf-btn"
                  onClick={() => onZoomChange(Math.max(0.8, +(pdfZoom - 0.1).toFixed(2)))}
                >
                  −
                </button>
                <span>{Math.round(pdfZoom * 100)}%</span>
                <button
                  type="button"
                  className="pdf-btn"
                  onClick={() => onZoomChange(Math.min(1.4, +(pdfZoom + 0.1).toFixed(2)))}
                >
                  +
                </button>
                <button
                  type="button"
                  className="pdf-btn"
                  onClick={() => onNotify(`Tải tệp ${doc.docCode}.pdf (sẽ nối API thật sau)`)}
                >
                  Tải
                </button>
              </div>
            </div>
            <div className="pdf-well">
              <div className="pdf-page" style={{ transform: `scale(${pdfZoom})` }}>
                <div className="pdf-doc-header">
                  <strong>
                    {doc.issuedBy} — VĂN BẢN SỐ {doc.docCode}
                  </strong>
                  <span>{doc.docName.toUpperCase()}</span>
                </div>
                <p className="pdf-para" style={{ fontWeight: 700, color: "#0f2544" }}>
                  {doc.article}
                </p>
                {doc.clauses.map((c) =>
                  c.matched ? (
                    <div key={c.id} className="pdf-bbox">
                      <strong>{c.label}</strong> {c.text}
                    </div>
                  ) : (
                    <p key={c.id} className="pdf-para">
                      <strong>{c.label}</strong> {c.text}
                    </p>
                  )
                )}
                <div className="pdf-page-num">— {doc.page} —</div>
              </div>
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}
