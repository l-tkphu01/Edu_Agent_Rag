import React, { useEffect, useRef } from "react";
import { CloseIcon, ExpandIcon, ExternalLinkIcon, NotebookCiteIcon } from "./Icons";
import { LegalMarkdownView } from "./LegalMarkdownView";
import { PdfCanvasViewer } from "./PdfCanvasViewer";

function formatDocTitle(docName, docCode) {
  const name = String(docName || "").trim();
  const code = String(docCode || "").trim();
  if (!code) return name;
  if (name.toLowerCase().includes(code.toLowerCase())) return name;
  return `${name} (${code})`;
}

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
}) {
  const refBodyRef = useRef(null);

  useEffect(() => {
    if (open && refBodyRef.current) {
      refBodyRef.current.scrollTop = 0;
    }
  }, [open, activeTab, doc?.id]);

  return (
    <aside className="ref-panel" aria-label="Khung đối chiếu đoạn gốc luật và PDF">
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
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
              <path
                d="M7 8.5L3.5 12L7 15.5M17 8.5L20.5 12L17 15.5"
                stroke="currentColor"
                strokeWidth="2.1"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <path d="M10.5 7V17M13.5 7V17" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
            </svg>
          </span>
        </div>
      )}

      <div className="ref-head">
        <div className="ref-head-title">
          <NotebookCiteIcon size={16} />
          <span>Đối chiếu văn bản gốc</span>
        </div>
        <div className="ref-head-actions">
          <button
            type="button"
            className="icon-btn"
            onClick={onToggleWide}
            title={wide ? "Thu gọn khung" : "Mở rộng khung (tối đa 50%)"}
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

      {!doc ? (
        <div className="ref-empty">
          <div className="ref-empty-icon">
            <NotebookCiteIcon size={24} />
          </div>
          <h3>Chưa chọn trích dẫn</h3>
          <p>
            Đặt câu hỏi và bấm vào bất kỳ thẻ trích dẫn điều luật nào để đối chiếu nguyên văn đoạn
            gốc cùng tệp PDF chính thức.
          </p>
        </div>
      ) : (
        <>
          <div className="ref-loc">
            <div className="ref-doc-title">
              {formatDocTitle(doc.docName, doc.docCode)}
            </div>
            <div className="ref-crumb">
              <strong>{doc.locationTag || doc.article}</strong>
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
              Trích dẫn
            </button>
            <button
              type="button"
              className={`ref-tab ${activeTab === "pdf" ? "active" : ""}`}
              role="tab"
              aria-selected={activeTab === "pdf"}
              onClick={() => onTabChange("pdf")}
            >
              Văn bản gốc PDF
            </button>
          </div>

          <div className="ref-body" ref={refBodyRef}>
            {activeTab === "chunk" ? (
              <div className="chunk-view">
                {!/^\s*(#{1,6}\s+|Điều\s+\d)/i.test(doc.parentText || "") && (
                  <div className="chunk-article-head">{doc.article}</div>
                )}
                <div className="chunk-text">
                  <div className="clause real-parent-text">
                    <LegalMarkdownView text={doc.parentText} />
                  </div>
                </div>

                <div className="chunk-actions">
                  <button
                    type="button"
                    className="btn-chunk-action primary"
                    onClick={() => onTabChange("pdf")}
                  >
                    {doc.pdfUrl ? "Mở Văn bản gốc PDF" : "Xem thông tin nguồn gốc"}
                  </button>
                  {doc.sourceUrl && (
                    <div className="chunk-actions-row">
                      <a
                        className="btn-chunk-action chunk-ref-link"
                        href={doc.sourceUrl}
                        target="_blank"
                        rel="noreferrer"
                      >
                        <ExternalLinkIcon size={13} />
                        <span>Tài liệu tham khảo</span>
                      </a>
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <div className="pdf-view">
                {doc.pdfUrl ? (
                  <PdfCanvasViewer
                    pdfUrl={doc.pdfUrl}
                    docName={doc.docName}
                    docCode={doc.docCode}
                    zoom={pdfZoom}
                    onZoomChange={onZoomChange}
                    sourceUrl={doc.sourceUrl}
                  />
                ) : (
                  <div className="pdf-fallback-box">
                    <p>
                      Văn bản gốc này hiện chưa có bản xem trước PDF trực tiếp trong kho (có thể ở
                      định dạng .doc/.docx/.rtf).
                    </p>
                    {doc.sourceUrl && (
                      <a
                        className="btn-chunk-action primary"
                        href={doc.sourceUrl}
                        target="_blank"
                        rel="noreferrer"
                      >
                        <ExternalLinkIcon size={13} />
                        <span>Tài liệu tham khảo</span>
                      </a>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </>
      )}
    </aside>
  );
}
