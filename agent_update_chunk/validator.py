"""Bộ kiểm định cứng & tổng hợp Danh sách kiểm duyệt 4 nhóm (ReviewBatch) cho Human.

Nhiệm vụ của module này (Node 4 - trước khi gọi interrupt()):
1. Xác minh 100% Parent Chunk mới đủ đúng 13 field và Semantic Chunk mới đủ đúng 5 field.
2. Chống tự trỏ (target == new), chống vòng lặp replaced_by_chunk_id (tối đa max_ref_hops),
   và xác minh mọi target_old_chunk_id đều tồn tại thật trong kho.
3. Bảo vệ 2 lớp theo ngày hiệu lực (effective_date > today_iso -> tự ép expiry_mode='scheduled').
4. Gom toàn bộ kết quả thành gói ReviewBatch gồm 4 nhóm rõ ràng cho Human duyệt hàng loạt:
   - NEW            : Chunk dự kiến thêm mới (chưa có trong CSDL)
   - UPDATE_REPLACE : Chunk đã có + cập nhật/bổ sung (hiển thị song song Cũ <-> Mới)
   - EXPIRE         : Chunk hết hiệu lực + khối expiry_settings chi tiết
   - SKIPPED        : Chunk trùng content_sha256 (chỉ tham khảo)
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Thêm thư mục ingestion_chunk vào sys.path để dùng đúng hằng số schema 13/5 field
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_INGESTION_DIR = _PROJECT_ROOT / "ingestion_chunk"
if str(_INGESTION_DIR) not in sys.path:
    sys.path.insert(0, str(_INGESTION_DIR))

from legal_chunker import (
    PARENT_REQUIRED_KEYS,
    SEMANTIC_REQUIRED_KEYS,
    VALID_STATUSES,
    uoc_luong_token_bge_m3,
)
from store import chuan_hoa_so_hieu_thanh_slug, trich_so_hieu_tu_ten_luat


# Múi giờ Việt Nam (UTC+7) phục vụ sinh batch_id rõ ràng theo ngày giờ địa phương
_VN_TZ = timezone(timedelta(hours=7))


def _cat_xem_truoc(van_ban: str, do_dai: int = 320) -> str:
    """Cắt ngắn nội dung hiển thị xem trước trên giao diện duyệt Human."""
    sach = re.sub(r"\s+", " ", str(van_ban or "")).strip()
    if len(sach) <= do_dai:
        return sach
    # Cú pháp [:do_dai] lấy từ ký tự đầu tiên (vị trí 0) đến trước vị trí do_dai
    return sach[:do_dai] + "..."


def _kiem_tra_vong_lap_thay_the(
    old_chunk_id: str,
    new_chunk_id: str,
    store: Any,
    max_hops: int = 3,
) -> str | None:
    """Kiểm tra liên kết old_chunk_id -> new_chunk_id có gây tự trỏ hoặc vòng lặp hay không."""
    if old_chunk_id == new_chunk_id:
        return f"Lỗi tự trỏ replaced_by_chunk_id: '{old_chunk_id}' -> '{new_chunk_id}'."

    # Đi theo chuỗi replaced_by_chunk_id bắt đầu từ new_chunk_id (nếu new_chunk_id đã từng có trong kho)
    da_tham: set[str] = {old_chunk_id}
    hien_tai: str | None = new_chunk_id
    so_buoc = 0

    while hien_tai is not None and so_buoc <= max_hops:
        if hien_tai in da_tham:
            return f"Phát hiện vòng lặp replaced_by_chunk_id khi nối '{old_chunk_id}' -> '{new_chunk_id}'."
        da_tham.add(hien_tai)
        ban_ghi = store.get_parent_silent(hien_tai)
        if ban_ghi is None:
            break
        hien_tai = ban_ghi.get("replaced_by_chunk_id")
        so_buoc += 1

    if so_buoc > max_hops:
        return f"Chuỗi replaced_by_chunk_id vượt quá giới hạn {max_hops} bước tại '{old_chunk_id}'."
    return None


def kiem_tra_schema_chunk_moi(
    new_parent_chunks: list[dict[str, Any]],
    new_semantic_chunks: list[dict[str, Any]],
) -> list[str]:
    """Kiểm tra nghiêm ngặt hợp đồng 13 field Parent / 5 field Semantic cho toàn bộ chunk mới."""
    cac_loi: list[str] = []
    tap_parent_id: set[str] = set()

    # Kiểm tra từng Parent Chunk mới
    for p in new_parent_chunks:
        cid = str(p.get("chunk_id") or "<thiếu chunk_id>")
        cac_khoa = set(p.keys())
        if cac_khoa != PARENT_REQUIRED_KEYS:
            thua = sorted(cac_khoa - PARENT_REQUIRED_KEYS)
            thieu = sorted(PARENT_REQUIRED_KEYS - cac_khoa)
            cac_loi.append(f"Parent '{cid}' sai hợp đồng 13 field (thừa={thua}, thiếu={thieu}).")
            continue
        if p["status"] not in VALID_STATUSES:
            cac_loi.append(f"Parent '{cid}' có status không hợp lệ: '{p['status']}'.")
        if len(str(p["content_sha256"])) != 64:
            cac_loi.append(f"Parent '{cid}' có content_sha256 không đủ 64 ký tự hex.")
        tap_parent_id.add(cid)

    # Kiểm tra từng Semantic Chunk mới
    for s in new_semantic_chunks:
        sid = str(s.get("chunk_id") or "<thiếu chunk_id>")
        cac_khoa = set(s.keys())
        if cac_khoa != SEMANTIC_REQUIRED_KEYS:
            thua = sorted(cac_khoa - SEMANTIC_REQUIRED_KEYS)
            thieu = sorted(SEMANTIC_REQUIRED_KEYS - cac_khoa)
            cac_loi.append(f"Semantic '{sid}' sai hợp đồng 5 field (thừa={thua}, thiếu={thieu}).")
            continue
        if s["parent_chunk_id"] not in tap_parent_id:
            cac_loi.append(f"Semantic '{sid}' trỏ tới parent_chunk_id không nằm trong lô mới: '{s['parent_chunk_id']}'.")

    return cac_loi


def _xac_dinh_expiry_mode(effective_date: str | None, today_iso: str, action_type: str) -> str:
    """Quyết định chế độ hết hiệu lực mặc định: immediate (tắt ngay) hay scheduled (hẹn ngày)."""
    # Nếu DeepSeek đã chủ động đánh dấu DEFER_PENDING_EFFECTIVE -> chắc chắn hẹn ngày
    if action_type == "DEFER_PENDING_EFFECTIVE":
        return "scheduled"
    # Lớp bảo vệ thứ 2: tự so sánh chuỗi YYYY-MM-DD để không bao giờ tắt sớm luật chưa đến ngày hiệu lực
    if effective_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", effective_date):
        if effective_date > today_iso:
            return "scheduled"
    return "immediate"


def build_review_batch(
    new_so_hieu: str,
    new_original_law_name: str,
    document_effective_date: str,
    today_iso: str,
    new_parent_chunks: list[dict[str, Any]],
    new_semantic_chunks: list[dict[str, Any]],
    direct_new_ids: list[str],
    duplicate_chunks: list[dict[str, Any]],
    proposed_actions: list[dict[str, Any]],
    store: Any,
    max_ref_hops: int = 3,
    ocr_results: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Kiểm định toàn bộ UpdateAction và đóng gói ReviewBatch (NEW / UPDATE_REPLACE / EXPIRE / OCR_REVIEW / SKIPPED)."""
    cac_loi = kiem_tra_schema_chunk_moi(new_parent_chunks, new_semantic_chunks)
    ban_do_ocr = ocr_results or {}  # Nếu None thì dùng dict rỗng

    # Tạo bản đồ tra cứu nhanh Parent theo chunk_id và đếm số Semantic con theo từng Parent
    ban_do_parent_moi: dict[str, dict[str, Any]] = {}
    for p in new_parent_chunks:
        ban_do_parent_moi[p["chunk_id"]] = p

    dem_semantic_con: dict[str, int] = {}
    for s in new_semantic_chunks:
        pid = s["parent_chunk_id"]
        dem_semantic_con[pid] = dem_semantic_con.get(pid, 0) + 1

    # Tập các chunk trùng SHA-256 (sẽ đưa vào nhóm SKIPPED)
    tap_trung_id: set[str] = set()
    nhom_skipped: list[dict[str, Any]] = []
    for chi_so, dup in enumerate(duplicate_chunks, start=1):
        new_cid = str(dup.get("new_chunk_id") or "")
        tap_trung_id.add(new_cid)
        nhom_skipped.append(
            {
                # Cú pháp :02d định dạng số thứ tự đủ 2 chữ số (VD: 1 -> 01)
                "review_id": f"rev-skip-{chi_so:02d}",
                "selected": False,
                "new_chunk_id": new_cid,
                "existing_chunk_id": str(dup.get("existing_chunk_id") or ""),
                "law_clause_title": str(dup.get("law_clause_title") or ""),
                "content_sha256": str(dup.get("content_sha256") or ""),
                "reason": "Trùng 100% content_sha256 với chunk đã có trong CSDL — không cần nạp lại.",
            }
        )

    nhom_update_replace: list[dict[str, Any]] = []
    nhom_expire: list[dict[str, Any]] = []
    tap_new_da_vao_update: set[str] = set()
    tap_expire_trung_khoa: set[tuple[str, str, tuple[str, ...]]] = set()

    # Duyệt từng hành động mà DeepSeek đã đề xuất qua submit_update_actions
    for act in proposed_actions:
        loai = str(act.get("action") or "")
        new_cid = str(act.get("new_chunk_id") or "").strip()
        old_ids_tho = list(act.get("target_old_chunk_ids") or [])
        target_law_code = str(act.get("target_law_code") or "").strip()
        ngay_hl = str(act.get("effective_date") or document_effective_date or "").strip()
        confidence = float(act.get("confidence", 0.9))
        reason = str(act.get("reason") or "").strip()

        if new_cid not in ban_do_parent_moi:
            cac_loi.append(f"Bỏ qua action '{loai}': new_chunk_id '{new_cid}' không thuộc danh sách chunk mới.")
            continue

        # Bỏ qua nếu chunk mới này đã bị nhận diện trùng SHA-256
        if new_cid in tap_trung_id:
            continue

        new_chunk = ban_do_parent_moi[new_cid]

        # Nhánh 1: Sửa đổi / thay thế chunk cũ (UPDATE_REPLACE)
        if loai in ("REPLACE_FULL_ARTICLE", "AMEND_PARTIAL_ATTACH_REF"):
            # Nếu văn bản sửa đổi CHƯA TỚI ngày hiệu lực -> hạ cấp cảnh báo (chưa tắt cũ ngay)
            if ngay_hl and re.fullmatch(r"\d{4}-\d{2}-\d{2}", ngay_hl) and ngay_hl > today_iso:
                cac_loi.append(
                    f"Cảnh báo hiệu lực tương lai ({ngay_hl} > {today_iso}) cho {loai} trên {new_cid}."
                )

            cac_chunk_cu_hop_le: list[dict[str, Any]] = []
            for oid in old_ids_tho:
                chunk_cu = store.get_parent_silent(oid)
                if chunk_cu is None:
                    cac_loi.append(f"Action {loai} ({new_cid}): target_old_chunk_id '{oid}' không tồn tại trong kho.")
                    continue
                if loai == "REPLACE_FULL_ARTICLE":
                    loi_vong = _kiem_tra_vong_lap_thay_the(oid, new_cid, store, max_hops=max_ref_hops)
                    if loi_vong:
                        cac_loi.append(loi_vong)
                        continue
                cac_chunk_cu_hop_le.append(
                    {
                        "chunk_id": chunk_cu["chunk_id"],
                        "original_law_name": chunk_cu["original_law_name"],
                        "law_clause_title": chunk_cu["law_clause_title"],
                        "current_status": chunk_cu["status"],
                        "issue_date": chunk_cu["issue_date"],
                        "text_preview": _cat_xem_truoc(chunk_cu["text"], 360),
                        "full_text": chunk_cu["text"],
                    }
                )

            if not cac_chunk_cu_hop_le:
                # Nếu không có target cũ hợp lệ nào -> giữ chunk mới rơi vào nhóm NEW để không mất dữ liệu
                continue

            tap_new_da_vao_update.add(new_cid)
            nhom_update_replace.append(
                {
                    # Cú pháp :02d định dạng số thứ tự đủ 2 chữ số
                    "review_id": f"rev-upd-{len(nhom_update_replace) + 1:02d}",
                    "selected": True,
                    "recommended_mode": loai,
                    "allowed_modes": ["REPLACE_FULL_ARTICLE", "AMEND_PARTIAL_ATTACH_REF", "INSERT_NEW"],
                    "effective_date": ngay_hl or None,
                    "new_chunk": {
                        "chunk_id": new_chunk["chunk_id"],
                        "original_law_name": new_chunk["original_law_name"],
                        "law_clause_title": new_chunk["law_clause_title"],
                        "semantic_children_count": dem_semantic_con.get(new_cid, 0),
                        "est_bge_tokens": uoc_luong_token_bge_m3(new_chunk["text"]),
                        "text_preview": _cat_xem_truoc(new_chunk["text"], 360),
                        "full_text": new_chunk["text"],
                    },
                    "old_chunks": cac_chunk_cu_hop_le,
                    "confidence": round(confidence, 2),
                    "reason": reason,
                }
            )
            continue

        # Nhánh 2: Hết hiệu lực ngay hoặc hẹn ngày (EXPIRE kèm khối expiry_settings chi tiết)
        if loai in ("EXPIRE_EXISTING", "DEFER_PENDING_EFFECTIVE"):
            scope = str(act.get("expiry_scope") or "").strip()
            if scope not in ("full_law", "specific_articles"):
                # Tự suy luận an toàn nếu LLM để trống expiry_scope
                scope = "full_law" if (target_law_code and not old_ids_tho) else "specific_articles"

            cac_parent_bi_tat: list[dict[str, Any]] = []
            if scope == "full_law" and target_law_code:
                # Tự mở rộng đủ 100% Parent đang còn hiệu lực của văn bản bị thay thế
                cac_parent_bi_tat = store.list_by_law_code(target_law_code, include_expired=False)
            else:
                for oid in old_ids_tho:
                    chunk_cu = store.get_parent_silent(oid)
                    if chunk_cu is None:
                        cac_loi.append(f"Action {loai} ({new_cid}): target_old_chunk_id '{oid}' không tồn tại.")
                        continue
                    if chunk_cu.get("status") != "expired":
                        cac_parent_bi_tat.append(chunk_cu)

            if not cac_parent_bi_tat:
                cac_loi.append(
                    f"Action {loai} ({new_cid}): không tìm thấy chunk active nào của '{target_law_code or old_ids_tho}' để tắt."
                )
                continue

            # Nếu target_law_code còn trống thì trích từ chunk cũ đầu tiên
            if not target_law_code:
                target_law_code = trich_so_hieu_tu_ten_luat(cac_parent_bi_tat[0].get("original_law_name", ""))

            # List comprehension trích danh sách chunk_id các Parent bị tắt và khử trùng lặp
            ds_parent_id_tat = sorted(list({p["chunk_id"] for p in cac_parent_bi_tat}))
            khoa_chong_trung = (scope, chuan_hoa_so_hieu_thanh_slug(target_law_code), tuple(ds_parent_id_tat))
            if khoa_chong_trung in tap_expire_trung_khoa:
                continue
            tap_expire_trung_khoa.add(khoa_chong_trung)

            # Đếm toàn bộ Semantic Chunk con và tìm các liên kết ngược (incoming replaced_by_chunk_id)
            tong_semantic_bi_tat = 0
            cac_incoming_links: list[str] = []
            for pid in ds_parent_id_tat:
                tong_semantic_bi_tat += len(store.list_children_semantics(pid))
                for incoming in store.find_incoming_replacements(pid):
                    cac_incoming_links.append(incoming["chunk_id"])

            che_do_het_hl = _xac_dinh_expiry_mode(ngay_hl, today_iso, loai)
            # Xác định cách xử lý liên kết ngược mặc định
            xu_ly_lien_ket = "repoint_to_replacement" if new_so_hieu else "mark_expired_notice"

            nhom_expire.append(
                {
                    "review_id": f"rev-exp-{len(nhom_expire) + 1:02d}",
                    "selected": True,
                    "source_new_chunk_id": new_cid,
                    "target_law_code": target_law_code,
                    "affected_parent_count": len(ds_parent_id_tat),
                    "affected_semantic_count": tong_semantic_bi_tat,
                    "target_old_chunk_ids": ds_parent_id_tat,
                    # Cú pháp [:5] lấy tối đa 5 tiêu đề mẫu cho giao diện xem nhanh
                    "affected_titles_sample": [p["law_clause_title"] for p in cac_parent_bi_tat[:5]],
                    "incoming_link_chunk_ids": sorted(list(set(cac_incoming_links))),
                    "confidence": round(confidence, 2),
                    # Khối cài đặt hết hiệu lực chi tiết đúng 6 trường theo đặc tả Mục 6.2
                    "expiry_settings": {
                        "expiry_mode": che_do_het_hl,
                        "effective_date": ngay_hl or today_iso,
                        "scope": scope,
                        "propagate_to_semantics": True,
                        "handle_incoming_links": xu_ly_lien_ket,
                        "expiry_reason": reason or f"Hết hiệu lực theo {new_so_hieu}.",
                    },
                }
            )
            continue

    # Nhóm OCR_REVIEW: các chunk có lỗi chính tả / xót chữ do OCR -> CHẶN không tự nạp vào DB (selected=False)
    nhom_ocr_review: list[dict[str, Any]] = []
    tap_ocr_loi_id: set[str] = set()
    for p in new_parent_chunks:
        cid = p["chunk_id"]
        if cid in tap_trung_id:
            continue
        kq_ocr = ban_do_ocr.get(cid)
        if kq_ocr and kq_ocr.get("has_ocr_error"):
            tap_ocr_loi_id.add(cid)
            nhom_ocr_review.append(
                {
                    # Cú pháp :02d định dạng số thứ tự đủ 2 chữ số
                    "review_id": f"rev-ocr-{len(nhom_ocr_review) + 1:02d}",
                    "selected": False,  # Mặc định KHÔNG nạp vào Qdrant DB
                    "blocked_from_db": True,
                    "new_chunk_id": cid,
                    "law_clause_title": p["law_clause_title"],
                    "original_law_name": p["original_law_name"],
                    "semantic_children_count": dem_semantic_con.get(cid, 0),
                    "severity": str(kq_ocr.get("severity") or "medium"),
                    "error_types": list(kq_ocr.get("error_types") or []),
                    "snippets": list(kq_ocr.get("snippets") or []),
                    "reason": str(kq_ocr.get("reason") or "Phát hiện lỗi chính tả / xót chữ OCR."),
                    "checked_by": str(kq_ocr.get("checked_by") or ""),
                    "text_preview": _cat_xem_truoc(p["text"], 300),
                }
            )

    # Nhóm 1 (NEW): Toàn bộ Parent Chunk mới chưa trùng hash, KHÔNG lỗi OCR và chưa thuộc UPDATE_REPLACE
    nhom_new: list[dict[str, Any]] = []
    tap_uu_tien_direct = set(direct_new_ids)
    for p in new_parent_chunks:
        cid = p["chunk_id"]
        if cid in tap_trung_id or cid in tap_new_da_vao_update or cid in tap_ocr_loi_id:
            continue
        nguon_phan_loai = (
            "direct_new_rule" if cid in tap_uu_tien_direct else "analyzed_by_deepseek"
        )  # Toán tử if/else rút gọn ghi chú nguồn gốc xếp vào nhóm NEW
        nhom_new.append(
            {
                "review_id": f"rev-new-{len(nhom_new) + 1:02d}",
                "selected": True,
                "new_chunk_id": cid,
                "law_clause_title": p["law_clause_title"],
                "original_law_name": p["original_law_name"],
                "issue_date": p["issue_date"],
                "semantic_children_count": dem_semantic_con.get(cid, 0),
                "est_bge_tokens": uoc_luong_token_bge_m3(p["text"]),
                "classification_source": nguon_phan_loai,
                "text_preview": _cat_xem_truoc(p["text"], 300),
            }
        )

    # Tạo mã batch_id duy nhất theo ngày + slug số hiệu văn bản (phục vụ rollback nguyên lô)
    ngay_ngan = today_iso.replace("-", "") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", today_iso) else datetime.now(_VN_TZ).strftime("%Y%m%d")
    slug_luat = chuan_hoa_so_hieu_thanh_slug(new_so_hieu or "van-ban-moi")
    batch_id = f"upd-{ngay_ngan}-{slug_luat}"

    review_batch = {
        "batch_id": batch_id,
        "new_document": {
            "so_hieu": new_so_hieu,
            "original_law_name": new_original_law_name,
            "effective_date": document_effective_date or None,
            "today_iso": today_iso,
        },
        "summary_counts": {
            "new_count": len(nhom_new),
            "update_replace_count": len(nhom_update_replace),
            "expire_count": len(nhom_expire),
            "ocr_review_count": len(nhom_ocr_review),
            "skipped_count": len(nhom_skipped),
        },
        "groups": {
            "NEW": nhom_new,
            "UPDATE_REPLACE": nhom_update_replace,
            "EXPIRE": nhom_expire,
            "OCR_REVIEW": nhom_ocr_review,
            "SKIPPED": nhom_skipped,
        },
    }
    return (review_batch, cac_loi)
