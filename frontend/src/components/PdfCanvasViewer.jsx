import React, { useCallback, useEffect, useRef, useState } from "react";
import * as pdfjsLib from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { ChevronLeftIcon, ChevronRightIcon, ExternalLinkIcon } from "./Icons";

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

function PdfPageCanvas({ pdfDoc, pageNum, totalPages, baseSize, renderWidth, registerRef }) {
  const wrapperRef = useRef(null);
  const canvasRef = useRef(null);
  const [isVisible, setIsVisible] = useState(pageNum <= 2);
  const [rendered, setRendered] = useState(false);

  const aspectRatio = baseSize ? baseSize.height / baseSize.width : 1.414;
  const cssWidth = Math.max(180, Math.round(renderWidth));
  const cssHeight = Math.round(cssWidth * aspectRatio);

  useEffect(() => {
    registerRef(pageNum, wrapperRef.current);
    return () => registerRef(pageNum, null);
  }, [pageNum, registerRef]);

  useEffect(() => {
    const el = wrapperRef.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setIsVisible(true);
      return undefined;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setIsVisible(true);
        }
      },
      { rootMargin: "400px 0px", threshold: 0.01 }
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!isVisible || !pdfDoc || !canvasRef.current) return undefined;

    let cancelled = false;
    let renderTask = null;

    Promise.resolve()
      .then(() => pdfDoc.getPage(pageNum))
      .then((page) => {
        if (cancelled || !canvasRef.current || !page) return;
        const unitViewport = page.getViewport({ scale: 1 });
        const scale = cssWidth / unitViewport.width;
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const viewport = page.getViewport({ scale: scale * dpr });

        const canvas = canvasRef.current;
        const ctx = canvas.getContext("2d");
        if (!ctx) return;

        canvas.width = Math.floor(viewport.width);
        canvas.height = Math.floor(viewport.height);
        canvas.style.width = `${cssWidth}px`;
        canvas.style.height = `${cssHeight}px`;

        renderTask = page.render({
          canvasContext: ctx,
          viewport,
        });

        return renderTask.promise.then(() => {
          if (!cancelled) setRendered(true);
        });
      })
      .catch(() => {
        // Bỏ qua lỗi hủy render hoặc tài liệu đã đóng khi chuyển văn bản/zoom nhanh
      });

    return () => {
      cancelled = true;
      if (renderTask && typeof renderTask.cancel === "function") {
        try {
          renderTask.cancel();
        } catch {
          // Task đã kết thúc
        }
      }
    };
  }, [isVisible, pdfDoc, pageNum, cssWidth, cssHeight]);

  return (
    <div
      ref={wrapperRef}
      className="pdf-sheet"
      data-page-num={pageNum}
      style={{ width: `${cssWidth}px` }}
    >
      {!rendered && (
        <div
          className="pdf-sheet-placeholder"
          style={{ width: `${cssWidth}px`, height: `${cssHeight}px`, position: "absolute", top: 0, left: 0 }}
        >
          Trang {pageNum}…
        </div>
      )}
      <canvas
        ref={canvasRef}
        className="pdf-sheet-canvas"
        style={{ width: `${cssWidth}px`, height: `${cssHeight}px` }}
      />
      <div className="pdf-sheet-footer">
        Trang {pageNum} / {totalPages}
      </div>
    </div>
  );
}

