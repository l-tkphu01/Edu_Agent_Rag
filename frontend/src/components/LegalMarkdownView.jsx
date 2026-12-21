import React, { useEffect, useRef, useState } from "react";

const PAGE_COMMENT_GLOBAL_RE = /<!--\s*Trang\s*(\d+)\s*-->/gi;
const VBHN_FN_GLOBAL_RE =
  /\b(\d{1,3})\s+((?:Cụm từ|Điều này|Khoản này|Điểm này|Mục này|Chương này|Tên điều|Tên Chương|Tên Mục|Từ|Chữ|Tiết|Đoạn)(?:(?!<!--\s*Trang|#{1,6}\s|\n\n[a-zđ]\)\s|\n\n\d{1,2}[a-zđ]?\.\s)[\s\S]){10,750}?(?:có hiệu lực(?:\s+thi hành)?(?:\s+kể)?\s+từ ngày\s+\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4}\.?|có hiệu lực(?:\s+thi hành)?(?:\s+kể)?\s+từ ngày\s+\d{1,2}\/\d{1,2}\/\d{4}\.?|(?:bị|được)\s+bãi\s+bỏ\.(?!\s+theo)))/g;
const PRECEDED_BY_REF_RE = /(?:khoản|điểm|điều|mục|chương|tiết)\s+$/i;
const VBHN_KEYWORD_RE =
  /(?:được\s+sửa\s+đổi|được\s+bổ\s+sung|được\s+thay\s+thế|được\s+bãi\s+bỏ|bị\s+bãi\s+bỏ|thay\s+thế\s+bởi|sửa\s+đổi,\s*bổ\s+sung)/i;

const UPPER_VI_CHAR =
  "A-ZÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴĐ";
const UPPER_START_RE = new RegExp(`^[${UPPER_VI_CHAR}]`);
const UPPER_LETTER_RE = new RegExp(`[${UPPER_VI_CHAR}]`);

const HEADING_RE = /^(#{1,6})\s+(.*)$/;
const SECTION_OPENER_RE =
  /^(?:Chương|Mục|Tiểu\s+mục|Phần)\s+(?:[IVXLCDM]+|\d+[a-zđ]?|thứ\s+(?:nhất|hai|ba|tư|năm|sáu|bảy|tám|chín|mười))(?:\s*(?:[.:–—-].*)?|\s*)$/i;
const CLAUSE_RE = /^(\d{1,2}[a-zđ]?)(\.)(\d{1,3})?\s+(.*)$/i;
const POINT_RE = /^([a-zđ]\))(\d{1,3})?\s+(.*)$/i;
const BULLET_RE = /^[-•–]\s+(.*)$/;
const TABLE_SEP_RE = /^\s*\|?[\s:\-]+\|[\s:\-|]+\|?\s*$/;
const LOWERCASE_CONT_RE =
  /^[a-zàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]/;
const SENTENCE_TERMINAL_RE = /[.;:?!…»”"]\s*$/;
const NO_SPACE_BEFORE_RE = /^[.,;:?!)\]”"»]/;
const NO_SPACE_AFTER_RE = /[([“"«]$/;

// Bắt Khoản hoặc Điểm VBHN bị dán liền giữa dòng (VD: "...sinh hoạt 1.79 Nhà nước...", "...phổ thông; c)3 Giáo dục...")
const INLINE_VBHN_CLAUSE_RE = new RegExp(
  `\\s(\\d{1,2}[a-zđ]?)\\.(\\d{1,3})\\s+([${UPPER_VI_CHAR}])`,
  "g"
);
const INLINE_VBHN_POINT_RE = new RegExp(
  `[.;:]\\s+([a-zđ]\\))(\\d{1,3})\\s+([${UPPER_VI_CHAR}])`,
  "g"
);
const INLINE_CLAUSE_GUARD_RE = /(?:điều|khoản|mục|chương|số|tỷ|mức|từ|đến|bằng)\s*$/i;

function splitIntoInlineSegments(rawSlice, baseOffset) {
  const segs = [];
  let cursor = 0;
  while (cursor <= rawSlice.length) {
    const nl = rawSlice.indexOf("\n", cursor);
    const pieceEnd = nl === -1 ? rawSlice.length : nl;
    const rawPart = rawSlice.slice(cursor, pieceEnd);
    const lead = rawPart.length - rawPart.trimStart().length;
    const trimmed = rawPart.trim();
    if (trimmed) {
      segs.push({
        text: trimmed,
        start: baseOffset + cursor + lead,
        end: baseOffset + cursor + lead + trimmed.length,
      });
    }
    if (nl === -1) break;
    cursor = nl + 1;
  }
  return segs;
}

function joinSegmentsPlain(segments) {
  let out = "";
  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    if (!seg?.text) continue;
    if (!out) {
      out = seg.text;
    } else if (NO_SPACE_AFTER_RE.test(out) || NO_SPACE_BEFORE_RE.test(seg.text)) {
      out += seg.text;
    } else {
      out += ` ${seg.text}`;
    }
  }
  return out;
}

/**
 * Cắt mảng segments theo khoảng [sliceStart, sliceEnd] tính trên chuỗi plainText đã nối,
 * bảo toàn chính xác 100% vị trí [start, end] trong rawText.
 */
function sliceSegmentsByPlainRange(segments, sliceStart, sliceEnd) {
  const out = [];
  let plainCursor = 0;
  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    if (!seg?.text) continue;
    if (i > 0) {
      const prev = segments[i - 1];
      const hasSpace = !NO_SPACE_AFTER_RE.test(prev.text) && !NO_SPACE_BEFORE_RE.test(seg.text);
      if (hasSpace) plainCursor += 1;
    }
    const segPlainStart = plainCursor;
    const segPlainEnd = segPlainStart + seg.text.length;
    plainCursor = segPlainEnd;

    if (segPlainEnd <= sliceStart || segPlainStart >= sliceEnd) continue;
    const localStart = Math.max(0, sliceStart - segPlainStart);
    const localEnd = Math.min(seg.text.length, sliceEnd - segPlainStart);
    const rawSub = seg.text.slice(localStart, localEnd);
    const lead = rawSub.length - rawSub.trimStart().length;
    const trimmed = rawSub.trim();
    if (trimmed) {
      out.push({
        text: trimmed,
        start: seg.start + localStart + lead,
        end: seg.start + localStart + lead + trimmed.length,
      });
    }
  }
  return out;
}

function getPlainRangeAbsOffsets(segments, rangeStart, rangeEnd) {
  const sliced = sliceSegmentsByPlainRange(segments, rangeStart, rangeEnd);
  if (!sliced.length) return { start: 0, end: 0 };
  return { start: sliced[0].start, end: sliced[sliced.length - 1].end };
}

/**
 * Tách các Khoản/Điểm VBHN bị dán liền trên cùng 1 dòng (VD: `1.79`, `2.80`, `4a.81`, `c)3`)
 * thành các dòng logic riêng biệt mà vẫn bảo toàn 100% offset gốc.
 */
function expandInlineStructuredLines(logicalLines) {
  const expanded = [];
  for (let i = 0; i < logicalLines.length; i += 1) {
    const line = logicalLines[i];
    const plain = line.plainText;
    if (plain.startsWith("|")) {
      expanded.push(line);
      continue;
    }

    const splitPoints = [];

    INLINE_VBHN_CLAUSE_RE.lastIndex = 0;
    let m;
    while ((m = INLINE_VBHN_CLAUSE_RE.exec(plain)) !== null) {
      const markerPos = m.index + 1; // sau dấu cách dẫn
      if (markerPos < 3) continue;
      const before = plain.slice(Math.max(0, m.index - 14), m.index);
      if (INLINE_CLAUSE_GUARD_RE.test(before)) continue;
      splitPoints.push(markerPos);
    }

    INLINE_VBHN_POINT_RE.lastIndex = 0;
    while ((m = INLINE_VBHN_POINT_RE.exec(plain)) !== null) {
      const markerPos = m.index + m[0].indexOf(m[1]);
      if (markerPos < 3) continue;
      splitPoints.push(markerPos);
    }

    if (splitPoints.length === 0) {
      expanded.push(line);
      continue;
    }

    const uniquePts = [...new Set(splitPoints)].sort((a, b) => a - b);
    const bounds = [0, ...uniquePts, plain.length];
    for (let b = 0; b < bounds.length - 1; b += 1) {
      const subSegs = sliceSegmentsByPlainRange(line.segments, bounds[b], bounds[b + 1]);
      if (subSegs.length === 0) continue;
      expanded.push({
        segments: subSegs,
        plainText: joinSegmentsPlain(subSegs),
        precededByInterrupt: b === 0 ? line.precededByInterrupt : false,
        followedByInterrupt: b === bounds.length - 2 ? line.followedByInterrupt : false,
      });
    }
  }
  return expanded;
}

function extractSpansAndLogicalLines(rawText) {
  const skipped = [];

  PAGE_COMMENT_GLOBAL_RE.lastIndex = 0;
  let m;
  while ((m = PAGE_COMMENT_GLOBAL_RE.exec(rawText)) !== null) {
    skipped.push({
      kind: "page",
      start: m.index,
      end: m.index + m[0].length,
      pageNum: m[1],
    });
  }

  VBHN_FN_GLOBAL_RE.lastIndex = 0;
  const footnotes = [];
  while ((m = VBHN_FN_GLOBAL_RE.exec(rawText)) !== null) {
    const matchStart = m.index;
    const matchEnd = matchStart + m[0].length;
    const before = rawText.slice(Math.max(0, matchStart - 16), matchStart);
    // Nếu bị loại (VD: "khoản 2 Điều này ..."), bắt buộc tua lastIndex về matchStart + 1 để không nuốt chú thích phía sau!
    if (PRECEDED_BY_REF_RE.test(before) || !VBHN_KEYWORD_RE.test(m[2])) {
      VBHN_FN_GLOBAL_RE.lastIndex = matchStart + 1;
      continue;
    }
    const overlaps = skipped.some((sp) => matchStart < sp.end && matchEnd > sp.start);
    if (overlaps) {
      VBHN_FN_GLOBAL_RE.lastIndex = matchStart + 1;
      continue;
    }

    const num = m[1];
    const afterNumGap = m[0].slice(num.length).match(/^\s*/)?.[0].length || 0;
    const bodyStart = matchStart + num.length + afterNumGap;
    const bodyRaw = rawText.slice(bodyStart, matchEnd);
    const bodySegments = splitIntoInlineSegments(bodyRaw, bodyStart);

    skipped.push({ kind: "footnote", start: matchStart, end: matchEnd });
    footnotes.push({
      id: `fn-${matchStart}`,
      num,
      start: matchStart,
      end: matchEnd,
      bodySegments,
      bodyText: joinSegmentsPlain(bodySegments),
    });
  }

  skipped.sort((a, b) => a.start - b.start);

  const logicalLines = [];
  let currentLineSegs = [];
  let currentPreceded = false;
  let currentFollowed = false;
  let pendingInterrupt = false;

  const flushLine = () => {
    if (currentLineSegs.length > 0) {
      logicalLines.push({
        segments: currentLineSegs,
        plainText: joinSegmentsPlain(currentLineSegs),
        precededByInterrupt: currentPreceded,
        followedByInterrupt: currentFollowed,
      });
      currentLineSegs = [];
      currentPreceded = false;
      currentFollowed = false;
    }
  };

  const pushNormalSlice = (start, end) => {
    if (end <= start) return;
    const slice = rawText.slice(start, end);
    let cursor = 0;
    while (cursor <= slice.length) {
      const nl = slice.indexOf("\n", cursor);
      const pieceEnd = nl === -1 ? slice.length : nl;
      const rawPart = slice.slice(cursor, pieceEnd);
      const lead = rawPart.length - rawPart.trimStart().length;
      const trimmed = rawPart.trim();
      if (trimmed) {
        if (currentLineSegs.length === 0 && pendingInterrupt) {
          currentPreceded = true;
          pendingInterrupt = false;
        }
        currentLineSegs.push({
          text: trimmed,
          start: start + cursor + lead,
          end: start + cursor + lead + trimmed.length,
        });
      }
      if (nl === -1) break;
      flushLine();
      cursor = nl + 1;
    }
  };

  let cursor = 0;
  for (let i = 0; i < skipped.length; i += 1) {
    const sp = skipped[i];
    pushNormalSlice(cursor, sp.start);
    if (currentLineSegs.length > 0) {
      currentFollowed = true;
    } else if (logicalLines.length > 0) {
      logicalLines[logicalLines.length - 1].followedByInterrupt = true;
    }
    pendingInterrupt = true;
    cursor = sp.end;
  }
  pushNormalSlice(cursor, rawText.length);
  flushLine();

  return { logicalLines: expandInlineStructuredLines(logicalLines), footnotes };
}

function parseTableRowFromLine(lineObj) {
  const seg = lineObj.segments[0];
  if (!seg) return [];
  const { text, start } = seg;
  const cells = [];
  const firstPipe = text.indexOf("|");
  if (firstPipe === -1) return cells;
  let cellStart = firstPipe + 1;
  for (let i = cellStart; i <= text.length; i += 1) {
    if (i === text.length || text[i] === "|") {
      if (i === text.length && text.slice(cellStart).trim() === "") break;
      const rawCell = text.slice(cellStart, i);
      const leadSpaces = rawCell.length - rawCell.trimStart().length;
      const trimmed = rawCell.trim();
      cells.push({
        text: trimmed,
        start: start + cellStart + leadSpaces,
        end: start + cellStart + leadSpaces + trimmed.length,
      });
      cellStart = i + 1;
    }
  }
  return cells;
}

function matchClauseLine(plain) {
  const m = CLAUSE_RE.exec(plain);
  if (!m) return null;
  const label = m[1];
  const fnNum = m[3] || "";
  const body = m[4];
  // Nếu có số mũ VBHN (VD: `1.79 Nhà nước...`), yêu cầu chữ đầu thân Khoản viết hoa để tránh nhầm số thập phân `3.5 triệu`
  if (fnNum && !UPPER_START_RE.test(body)) return null;
  const fullMarkerLen = label.length + 1 + fnNum.length;
  const gap = plain.slice(fullMarkerLen).match(/^\s+/)?.[0].length || 0;
  return {
    label,
    fnNum,
    markerEndPlain: label.length + 1,
    bodyStartPlain: fullMarkerLen + gap,
  };
}

function matchPointLine(plain) {
  const m = POINT_RE.exec(plain);
  if (!m) return null;
  const label = m[1];
  const fnNum = m[2] || "";
  const fullMarkerLen = label.length + fnNum.length;
  const gap = plain.slice(fullMarkerLen).match(/^\s+/)?.[0].length || 0;
  return {
    label,
    fnNum,
    markerEndPlain: label.length,
    bodyStartPlain: fullMarkerLen + gap,
  };
}

function isAllCapsTitle(plain) {
  const cleaned = String(plain || "")
    .replace(/\*\*|\*/g, "")
    .replace(/\d{1,3}$/g, "")
    .trim();
  if (!cleaned || cleaned.length > 140) return false;
  if (!UPPER_LETTER_RE.test(cleaned)) return false;
  return cleaned === cleaned.toUpperCase();
}

export function parseLegalDocument(rawText) {
  const safeText = String(rawText || "");
  if (!safeText.trim()) return { blocks: [], footnotes: [] };

  const { logicalLines, footnotes } = extractSpansAndLogicalLines(safeText);
  const blocks = [];
  let activeClause = null;
  let lastSegList = null;

  const isStructuralLine = (plain) =>
    HEADING_RE.test(plain) ||
    SECTION_OPENER_RE.test(plain) ||
    Boolean(matchClauseLine(plain)) ||
    Boolean(matchPointLine(plain)) ||
    BULLET_RE.test(plain) ||
    plain.startsWith("|");

  let i = 0;
  while (i < logicalLines.length) {
    const line = logicalLines[i];
    const plain = line.plainText;

    if (plain.startsWith("|")) {
      const tableLines = [];
      let j = i;
      while (j < logicalLines.length && logicalLines[j].plainText.startsWith("|")) {
        tableLines.push(logicalLines[j]);
        j += 1;
      }
      if (tableLines.length >= 2) {
        const hasSep = TABLE_SEP_RE.test(tableLines[1].plainText);
        const headerRow = hasSep ? parseTableRowFromLine(tableLines[0]) : null;
        const bodyRows = (hasSep ? tableLines.slice(2) : tableLines)
          .filter((tl) => !TABLE_SEP_RE.test(tl.plainText))
          .map(parseTableRowFromLine);
        blocks.push({
          type: "table",
          headerRow,
          bodyRows,
          key: `tbl-${line.segments[0].start}`,
        });
        activeClause = null;
        lastSegList = null;
        i = j;
        continue;
      }
    }

    const headMatch = HEADING_RE.exec(plain);
    if (headMatch) {
      const level = headMatch[1].length;
      const prefixLen =
        headMatch[1].length + (plain.slice(headMatch[1].length).match(/^\s+/)?.[0].length || 0);
      const segs = sliceSegmentsByPlainRange(line.segments, prefixLen, plain.length);
      if (
        i + 1 < logicalLines.length &&
        !isStructuralLine(logicalLines[i + 1].plainText) &&
        logicalLines[i + 1].plainText.length <= 140 &&
        LOWERCASE_CONT_RE.test(logicalLines[i + 1].plainText)
      ) {
        segs.push(...logicalLines[i + 1].segments);
        i += 1;
      }
      const headingPlain = joinSegmentsPlain(segs);
      blocks.push({
        type: "heading",
        level,
        isSectionOpener: SECTION_OPENER_RE.test(headingPlain),
        segments: segs,
        key: `h-${line.segments[0].start}`,
      });
      activeClause = null;
      lastSegList = null;
      i += 1;
      continue;
    }

    if (SECTION_OPENER_RE.test(plain)) {
      blocks.push({
        type: "section_opener",
        isSectionOpener: true,
        segments: [...line.segments],
        key: `sec-${line.segments[0].start}`,
      });
      activeClause = null;
      lastSegList = null;
      i += 1;
      continue;
    }

    const clauseMatch = matchClauseLine(plain);
    if (clauseMatch) {
      const mkRange = getPlainRangeAbsOffsets(line.segments, 0, clauseMatch.label.length);
      const bodySegs = sliceSegmentsByPlainRange(
        line.segments,
        clauseMatch.bodyStartPlain,
        plain.length
      );
      const clauseBlock = {
        type: "clause",
        marker: `${clauseMatch.label}.`,
        label: clauseMatch.label,
        footnoteNum: clauseMatch.fnNum,
        markerStart: mkRange.start,
        markerEnd: mkRange.end,
        paragraphs: [
          {
            segments: bodySegs,
            key: `cp-${line.segments[0].start}`,
          },
        ],
        points: [],
        key: `cl-${line.segments[0].start}`,
      };
      blocks.push(clauseBlock);
      activeClause = clauseBlock;
      lastSegList = clauseBlock.paragraphs[0].segments;
      i += 1;
      continue;
    }

    const pointMatch = matchPointLine(plain);
    if (pointMatch) {
      const mkRange = getPlainRangeAbsOffsets(line.segments, 0, pointMatch.markerEndPlain);
      const bodySegs = sliceSegmentsByPlainRange(
        line.segments,
        pointMatch.bodyStartPlain,
        plain.length
      );
      const pointBlock = {
        type: "point",
        marker: pointMatch.label,
        footnoteNum: pointMatch.fnNum,
        markerStart: mkRange.start,
        markerEnd: mkRange.end,
        segments: bodySegs,
        key: `pt-${line.segments[0].start}`,
      };
      if (activeClause) {
        activeClause.points.push(pointBlock);
      } else {
        blocks.push(pointBlock);
      }
      lastSegList = pointBlock.segments;
      i += 1;
      continue;
    }

    const bulletMatch = BULLET_RE.exec(plain);
    if (bulletMatch) {
      const prefixLen = plain.length - bulletMatch[1].length;
      const bodySegs = sliceSegmentsByPlainRange(line.segments, prefixLen, plain.length);
      const bulletBlock = {
        type: "bullet",
        segments: bodySegs,
        key: `bl-${line.segments[0].start}`,
      };
      blocks.push(bulletBlock);
      lastSegList = bulletBlock.segments;
      i += 1;
      continue;
    }

    if (lastSegList && lastSegList.length > 0) {
      const prevPlain = joinSegmentsPlain(lastSegList);
      const endsWithTerminal = SENTENCE_TERMINAL_RE.test(prevPlain);
      if (!endsWithTerminal && (line.precededByInterrupt || LOWERCASE_CONT_RE.test(plain))) {
        lastSegList.push(...line.segments);
        i += 1;
        continue;
      }
    }

    if (activeClause && activeClause.points.length === 0) {
      const subPara = {
        segments: [...line.segments],
        key: `cp-${line.segments[0].start}`,
      };
      activeClause.paragraphs.push(subPara);
      lastSegList = subPara.segments;
    } else {
      const paraBlock = {
        type: "para",
        segments: [...line.segments],
        key: `pa-${line.segments[0].start}`,
      };
      blocks.push(paraBlock);
      lastSegList = paraBlock.segments;
      activeClause = null;
    }
    i += 1;
  }

  // Đánh dấu các tiêu đề Chương / Mục / Tiểu mục của phần tiếp theo bị dính ở cuối Điều
  let tailCursor = blocks.length - 1;
  let firstTrailingOpener = -1;
  while (tailCursor >= 1) {
    const b = blocks[tailCursor];
    if (b.isSectionOpener) {
      firstTrailingOpener = tailCursor;
      tailCursor -= 1;
      continue;
    }
    if (
      (b.type === "para" || b.type === "heading") &&
      isAllCapsTitle(joinSegmentsPlain(b.segments))
    ) {
      tailCursor -= 1;
      continue;
    }
    break;
  }
  if (firstTrailingOpener >= 1) {
    for (let k = firstTrailingOpener; k < blocks.length; k += 1) {
      blocks[k].isTrailingSection = true;
    }
  }

  return { blocks, footnotes };
}

function renderFootnoteSup(num, key, fnNumSet, onJumpFootnote) {
  if (!num) return null;
  const hasLink = fnNumSet && fnNumSet.has(num) && onJumpFootnote;
  if (hasLink) {
    return (
      <button
        key={key}
        type="button"
        className="legal-sup is-link"
        onClick={() => onJumpFootnote(num)}
        title={`Xem chú thích ${num}`}
        aria-label={`Chú thích ${num}`}
      >
        {num}
      </button>
    );
  }
  return (
    <sup key={key} className="legal-sup">
      {num}
    </sup>
  );
}

function renderSuperscripts(text, keyPrefix, fnNumSet, onJumpFootnote) {
  const re =
    /([a-zàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ)])([,.”"»]?)(\d{1,3})(?=[\s.,;:)\]”"]|$)/g;
  const out = [];
  let last = 0;
  let m;
  let count = 0;
  while ((m = re.exec(text)) !== null) {
    const punct = m[2];
    const num = m[3];
    // Nếu có dấu câu chen giữa (VD: "Đào tạo,6"), chỉ biến thành số mũ khi đúng số chú thích đã bóc tách
    if (punct && !(fnNumSet && fnNumSet.has(num))) {
      continue;
    }
    if (m.index > last) {
      out.push(
        <React.Fragment key={`${keyPrefix}-pre-${count}`}>
          {text.slice(last, m.index)}
        </React.Fragment>
      );
    }
    out.push(
      <React.Fragment key={`${keyPrefix}-ch-${count}`}>
        {m[1]}
        {punct}
        {renderFootnoteSup(num, `${keyPrefix}-sup-${count}`, fnNumSet, onJumpFootnote)}
      </React.Fragment>
    );
    last = m.index + m[0].length;
    count += 1;
  }
  if (last < text.length) {
    out.push(<React.Fragment key={`${keyPrefix}-end`}>{text.slice(last)}</React.Fragment>);
  }
  return out;
}

function renderStyledPlainSlice(str, keyPrefix, fnNumSet, onJumpFootnote) {
  if (!str) return null;
  const tokens = str.split(/(\*\*[^*]+\*\*|\*[^*\n]+\*)/g);
  return tokens.map((tok, idx) => {
    if (!tok) return null;
    if (tok.startsWith("**") && tok.endsWith("**") && tok.length > 4) {
      return (
        <strong key={`${keyPrefix}-b-${idx}`} className="legal-bold">
          {renderSuperscripts(tok.slice(2, -2), `${keyPrefix}-b-${idx}`, fnNumSet, onJumpFootnote)}
        </strong>
      );
    }
    if (tok.startsWith("*") && tok.endsWith("*") && tok.length > 2) {
      return (
        <em key={`${keyPrefix}-i-${idx}`} className="legal-italic">
          {renderSuperscripts(tok.slice(1, -1), `${keyPrefix}-i-${idx}`, fnNumSet, onJumpFootnote)}
        </em>
      );
    }
    return (
      <React.Fragment key={`${keyPrefix}-t-${idx}`}>
        {renderSuperscripts(tok, `${keyPrefix}-t-${idx}`, fnNumSet, onJumpFootnote)}
      </React.Fragment>
    );
  });
}

function renderHighlightedSlice(text, absStart, quoteCfg, keyPrefix, fnNumSet, onJumpFootnote) {
  if (!text) return null;
  const absEnd = absStart + text.length;
  const { enabled, qStart, qEnd, markRefState, matchedRef } = quoteCfg;

  if (!enabled || absEnd <= qStart || absStart >= qEnd) {
    return renderStyledPlainSlice(text, keyPrefix, fnNumSet, onJumpFootnote);
  }

  const localStart = Math.max(0, qStart - absStart);
  const localEnd = Math.min(text.length, qEnd - absStart);
  const before = text.slice(0, localStart);
  const mid = text.slice(localStart, localEnd);
  const after = text.slice(localEnd);

  const attachRef = !markRefState.assigned;
  if (attachRef) markRefState.assigned = true;

  return (
    <>
      {before && renderStyledPlainSlice(before, `${keyPrefix}-bf`, fnNumSet, onJumpFootnote)}
      <mark ref={attachRef ? matchedRef : undefined} className="quote-outline-inline">
        {renderStyledPlainSlice(mid, `${keyPrefix}-hl`, fnNumSet, onJumpFootnote)}
      </mark>
      {after && renderStyledPlainSlice(after, `${keyPrefix}-af`, fnNumSet, onJumpFootnote)}
    </>
  );
}

function renderSegments(segments, quoteCfg, keyPrefix, fnNumSet, onJumpFootnote) {
  if (!segments || segments.length === 0) return null;
  const out = [];
  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    if (i > 0) {
      const prev = segments[i - 1];
      const needSpace = !NO_SPACE_AFTER_RE.test(prev.text) && !NO_SPACE_BEFORE_RE.test(seg.text);
      if (needSpace) {
        const spaceHighlighted =
          quoteCfg.enabled && quoteCfg.qStart < prev.end && quoteCfg.qEnd > seg.start;
        out.push(
          spaceHighlighted ? (
            <mark key={`${keyPrefix}-sp-${i}`} className="quote-outline-inline">
              {" "}
            </mark>
          ) : (
            <React.Fragment key={`${keyPrefix}-sp-${i}`}> </React.Fragment>
          )
        );
      }
    }
    out.push(
      <React.Fragment key={`${keyPrefix}-sg-${i}`}>
        {renderHighlightedSlice(
          seg.text,
          seg.start,
          quoteCfg,
          `${keyPrefix}-sg-${i}`,
          fnNumSet,
          onJumpFootnote
        )}
      </React.Fragment>
    );
  }
  return out;
}

export function LegalMarkdownView({
  text,
  quoteStart = -1,
  quoteEnd = -1,
  quoteVerified = false,
  highlightEnabled = false,
  matchedRef = null,
}) {
  const [activeFn, setActiveFn] = useState("");
  const rootRef = useRef(null);
  const flashTimerRef = useRef(null);

  useEffect(() => {
    return () => clearTimeout(flashTimerRef.current);
  }, []);

  const safeText = String(text || "");
  if (!safeText.trim()) return null;

  const { blocks, footnotes } = parseLegalDocument(safeText);
  const fnNumSet = new Set(footnotes.map((fn) => fn.num));
  const quoteCfg = {
    enabled: Boolean(
      highlightEnabled &&
        quoteVerified &&
        quoteStart >= 0 &&
        quoteEnd > quoteStart &&
        quoteEnd <= safeText.length
    ),
    qStart: quoteStart,
    qEnd: quoteEnd,
    markRefState: { assigned: false },
    matchedRef,
  };

  // Chỉ ẩn tiêu đề Chương/Mục thừa ở cuối Điều nếu không nằm trong đoạn trích dẫn đang highlight
  const trailingHasQuote =
    quoteCfg.enabled &&
    blocks.some((b) => {
      if (!b.isTrailingSection || !b.segments?.length) return false;
      const bStart = b.segments[0].start;
      const bEnd = b.segments[b.segments.length - 1].end;
      return quoteCfg.qStart < bEnd && quoteCfg.qEnd > bStart;
    });
  const visibleBlocks = trailingHasQuote
    ? blocks
    : blocks.filter((b) => !b.isTrailingSection);

  const handleJumpFootnote = (num) => {
    const target = rootRef.current?.querySelector(`[data-fn-num="${num}"]`);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    setActiveFn(num);
    clearTimeout(flashTimerRef.current);
    flashTimerRef.current = setTimeout(() => setActiveFn(""), 1600);
  };

  return (
    <div ref={rootRef} className="legal-md-root">
      {visibleBlocks.map((block) => {
        if (block.type === "heading" || block.type === "section_opener") {
          const lv = block.type === "section_opener" ? 4 : Math.min(block.level, 4);
          return (
            <div className={`legal-md-heading lv-${lv}`} key={block.key}>
              {renderSegments(block.segments, quoteCfg, block.key, fnNumSet, handleJumpFootnote)}
            </div>
          );
        }

        if (block.type === "table") {
          return (
            <div className="legal-md-table-wrap" key={block.key}>
              <table className="legal-md-table">
                {block.headerRow && (
                  <thead>
                    <tr>
                      {block.headerRow.map((cell, ci) => (
                        <th key={`${block.key}-th-${ci}`}>
                          {renderHighlightedSlice(
                            cell.text,
                            cell.start,
                            quoteCfg,
                            `${block.key}-th-${ci}`,
                            fnNumSet,
                            handleJumpFootnote
                          )}
                        </th>
                      ))}
                    </tr>
                  </thead>
                )}
                <tbody>
                  {block.bodyRows.map((row, ri) => (
                    <tr key={`${block.key}-tr-${ri}`}>
                      {row.map((cell, ci) => (
                        <td key={`${block.key}-td-${ri}-${ci}`}>
                          {renderHighlightedSlice(
                            cell.text,
                            cell.start,
                            quoteCfg,
                            `${block.key}-td-${ri}-${ci}`,
                            fnNumSet,
                            handleJumpFootnote
                          )}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }

        if (block.type === "clause") {
          return (
            <div className="legal-clause-group" key={block.key}>
              {block.paragraphs.map((para, pi) => (
                <p className={pi === 0 ? "legal-clause-p" : "legal-clause-subp"} key={para.key}>
                  {pi === 0 && (
                    <span className="legal-clause-marker">
                      <span className="legal-clause-num">
                        {renderHighlightedSlice(
                          block.label,
                          block.markerStart,
                          quoteCfg,
                          `${block.key}-mk`,
                          fnNumSet,
                          handleJumpFootnote
                        )}
                      </span>
                      {block.footnoteNum &&
                        renderFootnoteSup(
                          block.footnoteNum,
                          `${block.key}-fn`,
                          fnNumSet,
                          handleJumpFootnote
                        )}
                    </span>
                  )}
                  {pi === 0 ? " " : ""}
                  {renderSegments(
                    para.segments,
                    quoteCfg,
                    `${para.key}-seg`,
                    fnNumSet,
                    handleJumpFootnote
                  )}
                </p>
              ))}
              {block.points.length > 0 && (
                <div className="legal-points-list">
                  {block.points.map((pt) => (
                    <p className="legal-point-p" key={pt.key}>
                      <span className="legal-point-marker">
                        <span className="legal-point-num">
                          {renderHighlightedSlice(
                            pt.marker,
                            pt.markerStart,
                            quoteCfg,
                            `${pt.key}-mk`,
                            fnNumSet,
                            handleJumpFootnote
                          )}
                        </span>
                        {pt.footnoteNum &&
                          renderFootnoteSup(
                            pt.footnoteNum,
                            `${pt.key}-fn`,
                            fnNumSet,
                            handleJumpFootnote
                          )}
                      </span>{" "}
                      {renderSegments(
                        pt.segments,
                        quoteCfg,
                        `${pt.key}-seg`,
                        fnNumSet,
                        handleJumpFootnote
                      )}
                    </p>
                  ))}
                </div>
              )}
            </div>
          );
        }

        if (block.type === "point") {
          return (
            <p className="legal-point-p" key={block.key}>
              <span className="legal-point-marker">
                <span className="legal-point-num">
                  {renderHighlightedSlice(
                    block.marker,
                    block.markerStart,
                    quoteCfg,
                    `${block.key}-mk`,
                    fnNumSet,
                    handleJumpFootnote
                  )}
                </span>
                {block.footnoteNum &&
                  renderFootnoteSup(
                    block.footnoteNum,
                    `${block.key}-fn`,
                    fnNumSet,
                    handleJumpFootnote
                  )}
              </span>{" "}
              {renderSegments(
                block.segments,
                quoteCfg,
                `${block.key}-seg`,
                fnNumSet,
                handleJumpFootnote
              )}
            </p>
          );
        }

        if (block.type === "bullet") {
          return (
            <p className="legal-bullet-p" key={block.key}>
              {renderSegments(block.segments, quoteCfg, block.key, fnNumSet, handleJumpFootnote)}
            </p>
          );
        }

        return (
          <p className="legal-para" key={block.key}>
            {renderSegments(block.segments, quoteCfg, block.key, fnNumSet, handleJumpFootnote)}
          </p>
        );
      })}

      {footnotes.length > 0 && (
        <section className="legal-footnotes-box" aria-label="Chú thích văn bản hợp nhất">
          <div className="legal-footnotes-title">
            Chú thích văn bản hợp nhất ({footnotes.length})
          </div>
          <ol className="legal-footnotes-list">
            {footnotes.map((fn) => {
              const spannedOver =
                quoteCfg.enabled && quoteCfg.qStart < fn.start && quoteCfg.qEnd > fn.end;
              const fnQuoteCfg = spannedOver ? { ...quoteCfg, enabled: false } : quoteCfg;
              return (
                <li
                  key={fn.id}
                  data-fn-num={fn.num}
                  className={`legal-footnote-item ${activeFn === fn.num ? "is-flash" : ""}`}
                >
                  <span className="legal-fn-num">{fn.num}</span>
                  <span className="legal-fn-text">
                    {renderSegments(fn.bodySegments, fnQuoteCfg, `${fn.id}-seg`, null, null)}
                  </span>
                </li>
              );
            })}
          </ol>
        </section>
      )}
    </div>
  );
}
