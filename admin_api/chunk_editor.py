"""Tiện ích kiểm duyệt Thêm / Sửa / Xóa từng chunk cho cả Hàng chờ duyệt lẫn Kho Qdrant thật.

Đảm bảo tuyệt đối hợp đồng schema 13 field (Parent Chunk) và 5 field (Semantic Chunk)
cùng tính toàn vẹn SHA-256 (`content_sha256`).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from legal_chunker import PARENT_REQUIRED_KEYS, SEMANTIC_REQUIRED_KEYS, VALID_STATUSES

_VN_TZ = timezone(timedelta(hours=7))


def _now_iso_vn() -> str:
    return datetime.now(_VN_TZ).isoformat(timespec="seconds")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _slugify(raw: str) -> str:
    no_d = str(raw or "").replace("đ", "d").replace("Đ", "D")
    norm = unicodedata.normalize("NFD", no_d)
    ascii_str = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_str.lower()).strip("-")
    return slug or "chunk"


def _make_preview(text: str, max_chars: int = 320) -> str:
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(compact) <= max_chars:
        return compact
    return compact[:max_chars].rstrip() + "…"


def build_parent_chunk_13(
    *,
    chunk_id: str = "",
    text: str,
    law_clause_title: str,
    original_law_name: str,
    so_hieu: str = "",
    status: str = "active",
    issue_date: str = "",
    source_url: str = "",
    public_source_path: str = "",
    char_start: int = 0,
) -> dict[str, Any]:
    """Tạo Parent Chunk tuân thủ đúng 13 field bắt buộc."""
    clean_text = unicodedata.normalize("NFC", str(text or "")).strip()
    if not clean_text:
        raise ValueError("Nội dung chunk không được để trống.")
    clean_title = unicodedata.normalize("NFC", str(law_clause_title or "")).strip() or "Điều bổ sung thủ công"
    clean_law = unicodedata.normalize("NFC", str(original_law_name or "")).strip()
    if not clean_law:
        clean_law = f"Văn bản pháp luật ({so_hieu.strip()})" if so_hieu.strip() else "Văn bản bổ sung thủ công"
    clean_status = str(status or "active").strip().lower()
    if clean_status not in VALID_STATUSES:
        raise ValueError(f"Trạng thái không hợp lệ: {clean_status} (chỉ nhận active/amended/expired).")

    if chunk_id.strip():
        cid = re.sub(r"[^A-Za-z0-9._-]+", "-", chunk_id.strip().lower()).strip("-")
    else:
        prefix = _slugify(so_hieu or clean_law)[:40]
        title_slug = _slugify(clean_title)[:28]
        cid = f"{prefix}-{title_slug}-manual-{uuid.uuid4().hex[:6]}"

    payload = {
        "chunk_id": cid,
        "text": clean_text,
        "public_source_path": str(public_source_path or "").strip(),
        "law_clause_title": clean_title,
        "original_law_name": clean_law,
        "status": clean_status,
        "issue_date": str(issue_date or "").strip() or datetime.now(_VN_TZ).strftime("%Y-%m-%d"),
        "source_url": str(source_url or "").strip(),
        "updated_at": _now_iso_vn(),
        "law_references": [],
        "replaced_by_chunk_id": None,
        "char_start": max(0, int(char_start or 0)),
        "content_sha256": _sha256_text(clean_text),
    }
    if set(payload.keys()) != PARENT_REQUIRED_KEYS:
        raise ValueError("Lỗi nội bộ: Parent Chunk không đúng 13 field.")
    return payload


def update_chunk_in_pending_review(
    ban_luu: dict[str, Any],
    *,
    chunk_id: str,
    text: str,
    law_clause_title: str | None = None,
    mark_ocr_fixed: bool = True,
) -> dict[str, Any]:
    """Sửa nội dung & tiêu đề của 1 chunk ngay trong phiên chờ duyệt trước khi nạp Qdrant."""
    target_id = str(chunk_id or "").strip()
    if not target_id:
        raise ValueError("Thiếu chunk_id cần sửa.")
    new_text = unicodedata.normalize("NFC", str(text or "")).strip()
    if not new_text:
        raise ValueError("Nội dung chunk không được để trống.")
    new_sha = _sha256_text(new_text)
    new_preview = _make_preview(new_text)
    found = False

    # 1. Cập nhật bản gốc trong new_parent_chunks
    for p in ban_luu.get("new_parent_chunks") or []:
        if str(p.get("chunk_id") or "") == target_id:
            p["text"] = new_text
            p["content_sha256"] = new_sha
            p["updated_at"] = _now_iso_vn()
            if law_clause_title is not None and str(law_clause_title).strip():
                p["law_clause_title"] = unicodedata.normalize("NFC", str(law_clause_title)).strip()
            found = True
            break

    # 2. Nếu là Semantic Chunk thì cập nhật trong new_semantic_chunks
    if not found:
        for s in ban_luu.get("new_semantic_chunks") or []:
            if str(s.get("chunk_id") or "") == target_id:
                s["text"] = new_text
                s["content_sha256"] = new_sha
                found = True
                break

    if not found:
        raise KeyError(f"Không tìm thấy chunk '{target_id}' trong lô chờ duyệt.")

    # 3. Đồng bộ preview / title trong các danh sách hiển thị cho Admin
    groups = (ban_luu.get("review_batch") or {}).get("groups") or {}
    attn = ban_luu.get("attention_required") or {}

    def _sync_item(item: dict[str, Any], is_ocr: bool = False) -> None:
        item_cid = str(item.get("new_chunk_id") or (item.get("new_chunk") or {}).get("chunk_id") or "")
        if item_cid != target_id:
            return
        if "new_chunk" in item and isinstance(item["new_chunk"], dict):
            item["new_chunk"]["text_preview"] = new_preview
            item["new_chunk"]["text"] = new_text
            if law_clause_title is not None and str(law_clause_title).strip():
                item["new_chunk"]["law_clause_title"] = unicodedata.normalize("NFC", str(law_clause_title)).strip()
        else:
            item["text_preview"] = new_preview
            item["text"] = new_text
            if law_clause_title is not None and str(law_clause_title).strip():
                item["law_clause_title"] = unicodedata.normalize("NFC", str(law_clause_title)).strip()
        if is_ocr and mark_ocr_fixed:
            item["severity"] = "fixed"
            item["snippets"] = []
            item["reason"] = "Admin đã kiểm duyệt & sửa tay nội dung chunk."

    for it in attn.get("OCR_REVIEW") or []:
        _sync_item(it, is_ocr=True)
    for it in groups.get("OCR_REVIEW") or []:
        _sync_item(it, is_ocr=True)
    for it in attn.get("UPDATE_REPLACE") or []:
        _sync_item(it, is_ocr=False)
    for it in groups.get("UPDATE_REPLACE") or []:
        _sync_item(it, is_ocr=False)
    for it in ban_luu.get("auto_pass") or []:
        _sync_item(it, is_ocr=False)
    for it in groups.get("NEW") or []:
        _sync_item(it, is_ocr=False)

    return {"chunk_id": target_id, "content_sha256": new_sha, "text_preview": new_preview}


def add_chunk_to_pending_review(
    ban_luu: dict[str, Any],
    *,
    law_clause_title: str,
    text: str,
    chunk_id: str = "",
    status: str = "active",
    so_hieu: str = "",
    original_law_name: str = "",
    issue_date: str = "",
    source_url: str = "",
) -> dict[str, Any]:
    """Thêm 1 Parent Chunk mới trực tiếp vào lô chờ duyệt."""
    doc_info = (ban_luu.get("review_batch") or {}).get("new_document") or {}
    eff_so_hieu = so_hieu.strip() or str(doc_info.get("so_hieu") or "")
    eff_law_name = original_law_name.strip() or str(doc_info.get("original_law_name") or "")
    eff_issue_date = issue_date.strip() or str(doc_info.get("effective_date") or "")

    parent = build_parent_chunk_13(
        chunk_id=chunk_id,
        text=text,
        law_clause_title=law_clause_title,
        original_law_name=eff_law_name,
        so_hieu=eff_so_hieu,
        status=status,
        issue_date=eff_issue_date,
        source_url=source_url,
    )

    # Bảo đảm không trùng chunk_id trong cùng lô
    existing_ids = {str(p.get("chunk_id") or "") for p in (ban_luu.get("new_parent_chunks") or [])}
    if parent["chunk_id"] in existing_ids:
        raise ValueError(f"chunk_id '{parent['chunk_id']}' đã tồn tại trong lô này.")

    ban_luu.setdefault("new_parent_chunks", []).append(parent)
    rev_id = f"manual-{uuid.uuid4().hex[:8]}"
    review_item = {
        "review_id": rev_id,
        "new_chunk_id": parent["chunk_id"],
        "law_clause_title": parent["law_clause_title"],
        "original_law_name": parent["original_law_name"],
        "semantic_children_count": 0,
        "text_preview": _make_preview(parent["text"]),
        "text": parent["text"],
        "selected": True,
        "auto_pass": True,
        "added_by_admin": True,
    }
    ban_luu.setdefault("review_batch", {}).setdefault("groups", {}).setdefault("NEW", []).append(review_item)
    ban_luu.setdefault("auto_pass", []).append(dict(review_item))
    return {"parent": parent, "review_item": review_item}


def delete_chunk_from_pending_review(ban_luu: dict[str, Any], *, chunk_id: str) -> dict[str, Any]:
    """Xóa 1 chunk (và semantic con của nó nếu có) khỏi lô chờ duyệt."""
    target_id = str(chunk_id or "").strip()
    if not target_id:
        raise ValueError("Thiếu chunk_id cần xóa.")

    parents_before = list(ban_luu.get("new_parent_chunks") or [])
    parents_after = [p for p in parents_before if str(p.get("chunk_id") or "") != target_id]
    sem_before = list(ban_luu.get("new_semantic_chunks") or [])
    sem_after = [
        s
        for s in sem_before
        if str(s.get("chunk_id") or "") != target_id and str(s.get("parent_chunk_id") or "") != target_id
    ]

    def _keep(item: dict[str, Any]) -> bool:
        cid = str(item.get("new_chunk_id") or (item.get("new_chunk") or {}).get("chunk_id") or "")
        return cid != target_id

    attn = ban_luu.get("attention_required") or {}
    groups = (ban_luu.get("review_batch") or {}).get("groups") or {}
    for key in ("OCR_REVIEW", "UPDATE_REPLACE", "EXPIRE", "SKIPPED", "NEW"):
        if isinstance(groups.get(key), list):
            groups[key] = [it for it in groups[key] if _keep(it)]
        if isinstance(attn.get(key), list):
            attn[key] = [it for it in attn[key] if _keep(it)]

    if isinstance(ban_luu.get("auto_pass"), list):
        ban_luu["auto_pass"] = [it for it in ban_luu["auto_pass"] if _keep(it)]

    # Cập nhật lại bộ đếm total_attention
    attn["total_attention"] = (
        len(attn.get("OCR_REVIEW") or [])
        + len(attn.get("UPDATE_REPLACE") or [])
        + len(attn.get("EXPIRE") or [])
        + len(attn.get("SKIPPED") or [])
        + len(attn.get("validation_errors") or [])
    )

    ban_luu["new_parent_chunks"] = parents_after
    ban_luu["new_semantic_chunks"] = sem_after

    removed_parents = len(parents_before) - len(parents_after)
    removed_semantics = len(sem_before) - len(sem_after)
    if removed_parents == 0 and removed_semantics == 0:
        raise KeyError(f"Không tìm thấy chunk '{target_id}' trong lô chờ duyệt.")

    return {
        "chunk_id": target_id,
        "removed_parents": removed_parents,
        "removed_semantics": removed_semantics,
    }


def fetch_raw_chunk_payload(store: Any, chunk_id: str) -> dict[str, Any] | None:
    """Đọc payload gốc của bất kỳ điểm nào (Parent hoặc Semantic) từ Qdrant."""
    from legal_chunker import tao_uuid5_tu_chunk_id

    pts = store.client.retrieve(
        collection_name=store.collection_name,
        ids=[tao_uuid5_tu_chunk_id(chunk_id)],
        with_payload=True,
        with_vectors=False,
    )
    if not pts or not pts[0].payload:
        return None
    return dict(pts[0].payload)


def validate_chunk_for_upsert(payload: dict[str, Any], is_semantic: bool) -> dict[str, Any]:
    """Lọc đúng 13 field (Parent) hoặc 5 field (Semantic) trước khi upsert lên Qdrant."""
    allowed = SEMANTIC_REQUIRED_KEYS if is_semantic else PARENT_REQUIRED_KEYS
    clean = {k: payload[k] for k in allowed if k in payload}
    if set(clean.keys()) != allowed:
        missing = sorted(allowed - set(clean.keys()))
        raise ValueError(f"Chunk thiếu trường bắt buộc: {missing}")
    return clean
