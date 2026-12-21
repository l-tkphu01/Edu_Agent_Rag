import React, { useEffect, useRef, useState } from "react";
import { NotebookCiteIcon } from "./Icons";

function shortDomainName(domain) {
  const clean = String(domain || "").toLowerCase().replace(/^www\./, "");
  if (clean.endsWith("thuvienphapluat.vn")) return "thuvienphapluat";
  if (clean.endsWith("luatvietnam.vn")) return "luatvietnam";
  if (clean.endsWith("congbao.chinhphu.vn")) return "congbao";
  if (clean.endsWith("moj.gov.vn")) return "moj.gov";
  if (clean.endsWith("vbpl.vn")) return "vbpl";
  return clean.split(".")[0] || clean;
}

function normalizeStr(s) {
  return String(s || "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

function renderBoldText(text) {
  const str = String(text || "");
  const parts = str.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((seg, idx) => {
    if (seg.startsWith("**") && seg.endsWith("**") && seg.length > 4) {
      return <strong key={idx}>{seg.slice(2, -2)}</strong>;
    }
    return <React.Fragment key={idx}>{seg}</React.Fragment>;
  });
}

/**
 * Thẻ pill trích dẫn kiểu Perplexity đặt ngay sau dấu chấm cuối câu,
 * kèm hộp preview khi rê chuột (hover) hiển thị tiêu đề + đoạn trích dẫn gốc.
 */
export function InlineCitationPill({ items = [], onOpenLawCite }) {
  const [open, setOpen] = useState(false);
  const [alignRight, setAlignRight] = useState(false);
  const [openUp, setOpenUp] = useState(false);
  const wrapRef = useRef(null);
  const closeTimerRef = useRef(null);

  useEffect(() => {
    return () => clearTimeout(closeTimerRef.current);
  }, []);

  if (!items.length) return null;

  const primary = items[0];

  const handleEnter = () => {
    clearTimeout(closeTimerRef.current);
    if (wrapRef.current) {
      const rect = wrapRef.current.getBoundingClientRect();
      setAlignRight(window.innerWidth - rect.left < 340);
      setOpenUp(window.innerHeight - rect.bottom < 220);
    }
    setOpen(true);
  };

  const handleLeave = () => {
    closeTimerRef.current = setTimeout(() => setOpen(false), 160);
  };

  const handlePrimaryClick = (e) => {
    e.stopPropagation();
    if (primary.kind === "web" && primary.url) {
      window.open(primary.url, "_blank", "noopener,noreferrer");
    } else if (primary.kind === "law" && onOpenLawCite && primary.citeKey) {
      onOpenLawCite(primary.citeKey);
    }
  };

  return (
    <span
      ref={wrapRef}
      className="pplx-cite-wrap"
      onMouseEnter={handleEnter}
      onMouseLeave={handleLeave}
    >
      <button
        type="button"
        className="pplx-cite-pill tone-law"
        onClick={handlePrimaryClick}
        aria-label={`Xem nguồn trích dẫn (${items.length} nguồn)`}
      >
        <NotebookCiteIcon size={13} />
        <span className="pplx-pill-label">Xem nguồn trích dẫn</span>
      </button>

      {open && (
        <div
          className={`pplx-popover ${alignRight ? "align-right" : ""} ${openUp ? "open-up" : ""}`}
          role="tooltip"
          onMouseEnter={handleEnter}
          onMouseLeave={handleLeave}
        >
          {items.map((it, idx) => (
            <button
              key={`${it.key || idx}`}
              type="button"
              className="pplx-popover-item"
              onClick={(e) => {
                e.stopPropagation();
                setOpen(false);
                if (it.kind === "web" && it.url) {
                  window.open(it.url, "_blank", "noopener,noreferrer");
                } else if (it.kind === "law" && onOpenLawCite && it.citeKey) {
                  onOpenLawCite(it.citeKey);
                }
              }}
            >
              <div className="pplx-pop-head">
                <NotebookCiteIcon size={13} />
                <span className="pplx-pop-source">{it.sourceHeader}</span>
              </div>
              <div className="pplx-pop-title">{it.title}</div>
              {it.snippet && <div className="pplx-pop-snippet">{it.snippet}</div>}
              {it.meta && <div className="pplx-pop-meta">{it.meta}</div>}
            </button>
          ))}
        </div>
      )}
    </span>
  );
}

const UPPER_VI =
  "A-ZÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴĐ";
const LEGAL_TRANSITION_RE =
  /^(?:\*{1,2})?(?:Tuy nhiên|Ngoài ra|Bên cạnh đó|Đồng thời|Cụ thể|Lưu ý|Theo\s|Về\s|Đối với\s|Trường hợp\s|Quy định\s|Mức\s|Thời hạn\s|Thủ tục\s|Cơ sở\s)/i;
const INLINE_POINT_SPLIT_RE = new RegExp(
  `([:;])\\s+(?=[a-zđ]\\)\\s+[${UPPER_VI}])`,
  "g"
);

/**
 * Tách 1 dòng văn bản thành các câu (tránh tách sai ở chữ viết tắt số hiệu kiểu 19/2026 hay Điều 85.).
 */
export function splitSentences(line) {
  const s = String(line || "").trim();
  if (!s) return [];
  const out = [];
  let start = 0;
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (ch !== "." && ch !== "!" && ch !== "?") continue;
    const prefix = s.slice(start, i).trim();
    const prev = s.slice(Math.max(0, i - 8), i);
    // Không tách ngay sau số thứ tự đầu dòng (VD: "1. ", "**1. ") hoặc mở đầu Điều/Khoản/Mục
    if (/^(?:\*{1,2})?\d{1,2}$/.test(prefix)) continue;
    if (/^(?:\*{1,2})?(?:Điều|Khoản|Mục|Chương|Phần)\s+\d+[a-zđ]?$/i.test(prefix)) continue;
    if (/(?:^|\s)(?:TT|NĐ|QĐ|CV|Đ|K|TP|PGS|TS|ThS|GS|KS|BS|CN|STT|VD|UBND|HĐND|BGDĐT|QH)$/i.test(prev)) {
      continue;
    }
    let end = i + 1;
    // Gộp dấu ngoặc/ngoặc kép đóng ngay sau dấu kết câu (VD: `."`, `.”`, `.)`)
    while (end < s.length && /[”"»)\*]/.test(s[end])) {
      end += 1;
    }
    const next = s[end];
    if (next === " " || next === "\t" || next === undefined || next === "[") {
      // Nếu ngay sau dấu chấm có nhóm mốc [1][2] thì gom chung vào cùng 1 câu
      const tail = s.slice(end);
      const markerMatch = tail.match(/^(\s*\[\d{1,2}\])+/);
      if (markerMatch) {
        end += markerMatch[0].length;
      }
      const chunk = s.slice(start, end).trim();
      if (chunk) out.push(chunk);
      start = end;
      i = end - 1;
    }
  }
  const rest = s.slice(start).trim();
  if (rest) out.push(rest);
  return out;
}

/**
 * Tính điểm khớp giữa 1 câu trả lời và 1 citation luật để tự gắn pill ngay sau dấu chấm.
 */
function scoreLawCitation(sentence, cite) {
  const sn = normalizeStr(sentence);
  let score = 0;
  const article = normalizeStr(cite.article);
  const clause = normalizeStr(cite.clause);
  const point = normalizeStr(cite.point);
  const docCode = normalizeStr(cite.doc_code);

  if (article && sn.includes(article)) score += 5;
  if (clause && sn.includes(clause)) score += 3;
  if (point && sn.includes(point)) score += 2;
  if (docCode && sn.includes(docCode)) score += 4;

  // Đối chiếu cụm từ đặc trưng từ quote_snippet (>= 4 từ trùng)
  const quoteWords = normalizeStr(cite.quote_snippet)
    .replace(/[.,;:!?()"“”‘’]/g, " ")
    .split(" ")
    .filter((w) => w.length >= 4);
  if (quoteWords.length > 0) {
    const uniqueWords = [...new Set(quoteWords)];
    let hit = 0;
    uniqueWords.forEach((w) => {
      if (sn.includes(w)) hit += 1;
    });
    if (hit >= 4) score += 3;
    else if (hit >= 3 && sn.length < 180) score += 2;
  }
  return score;
}

function buildLawPillItem(cite, docMap, citeKeyFn) {
  const key = citeKeyFn ? citeKeyFn(cite) : cite.chunk_id;
  const doc = docMap ? docMap[key] : null;
  const shortLabel =
    doc?.shortLabel ||
    cite.short_label ||
    [cite.article?.replace(/^Điều\s*/i, "Đ."), cite.clause?.replace(/^Khoản\s*/i, "K.")]
      .filter(Boolean)
      .join(" ") ||
    cite.doc_code ||
    "Nguồn luật";
  return {
    kind: "law",
    key,
    citeKey: key,
    label: shortLabel,
    sourceHeader: cite.doc_code || doc?.docCode || "Văn bản pháp luật",
    badge: "Kho luật",
    badgeTone: "law",
    title: doc?.locationTag || cite.law_clause_title || [cite.article, cite.clause, cite.point].filter(Boolean).join(" "),
    snippet: cite.quote_snippet || doc?.quoteSnippet || "",
    meta: cite.law_name || doc?.docName || "",
  };
}

const DOMAIN_FALLBACK_TITLE = {
  "moj.gov.vn": "Cổng thông tin văn bản pháp luật — Bộ Tư pháp",
  "vbpl.vn": "Cơ sở dữ liệu quốc gia về văn bản pháp luật",
  "congbao.chinhphu.vn": "Công báo Chính phủ",
  "thuvienphapluat.vn": "Thư viện Pháp luật",
  "luatvietnam.vn": "Luật Việt Nam",
};

const MOJIBAKE_REPAIRS = [
  [/Gi\uFFFD+o/g, "Giáo"],
  [/gi\uFFFD+o/g, "giáo"],
  [/Đ\uFFFD+o/g, "Đào"],
  [/đ\uFFFD+o/g, "đào"],
  [/T\uFFFD+o/g, "Tạo"],
  [/t\uFFFD+o/g, "tạo"],
  [/(^|\s)V\uFFFD+(?=\s|$)/g, "$1Và"],
  [/(^|\s)v\uFFFD+(?=\s|$)/g, "$1và"],
  [/B\uFFFD+(?=\s+Giáo|\s+Tư)/g, "Bộ"],
  [/Lu\uFFFD+t/g, "Luật"],
  [/lu\uFFFD+t/g, "luật"],
  [/Ngh\uFFFD+\s+đ\uFFFD+nh/gi, "Nghị định"],
  [/Ngh\uFFFD+\s+quy\uFFFD+t/gi, "Nghị quyết"],
  [/Th\uFFFD+ng\s+t\uFFFD+/gi, "Thông tư"],
  [/Quy\uFFFD+t\s+đ\uFFFD+nh/gi, "Quyết định"],
  [/C\uFFFD+ng\s+b\uFFFD+o/gi, "Công báo"],
  [/Ch\uFFFD+nh\s+ph\uFFFD+/gi, "Chính phủ"],
  [/V\uFFFD+n\s+b\uFFFD+n/gi, "Văn bản"],
  [/ph\uFFFD+p\s+lu\uFFFD+t/gi, "pháp luật"],
  [/T\uFFFD+\s+ph\uFFFD+p/gi, "Tư pháp"],
  [/h\uFFFD+c\s+ph\uFFFD+/gi, "học phí"],
  [/H\uFFFD+c\s+ph\uFFFD+/g, "Học phí"],
  [/gi\uFFFD+o\s+vi\uFFFD+n/gi, "giáo viên"],
  [/sinh\s+vi\uFFFD+n/gi, "sinh viên"],
  [/tr\uFFFD+ng/gi, "trường"],
  [/ph\uFFFD+\s+th\uFFFD+ng/gi, "phổ thông"],
  [/đ\uFFFD+i\s+h\uFFFD+c/gi, "đại học"],
  [/mi\uFFFD+n/gi, "miễn"],
  [/gi\uFFFD+m/gi, "giảm"],
  [/h\uFFFD+\s+tr\uFFFD+/gi, "hỗ trợ"],
  [/qu\uFFFD+c\s+gia/gi, "quốc gia"],
  [/M\uFFFD+c\s+l\uFFFD+c/gi, "Mục lục"],
];

export function sanitizeWebText(raw, domain = "", isTitle = false) {
  let text = String(raw || "").normalize("NFC").replace(/\s+/g, " ").trim();
  if (!text) return "";
  if (text.includes("\uFFFD")) {
    for (const [pattern, replacement] of MOJIBAKE_REPAIRS) {
      text = text.replace(pattern, replacement);
    }
  }
  if (text.includes("\uFFFD")) {
    if (isTitle) {
      const cleanDomain = String(domain || "").toLowerCase().replace(/^www\./, "");
      const matchedFallback = Object.entries(DOMAIN_FALLBACK_TITLE).find(([key]) =>
        cleanDomain.endsWith(key)
      )?.[1];
      return matchedFallback || `Văn bản pháp luật (${cleanDomain || "nguồn web"})`;
    }
    text = text.replace(/\uFFFD+/g, "").replace(/\s{2,}/g, " ").trim();
  }
  return text;
}

function buildWebPillItem(src, idx) {
  const isOfficial = src.source_tier === "official";
  const cleanTitle = sanitizeWebText(src.title, src.domain, true);
  const cleanSnippet = sanitizeWebText(src.snippet, src.domain, false);
  return {
    kind: "web",
    key: `${src.url}-${idx}`,
    url: src.url,
    sourceTier: isOfficial ? "official" : "reference",
    label: shortDomainName(src.domain),
    sourceHeader: src.domain,
    badge: isOfficial ? "Chính thống" : "Tham khảo · đối chiếu vbpl.vn",
    badgeTone: isOfficial ? "official" : "reference",
    title: cleanTitle,
    snippet: cleanSnippet,
    meta: src.date ? `Cập nhật: ${src.date}` : "",
  };
}

function WebSourceChip({ item }) {
  const [open, setOpen] = useState(false);
  const [alignRight, setAlignRight] = useState(false);
  const [openUp, setOpenUp] = useState(false);
  const wrapRef = useRef(null);
  const closeTimerRef = useRef(null);

  useEffect(() => () => clearTimeout(closeTimerRef.current), []);

  const handleEnter = () => {
    clearTimeout(closeTimerRef.current);
    if (wrapRef.current) {
      const rect = wrapRef.current.getBoundingClientRect();
      setAlignRight(window.innerWidth - rect.left < 340);
      setOpenUp(window.innerHeight - rect.bottom < 220);
    }
    setOpen(true);
  };

  const handleLeave = () => {
    closeTimerRef.current = setTimeout(() => setOpen(false), 160);
  };

  const compactTitle = String(item.title || "").trim();

  return (
    <span
      ref={wrapRef}
      className="web-chip-wrap"
      onMouseEnter={handleEnter}
      onMouseLeave={handleLeave}
    >
      <a
        href={item.url}
        target="_blank"
        rel="noopener noreferrer"
        className="source-card-btn web-chip"
      >
        <NotebookCiteIcon size={14} className="web-chip-icon" />
        <span className="web-chip-text">
          <span className="web-chip-domain">{item.label}</span>
          {compactTitle && <span className="web-chip-sep"> · </span>}
          {compactTitle && <span className="web-chip-title">{compactTitle}</span>}
        </span>
      </a>

      {open && (
        <div
          className={`pplx-popover ${alignRight ? "align-right" : ""} ${openUp ? "open-up" : ""}`}
          role="tooltip"
          onMouseEnter={handleEnter}
          onMouseLeave={handleLeave}
        >
          <a
            href={item.url}
            target="_blank"
            rel="noopener noreferrer"
            className="pplx-popover-item web-pop-link"
          >
            <div className="pplx-pop-head">
              <NotebookCiteIcon size={13} />
              <span className="pplx-pop-source">{item.sourceHeader}</span>
            </div>
            <div className="pplx-pop-title">{item.title || item.sourceHeader}</div>
            {item.snippet && <div className="pplx-pop-snippet">{item.snippet}</div>}
            {item.meta && <div className="pplx-pop-meta">{item.meta}</div>}
          </a>
        </div>
      )}
    </span>
  );
}

/**
 * Dải nguồn trích dẫn Internet gọn cân xứng đồng nhất với `Nguồn trích dẫn` Kho luật ở trên:
 * - Khử trùng URL, ưu tiên nguồn Chính thống lên trước
 * - Lưới 2 cột đều nhau, đồng nhất màu xanh teal + icon sách khi thường và khi hover
 * - Mặc định hiển thị 4 thẻ (2 hàng × 2 cột cân xứng) + nút `Xem thêm (+N)` / `Thu gọn` trên hàng tiêu đề
 */
export function WebSourceStrip({ sources = [], initialLimit = 4 }) {
  const [expanded, setExpanded] = useState(false);

  const seen = new Set();
  const deduped = [];
  (sources || []).forEach((src, idx) => {
    const key = String(src?.url || "").trim().toLowerCase();
    if (!key || seen.has(key)) return;
    seen.add(key);
    deduped.push(buildWebPillItem(src, idx));
  });

  if (!deduped.length) return null;

  deduped.sort((a, b) => {
    const rankA = a.sourceTier === "official" ? 0 : 1;
    const rankB = b.sourceTier === "official" ? 0 : 1;
    return rankA - rankB;
  });

  const visibleItems = expanded ? deduped : deduped.slice(0, initialLimit);
  const hiddenCount = Math.max(0, deduped.length - initialLimit);

  return (
    <div className="web-source-block">
      <div className="web-source-head">
        <span className="source-strip-lbl">Nguồn trích dẫn</span>
        {hiddenCount > 0 && (
          <button
            type="button"
            className="source-more-btn"
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded ? "Thu gọn" : `Xem thêm (+${hiddenCount})`}
          </button>
        )}
      </div>
      <div className="web-source-grid">
        {visibleItems.map((item) => (
          <WebSourceChip key={item.key} item={item} />
        ))}
      </div>
    </div>
  );
}

function renderWebTokens(text, webSources, keyPrefix) {
  const tokens = String(text).split(/((?:\s*\[\d{1,2}\])+)/g);
  return tokens.map((tok, idx) => {
    const m = tok.match(/\[\d{1,2}\]/g);
    if (m) {
      const uniqNums = [...new Set(m.map((x) => parseInt(x.slice(1, -1), 10)))];
      const pillItems = uniqNums
        .filter((n) => n >= 1 && n <= webSources.length)
        .map((n) => buildWebPillItem(webSources[n - 1], n));
      if (!pillItems.length) return null;
      return <InlineCitationPill key={`${keyPrefix}-w-${idx}`} items={pillItems} />;
    }
    return <React.Fragment key={`${keyPrefix}-t-${idx}`}>{renderBoldText(tok)}</React.Fragment>;
  });
}

function annotateSentences({ line, webSources, lawCitations, docMap, getCitationKey }) {
  const hasWeb = Array.isArray(webSources) && webSources.length > 0;
  const hasLaw = Array.isArray(lawCitations) && lawCitations.length > 0;
  const sentences = splitSentences(line);
  if (!sentences.length) return [];

  return sentences.map((sent, sIdx) => {
    if (hasWeb && /\[\d{1,2}\]/.test(sent)) {
      return { text: sent, mode: "web", pillItems: [], hasPill: true };
    }
    if (hasLaw) {
      const scored = lawCitations
        .map((c) => ({ c, score: scoreLawCitation(sent, c) }))
        .filter((x) => x.score >= 3)
        .sort((a, b) => b.score - a.score);

      let chosen = scored.map((x) => x.c);
      if (
        !chosen.length &&
        lawCitations.length === 1 &&
        sIdx === sentences.length - 1 &&
        !/chưa tìm thấy|không có quy định/i.test(sent)
      ) {
        chosen = [lawCitations[0]];
      }
      const seenKeys = new Set();
      const pillItems = [];
      chosen.forEach((c) => {
        const item = buildLawPillItem(c, docMap, getCitationKey);
        if (!seenKeys.has(item.key)) {
          seenKeys.add(item.key);
          pillItems.push(item);
        }
      });
      return { text: sent, mode: "law", pillItems, hasPill: pillItems.length > 0 };
    }
    return { text: sent, mode: "plain", pillItems: [], hasPill: false };
  });
}

/**
 * Gom câu đã gắn trích dẫn thành các đoạn nhỏ dễ đọc:
 * - Luôn xuống đoạn mới sau câu có pill trích dẫn (tránh chữ câu sau dính sát pill câu trước).
 * - Tách riêng các câu pháp lý dài (>= 90 ký tự) hoặc câu mở ý mới ("Tuy nhiên", "Ngoài ra", "Quy định...", ...).
 */
export function groupSentencesIntoParagraphs(annotatedSentences) {
  const groups = [];
  let curr = [];
  let currLen = 0;

  for (let i = 0; i < annotatedSentences.length; i += 1) {
    const item = annotatedSentences[i];
    if (curr.length > 0) {
      const prev = curr[curr.length - 1];
      const isTinyLeadIn = curr.length === 1 && prev.text.length <= 24 && !prev.hasPill;
      const shouldBreak =
        !isTinyLeadIn &&
        (prev.hasPill ||
          prev.text.length >= 90 ||
          item.text.length >= 90 ||
          currLen + item.text.length >= 165 ||
          LEGAL_TRANSITION_RE.test(item.text));
      if (shouldBreak) {
        groups.push(curr);
        curr = [];
        currLen = 0;
      }
    }
    curr.push(item);
    currLen += item.text.length;
  }
  if (curr.length > 0) groups.push(curr);
  return groups;
}

function renderAnnotatedGroup(group, { webSources, onOpenCite, keyPrefix }) {
  return group.map((item, idx) => (
    <React.Fragment key={`${keyPrefix}-s-${idx}`}>
      {idx > 0 ? " " : ""}
      {item.mode === "web" ? (
        renderWebTokens(item.text, webSources, `${keyPrefix}-s-${idx}`)
      ) : (
        <>
          {renderBoldText(item.text)}
          {item.pillItems.length > 0 && (
            <InlineCitationPill items={item.pillItems} onOpenLawCite={onOpenCite} />
          )}
        </>
      )}
    </React.Fragment>
  ));
}

function expandRawLines(rawText) {
  const rawLines = String(rawText || "")
    .split(/\n+/)
    .map((l) => l.trim())
    .filter(Boolean);

  const out = [];
  rawLines.forEach((line) => {
    // Nếu 1 dòng ghép nhiều điểm liệt kê kiểu "...như sau: a) ...; b) ..." thì tách từng dòng gọn gàng
    const splitPoints = line.replace(INLINE_POINT_SPLIT_RE, "$1\n");
    if (splitPoints.includes("\n")) {
      splitPoints
        .split("\n")
        .map((s) => s.trim())
        .filter(Boolean)
        .forEach((part) => out.push(part));
    } else {
      out.push(line);
    }
  });
  return out;
}

/**
 * Hiển thị câu trả lời gồm nhiều đoạn/danh sách ngắt câu rõ ràng,
 * kèm pill trích dẫn inline kiểu Perplexity sau mỗi ý có căn cứ.
 */
export function PerplexityRichText({
  text,
  webSources = [],
  lawCitations = [],
  docMap = {},
  getCitationKey = null,
  onOpenCite = null,
}) {
  const lines = expandRawLines(text);
  if (!lines.length) return null;

  const blocks = [];
  let listType = null;
  let listItems = [];

  const flushList = () => {
    if (listItems.length) {
      blocks.push({ type: listType, items: listItems });
      listType = null;
      listItems = [];
    }
  };

  lines.forEach((line) => {
    const headMatch = /^#{1,6}\s+(.+)$/.exec(line);
    if (headMatch) {
      flushList();
      blocks.push({ type: "heading", text: headMatch[1].trim() });
      return;
    }

    if (/^[-•*–]\s+/.test(line)) {
      if (listType !== "ul") flushList();
      listType = "ul";
      listItems.push({ text: line.replace(/^[-•*–]\s+/, "") });
      return;
    }

    const numMatch = /^(\d{1,2})\.\s+(.+)$/.exec(line);
    if (numMatch) {
      if (listType !== "ol") flushList();
      listType = "ol";
      listItems.push({ marker: `${numMatch[1]}.`, text: numMatch[2] });
      return;
    }

    const ptMatch = /^([a-zđ]\))\s+(.+)$/i.exec(line);
    if (ptMatch) {
      if (listType !== "points") flushList();
      listType = "points";
      listItems.push({ marker: ptMatch[1], text: ptMatch[2] });
      return;
    }

    flushList();
    blocks.push({ type: "p", text: line });
  });
  flushList();

  return blocks.map((b, idx) => {
    if (b.type === "heading") {
      return (
        <h4 key={idx} className="ai-subhead">
          {renderBoldText(b.text)}
        </h4>
      );
    }

    if (b.type === "ul") {
      return (
        <ul key={idx} className="ai-ul">
          {b.items.map((item, i) => {
            const annotated = annotateSentences({
              line: item.text,
              webSources,
              lawCitations,
              docMap,
              getCitationKey,
            });
            const groups = groupSentencesIntoParagraphs(annotated);
            return (
              <li key={i}>
                {groups.map((grp, gIdx) => (
                  <span key={gIdx} className={gIdx > 0 ? "ai-li-cont" : undefined}>
                    {renderAnnotatedGroup(grp, {
                      webSources,
                      onOpenCite,
                      keyPrefix: `ul-${idx}-${i}-${gIdx}`,
                    })}
                  </span>
                ))}
              </li>
            );
          })}
        </ul>
      );
    }

    if (b.type === "ol" || b.type === "points") {
      return (
        <div key={idx} className="ai-struct-list">
          {b.items.map((item, i) => {
            const annotated = annotateSentences({
              line: item.text,
              webSources,
              lawCitations,
              docMap,
              getCitationKey,
            });
            const groups = groupSentencesIntoParagraphs(annotated);
            return (
              <div key={i} className="ai-struct-item">
                <span className="ai-struct-marker">{item.marker}</span>
                <div className="ai-struct-body">
                  {groups.map((grp, gIdx) => (
                    <p key={gIdx}>
                      {renderAnnotatedGroup(grp, {
                        webSources,
                        onOpenCite,
                        keyPrefix: `st-${idx}-${i}-${gIdx}`,
                      })}
                    </p>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      );
    }

    const annotated = annotateSentences({
      line: b.text,
      webSources,
      lawCitations,
      docMap,
      getCitationKey,
    });
    const groups = groupSentencesIntoParagraphs(annotated);
    return (
      <React.Fragment key={idx}>
        {groups.map((grp, gIdx) => (
          <p key={`${idx}-${gIdx}`}>
            {renderAnnotatedGroup(grp, {
              webSources,
              onOpenCite,
              keyPrefix: `p-${idx}-${gIdx}`,
            })}
          </p>
        ))}
      </React.Fragment>
    );
  });
}
