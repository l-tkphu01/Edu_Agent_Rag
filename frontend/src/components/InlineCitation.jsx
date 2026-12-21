import React, { useEffect, useRef, useState } from "react";

function ShieldIcon({ tone = "official" }) {
  const color = tone === "official" ? "#059669" : tone === "reference" ? "#d97706" : "#1d4ed8";
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
      <path d="m9 12 2 2 4-4" />
    </svg>
  );
}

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
  const wrapRef = useRef(null);
  const closeTimerRef = useRef(null);

  useEffect(() => {
    return () => clearTimeout(closeTimerRef.current);
  }, []);

  if (!items.length) return null;

  const primary = items[0];
  const extraCount = items.length - 1;
  const tone = primary.kind === "web" ? primary.sourceTier || "reference" : "law";

  const handleEnter = () => {
    clearTimeout(closeTimerRef.current);
    if (wrapRef.current) {
      const rect = wrapRef.current.getBoundingClientRect();
      setAlignRight(window.innerWidth - rect.left < 340);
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
        className={`pplx-cite-pill tone-${tone}`}
        onClick={handlePrimaryClick}
        aria-label={`Nguồn trích dẫn: ${primary.label}`}
      >
        <ShieldIcon tone={tone} />
        <span className="pplx-pill-label">{primary.label}</span>
        {extraCount > 0 && <span className="pplx-pill-more">+{extraCount}</span>}
      </button>

      {open && (
        <div
          className={`pplx-popover ${alignRight ? "align-right" : ""}`}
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
                <ShieldIcon tone={it.kind === "web" ? it.sourceTier || "reference" : "law"} />
                <span className="pplx-pop-source">{it.sourceHeader}</span>
                {it.badge && <span className={`pplx-pop-badge badge-${it.badgeTone}`}>{it.badge}</span>}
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

/**
 * Tách 1 dòng văn bản thành các câu (tránh tách sai ở chữ viết tắt số hiệu kiểu 19/2026 hay Điều 85.).
 */
function splitSentences(line) {
  const s = String(line || "").trim();
  if (!s) return [];
  const out = [];
  let start = 0;
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (ch !== "." && ch !== "!" && ch !== "?") continue;
    const prev = s.slice(Math.max(0, i - 6), i);
    // Không tách ngay sau số thứ tự đầu dòng (VD: "1. ") hoặc viết tắt phổ biến
    if (/^\d{1,2}$/.test(prev.trim()) && start === i - prev.trim().length) continue;
    if (/(?:^|\s)(?:TT|NĐ|QĐ|CV|Đ|K|TP|PGS|TS|ThS)$/i.test(prev)) continue;
    const next = s[i + 1];
    if (next === " " || next === "\t" || next === undefined || next === "[") {
      // Nếu ngay sau dấu chấm có nhóm mốc [1][2] thì gom chung vào cùng 1 câu
      let end = i + 1;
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

function buildWebPillItem(src, idx) {
  const isOfficial = src.source_tier === "official";
  return {
    kind: "web",
    key: `${src.url}-${idx}`,
    url: src.url,
    sourceTier: isOfficial ? "official" : "reference",
    label: shortDomainName(src.domain),
    sourceHeader: src.domain,
    badge: isOfficial ? "Chính thống" : "Tham khảo",
    badgeTone: isOfficial ? "official" : "reference",
    title: src.title,
    snippet: src.snippet,
    meta: src.date ? `Cập nhật: ${src.date}${isOfficial ? "" : " · đối chiếu vbpl.vn"}` : isOfficial ? "" : "Cần đối chiếu vbpl.vn",
  };
}

function renderLineWithCitations({ line, webSources, lawCitations, docMap, getCitationKey, onOpenCite }) {
  const hasWeb = Array.isArray(webSources) && webSources.length > 0;
  const hasLaw = Array.isArray(lawCitations) && lawCitations.length > 0;

  // Chế độ Web Search: ưu tiên parse đúng các mốc [1], [2], [1][3] ngay sau dấu chấm câu
  if (hasWeb && /\[\d{1,2}\]/.test(line)) {
    const tokens = String(line).split(/((?:\s*\[\d{1,2}\])+)/g);
    return tokens.map((tok, idx) => {
      const m = tok.match(/\[\d{1,2}\]/g);
      if (m) {
        const uniqNums = [...new Set(m.map((x) => parseInt(x.slice(1, -1), 10)))];
        const pillItems = uniqNums
          .filter((n) => n >= 1 && n <= webSources.length)
          .map((n) => buildWebPillItem(webSources[n - 1], n));
        if (!pillItems.length) return null;
        return <InlineCitationPill key={`w-${idx}`} items={pillItems} />;
      }
      return <React.Fragment key={`t-${idx}`}>{renderBoldText(tok)}</React.Fragment>;
    });
  }

  // Chế độ RAG Law: tách câu và gắn pill xác thực ngay sau dấu chấm kết thúc từng câu có căn cứ
  if (hasLaw) {
    const sentences = splitSentences(line);
    return sentences.map((sent, sIdx) => {
      const scored = lawCitations
        .map((c) => ({ c, score: scoreLawCitation(sent, c) }))
        .filter((x) => x.score >= 3)
        .sort((a, b) => b.score - a.score);

      let chosen = scored.map((x) => x.c);
      // Nếu chỉ có đúng 1 trích dẫn duy nhất cho cả câu trả lời và là câu cuối của đoạn văn thì gắn nhẹ
      if (!chosen.length && lawCitations.length === 1 && sIdx === sentences.length - 1 && !/chưa tìm thấy|không có quy định/i.test(sent)) {
        chosen = [lawCitations[0]];
      }
      // Khử trùng chunk_id trong cùng 1 pill
      const seenKeys = new Set();
      const pillItems = [];
      chosen.forEach((c) => {
        const item = buildLawPillItem(c, docMap, getCitationKey);
        if (!seenKeys.has(item.key)) {
          seenKeys.add(item.key);
          pillItems.push(item);
        }
      });

      return (
        <React.Fragment key={`s-${sIdx}`}>
          {sIdx > 0 ? " " : ""}
          {renderBoldText(sent)}
          {pillItems.length > 0 && <InlineCitationPill items={pillItems} onOpenLawCite={onOpenCite} />}
        </React.Fragment>
      );
    });
  }

  return renderBoldText(line);
}

/**
 * Hiển thị câu trả lời gồm nhiều đoạn/bullet kèm pill trích dẫn inline kiểu Perplexity sau mỗi câu.
 */
export function PerplexityRichText({
  text,
  webSources = [],
  lawCitations = [],
  docMap = {},
  getCitationKey = null,
  onOpenCite = null,
}) {
  const lines = String(text || "")
    .split(/\n+/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (!lines.length) return null;

  const blocks = [];
  let bullets = [];
  const flushBullets = () => {
    if (bullets.length) {
      blocks.push({ type: "ul", items: bullets });
      bullets = [];
    }
  };
  lines.forEach((line) => {
    if (/^[-•*]\s+/.test(line)) {
      bullets.push(line.replace(/^[-•*]\s+/, ""));
    } else {
      flushBullets();
      blocks.push({ type: "p", text: line });
    }
  });
  flushBullets();

  return blocks.map((b, idx) =>
    b.type === "ul" ? (
      <ul key={idx}>
        {b.items.map((item, i) => (
          <li key={i}>
            {renderLineWithCitations({
              line: item,
              webSources,
              lawCitations,
              docMap,
              getCitationKey,
              onOpenCite,
            })}
          </li>
        ))}
      </ul>
    ) : (
      <p key={idx}>
        {renderLineWithCitations({
          line: b.text,
          webSources,
          lawCitations,
          docMap,
          getCitationKey,
          onOpenCite,
        })}
      </p>
    )
  );
}