export function PdfCanvasViewer({ pdfUrl, docName, docCode, zoom = 1, onZoomChange, sourceUrl }) {
  const viewportRef = useRef(null);
  const pageRefsMap = useRef(new Map());

  const [pdfDoc, setPdfDoc] = useState(null);
  const [totalPages, setTotalPages] = useState(0);
  const [currentPage, setCurrentPage] = useState(1);
  const [pageDraft, setPageDraft] = useState("1");
  const [baseSize, setBaseSize] = useState(null);
  const [containerWidth, setContainerWidth] = useState(380);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState("");

  const registerPageRef = useCallback((pageNum, el) => {
    if (el) {
      pageRefsMap.current.set(pageNum, el);
    } else {
      pageRefsMap.current.delete(pageNum);
    }
  }, []);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;

    const updateWidth = () => {
      const inner = Math.max(220, el.clientWidth - 28);
      setContainerWidth(inner);
    };
    updateWidth();

    const ro = new ResizeObserver(updateWidth);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    if (!pdfUrl) return undefined;

    let cancelled = false;
    let loadingTask = null;
    let loadedDoc = null;

    const safeDestroy = () => {
      try {
        if (loadedDoc && typeof loadedDoc.cleanup === "function") {
          Promise.resolve(loadedDoc.cleanup()).catch(() => {});
        }
      } catch {
        // Bỏ qua nếu đã dọn dẹp
      }
      try {
        if (loadingTask && typeof loadingTask.destroy === "function") {
          Promise.resolve(loadingTask.destroy()).catch(() => {});
        } else if (loadedDoc?.loadingTask && typeof loadedDoc.loadingTask.destroy === "function") {
          Promise.resolve(loadedDoc.loadingTask.destroy()).catch(() => {});
        }
      } catch {
        // Bỏ qua lỗi đóng worker PDF
      }
    };

    setLoading(true);
    setErrorMsg("");
    setPdfDoc(null);
    setTotalPages(0);
    setCurrentPage(1);
    setBaseSize(null);
    pageRefsMap.current.clear();

    try {
      loadingTask = pdfjsLib.getDocument({
        url: pdfUrl,
        wasmUrl: "/pdfjs/wasm/",
        cMapUrl: "/pdfjs/cmaps/",
        cMapPacked: true,
        standardFontDataUrl: "/pdfjs/standard_fonts/",
        iccUrl: "/pdfjs/iccs/",
      });
      loadingTask.promise
        .then(async (doc) => {
          loadedDoc = doc;
          if (cancelled) {
            safeDestroy();
            return;
          }
          const firstPage = await doc.getPage(1);
          const vp = firstPage.getViewport({ scale: 1 });
          if (cancelled) {
            safeDestroy();
            return;
          }
          setBaseSize({ width: vp.width, height: vp.height });
          setTotalPages(doc.numPages);
          setPdfDoc(doc);
          setLoading(false);
        })
        .catch((err) => {
          if (cancelled) return;
          setLoading(false);
          setErrorMsg(err?.message || "Không thể hiển thị trực tiếp tệp PDF này.");
        });
    } catch (err) {
      setLoading(false);
      setErrorMsg(err?.message || "Không thể hiển thị trực tiếp tệp PDF này.");
    }

    return () => {
      cancelled = true;
      safeDestroy();
    };
  }, [pdfUrl]);

  useEffect(() => {
    const scroller = viewportRef.current;
    if (!scroller || totalPages <= 0) return undefined;

    const handleScroll = () => {
      const scrollerRect = scroller.getBoundingClientRect();
      const pivotY = scrollerRect.top + scrollerRect.height * 0.35;
      let bestPage = 1;
      let bestDist = Infinity;

      pageRefsMap.current.forEach((el, pNum) => {
        const rect = el.getBoundingClientRect();
        const center = (rect.top + rect.bottom) / 2;
        const dist = Math.abs(center - pivotY);
        if (dist < bestDist) {
          bestDist = dist;
          bestPage = pNum;
        }
      });

      setCurrentPage(bestPage);
    };

    scroller.addEventListener("scroll", handleScroll, { passive: true });
    return () => scroller.removeEventListener("scroll", handleScroll);
  }, [totalPages]);

  useEffect(() => {
    setPageDraft(String(currentPage));
  }, [currentPage]);

  const jumpToPage = (targetPage) => {
    if (!totalPages) return;
    const clamped = Math.max(1, Math.min(totalPages, targetPage));
    setCurrentPage(clamped);
    setPageDraft(String(clamped));
    const el = pageRefsMap.current.get(clamped);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  const commitPageDraft = () => {
    const parsed = parseInt(pageDraft, 10);
    if (Number.isFinite(parsed) && totalPages > 0) {
      jumpToPage(parsed);
    } else {
      setPageDraft(String(currentPage));
    }
  };

  const renderWidth = containerWidth * Math.max(0.75, Math.min(1.75, zoom));
  const zoomPct = Math.round(zoom * 100);

  return (
    <>
      <div className="pdf-toolbar" aria-label="Điều khiển trang và thu phóng PDF">
        <div className="pdf-ctrl-pill">
          <button
            type="button"
            className="pdf-icon-btn"
            disabled={!totalPages || currentPage <= 1}
            onClick={() => jumpToPage(currentPage - 1)}
            title="Trang trước"
            aria-label="Trang trước"
          >
            <ChevronLeftIcon size={14} />
          </button>

          {totalPages > 0 ? (
            <div className="pdf-page-jump" title={docCode || docName}>
              <span className="pdf-page-lbl">Trang</span>
              <input
                type="text"
                inputMode="numeric"
                className="pdf-page-input"
                value={pageDraft}
                aria-label="Nhập số trang cần chuyển đến"
                onChange={(e) => setPageDraft(e.target.value.replace(/\D/g, ""))}
                onBlur={commitPageDraft}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.currentTarget.blur();
                  } else if (e.key === "Escape") {
                    setPageDraft(String(currentPage));
                    e.currentTarget.blur();
                  }
                }}
              />
              <span className="pdf-page-total">/ {totalPages}</span>
            </div>
          ) : (
            <span className="pdf-page-loading">Đang tải…</span>
          )}

          <button
            type="button"
            className="pdf-icon-btn"
            disabled={!totalPages || currentPage >= totalPages}
            onClick={() => jumpToPage(currentPage + 1)}
            title="Trang sau"
            aria-label="Trang sau"
          >
            <ChevronRightIcon size={14} />
          </button>
        </div>

        <div className="pdf-ctrl-pill">
          <button
            type="button"
            className="pdf-icon-btn"
            disabled={zoom <= 0.75}
            onClick={() => onZoomChange(Math.max(0.75, +(zoom - 0.15).toFixed(2)))}
            title="Thu nhỏ"
            aria-label="Thu nhỏ"
          >
            −
          </button>
          <button
            type="button"
            className="pdf-zoom-reset"
            onClick={() => onZoomChange(1)}
            title="Đặt lại vừa khung (100%)"
          >
            {zoomPct}%
          </button>
          <button
            type="button"
            className="pdf-icon-btn"
            disabled={zoom >= 1.75}
            onClick={() => onZoomChange(Math.min(1.75, +(zoom + 0.15).toFixed(2)))}
            title="Phóng to"
            aria-label="Phóng to"
          >
            +
          </button>
        </div>
      </div>

      <div ref={viewportRef} className="pdf-canvas-viewport">
        {loading ? (
          <div className="pdf-loading-state">
            <span>Đang tải văn bản PDF gốc…</span>
            <div className="pdf-loading-sheet">
              <div className="skeleton-line" style={{ width: "58%", margin: "0 auto" }} />
              <div className="skeleton-line" style={{ width: "92%" }} />
              <div className="skeleton-line" style={{ width: "86%" }} />
              <div className="skeleton-line" style={{ width: "95%" }} />
              <div className="skeleton-line" style={{ width: "74%" }} />
            </div>
          </div>
        ) : errorMsg ? (
          <div className="pdf-fallback-box">
            <p>Không thể dựng trước tệp PDF này: {errorMsg}</p>
            <div className="chunk-actions-row">
              <a className="btn-chunk-action primary" href={pdfUrl} target="_blank" rel="noreferrer">
                Mở tab mới
              </a>
              <a className="btn-chunk-action" href={pdfUrl} download>
                Tải PDF
              </a>
              {sourceUrl && (
                <a className="btn-chunk-action" href={sourceUrl} target="_blank" rel="noreferrer">
                  <ExternalLinkIcon size={13} />
                  <span>Nguồn gốc</span>
                </a>
              )}
            </div>
          </div>
        ) : (
          <div className="pdf-pages-stack">
            {Array.from({ length: totalPages }, (_, idx) => (
              <PdfPageCanvas
                key={`${pdfUrl}-${idx + 1}`}
                pdfDoc={pdfDoc}
                pageNum={idx + 1}
                totalPages={totalPages}
                baseSize={baseSize}
                renderWidth={renderWidth}
                registerRef={registerPageRef}
              />
            ))}
          </div>
        )}
      </div>
    </>
  );
}
