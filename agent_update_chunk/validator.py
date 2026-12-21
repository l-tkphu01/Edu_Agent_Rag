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
import uuid
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Thêm thư mục gốc dự án và ingestion_chunk vào sys.path để dùng tiện ích chung & hằng số schema 13/5 field
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_INGESTION_DIR = _PROJECT_ROOT / "ingestion_chunk"
# Duyệt từng đường dẫn cần thiết để bảo đảm import ổn định
for _duong_dan in (str(_PROJECT_ROOT), str(_INGESTION_DIR)):
    if _duong_dan not in sys.path:
        sys.path.insert(0, _duong_dan)

from agent_node.backend_utils import parse_iso_date_strict
from form_extractor import kiem_tra_hop_dong_form_chunks
from legal_chunker import (
    PARENT_REQUIRED_KEYS,
    SEMANTIC_REQUIRED_KEYS,
    VALID_STATUSES,
    uoc_luong_token_bge_m3,
)
from store import chuan_hoa_so_hieu_thanh_slug, trich_so_hieu_tu_ten_luat
from tools import ALLOWED_ACTIONS


# Múi giờ Việt Nam (UTC+7) phục vụ sinh batch_id rõ ràng theo ngày giờ địa phương
_VN_TZ = timezone(timedelta(hours=7))

# Biểu thức kiểm tra đúng 64 ký tự thập lục phân (hex) chuẩn SHA-256
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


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
    batch_edges: dict[str, str] | None = None,
) -> str | None:
    """Kiểm tra liên kết old_chunk_id -> new_chunk_id trên đồ thị hợp nhất (store + cùng batch).

    Phát hiện đầy đủ:
    - Tự trỏ (A -> A).
    - Vòng lặp với cạnh đã có trong kho HOẶC vòng lặp nội bộ trong cùng batch (A -> B và B -> A).
    - Độ sâu chuỗi vượt quá max_hops khi cộng cả chuỗi ngược phía trước (incoming) + cạnh mới + chuỗi tiến phía sau (forward).
    """
    # Chặn ngay lỗi tự trỏ chính mình
    if old_chunk_id == new_chunk_id:
        return f"Lỗi tự trỏ replaced_by_chunk_id: '{old_chunk_id}' -> '{new_chunk_id}'."

    # Toán tử 'or {}' chuẩn hóa bảng cạnh đã chấp nhận trong cùng batch
    canh_batch = batch_edges or {}

    def _lay_canh_ra(cid: str) -> str | None:
        """Lấy đỉnh kế tiếp của cid trong đồ thị hợp nhất (ưu tiên cạnh mới cùng batch)."""
        # Nếu cùng batch đã gán cạnh ra cho cid thì ưu tiên cạnh đó
        if cid in canh_batch:
            return canh_batch[cid]
        ban_ghi = store.get_parent_silent(cid)
        if ban_ghi is None:
            return None
        return ban_ghi.get("replaced_by_chunk_id")

    def _lay_cac_canh_vao(cid: str) -> list[str]:
        """Lấy toàn bộ các đỉnh nguồn đang trỏ trực tiếp tới cid trong đồ thị hợp nhất."""
        cac_nguon: set[str] = set()
        # Thu thập các cạnh ngược đang tồn tại trong kho (nếu chưa bị cạnh cùng batch ghi đè sang đích khác)
        for muc in store.find_incoming_replacements(cid):
            src = str(muc.get("chunk_id") or "")
            if src and _lay_canh_ra(src) == cid:
                cac_nguon.add(src)
        # Bổ sung các cạnh ngược mới sinh trong cùng batch
        for src, dst in canh_batch.items():
            if dst == cid:
                cac_nguon.add(src)
        return sorted(cac_nguon)

    # Bước 1: Duyệt tiến từ new_chunk_id trên đồ thị hợp nhất để chặn vòng lặp và tính forward_hops
    da_tham: set[str] = {old_chunk_id}
    hien_tai: str | None = new_chunk_id
    forward_hops = 0

    # Vòng lặp đi theo chuỗi replaced_by_chunk_id về phía trước
    while hien_tai is not None:
        # Nếu quay lại một đỉnh đã đi qua (bao gồm old_chunk_id) -> phát hiện vòng lặp
        if hien_tai in da_tham:
            return f"Phát hiện vòng lặp replaced_by_chunk_id khi nối '{old_chunk_id}' -> '{new_chunk_id}'."
        da_tham.add(hien_tai)
        tiep = _lay_canh_ra(hien_tai)
        if tiep is None:
            break
        forward_hops += 1
        # Nếu tổng độ dài (1 cạnh mới + forward_hops) đã vượt trần thì báo lỗi sớm
        if (1 + forward_hops) > max_hops:
            return f"Chuỗi replaced_by_chunk_id vượt quá giới hạn {max_hops} bước tại '{old_chunk_id}'."
        hien_tai = tiep

    # Bước 2: Duyệt ngược (BFS) từ old_chunk_id qua find_incoming_replacements + canh_batch để tính incoming_hops
    hang_doi: deque[tuple[str, int, set[str]]] = deque([(old_chunk_id, 0, {old_chunk_id})])
    max_incoming_hops = 0

    # Vòng lặp duyệt toàn bộ chuỗi tiền nhiệm trỏ tới old_chunk_id
    while hang_doi:
        nut, do_sau, duong_da_di = hang_doi.popleft()
        for truoc in _lay_cac_canh_vao(nut):
            # Nếu đỉnh tiền nhiệm chính là new_chunk_id hoặc đã có trên đường đi -> tạo vòng lặp
            if truoc == new_chunk_id or truoc in duong_da_di:
                return f"Phát hiện vòng lặp replaced_by_chunk_id khi nối '{old_chunk_id}' -> '{new_chunk_id}'."
            do_sau_moi = do_sau + 1
            if do_sau_moi > max_incoming_hops:
                max_incoming_hops = do_sau_moi
            # Kiểm tra tổng chiều dài chuỗi = incoming + 1 (cạnh mới) + forward
            if (do_sau_moi + 1 + forward_hops) > max_hops:
                return (
                    f"Chuỗi replaced_by_chunk_id vượt quá giới hạn {max_hops} bước tại '{old_chunk_id}' "
                    f"(incoming={do_sau_moi}, forward={forward_hops})."
                )
            hang_doi.append((truoc, do_sau_moi, duong_da_di | {truoc}))

    # Kiểm tra tổng cuối cùng sau khi gom đủ cả hai chiều
    if (max_incoming_hops + 1 + forward_hops) > max_hops:
        return f"Chuỗi replaced_by_chunk_id vượt quá giới hạn {max_hops} bước tại '{old_chunk_id}'."
    return None


def _kiem_tra_xung_dot_target(
    old_chunk_id: str,
    new_action: str,
    new_chunk_id: str,
    target_actions_map: dict[str, list[tuple[str, str]]],
) -> str | None:
    """Phát hiện xung đột khi cùng 1 target_old_chunk_id nhận >= 2 hành động đụng độ trong cùng batch."""
    da_co = target_actions_map.get(old_chunk_id) or []  # Toán tử 'or []' lấy danh sách rỗng nếu chưa có hành động nào
    # Duyệt các hành động đã ghi nhận trước đó trên cùng target_old_chunk_id
    for prev_action, prev_new_cid in da_co:
        # Chỉ cho phép đồng thời nhiều AMEND_PARTIAL_ATTACH_REF (cùng giữ active & nối thêm law_references)
        if prev_action == "AMEND_PARTIAL_ATTACH_REF" and new_action == "AMEND_PARTIAL_ATTACH_REF":
            continue
        return (
            f"Xung đột hành động trên cùng target_old_chunk_id '{old_chunk_id}': "
            f"đã có {prev_action} ({prev_new_cid}), không thể áp dụng thêm {new_action} ({new_chunk_id})."
        )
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
        # Chống crash khi phần tử không phải dict
        if not isinstance(p, dict):
            cac_loi.append(f"Parent chunk sai kiểu dữ liệu (kỳ vọng dict, nhận {type(p).__name__}).")
            continue
        # Toán tử 'or' thay giá trị thiếu/rỗng bằng nhãn mô tả rõ ràng
        cid = str(p.get("chunk_id") or "<thiếu chunk_id>")
        cac_khoa = set(p.keys())
        if cac_khoa != PARENT_REQUIRED_KEYS:
            thua = sorted(cac_khoa - PARENT_REQUIRED_KEYS)
            thieu = sorted(PARENT_REQUIRED_KEYS - cac_khoa)
            cac_loi.append(f"Parent '{cid}' sai hợp đồng 13 field (thừa={thua}, thiếu={thieu}).")
            continue
        if p["status"] not in VALID_STATUSES:
            cac_loi.append(f"Parent '{cid}' có status không hợp lệ: '{p['status']}'.")
        # Kiểm tra content_sha256 phải đúng 64 ký tự hex [0-9a-fA-F]
        if not _SHA256_HEX_RE.fullmatch(str(p["content_sha256"])):
            cac_loi.append(f"Parent '{cid}' có content_sha256 không đúng định dạng 64 ký tự hex.")
        tap_parent_id.add(cid)

    # Kiểm tra từng Semantic Chunk mới
    for s in new_semantic_chunks:
        # Chống crash khi phần tử không phải dict
        if not isinstance(s, dict):
            cac_loi.append(f"Semantic chunk sai kiểu dữ liệu (kỳ vọng dict, nhận {type(s).__name__}).")
            continue
        sid = str(s.get("chunk_id") or "<thiếu chunk_id>")
        cac_khoa = set(s.keys())
        if cac_khoa != SEMANTIC_REQUIRED_KEYS:
            thua = sorted(cac_khoa - SEMANTIC_REQUIRED_KEYS)
            thieu = sorted(SEMANTIC_REQUIRED_KEYS - cac_khoa)
            cac_loi.append(f"Semantic '{sid}' sai hợp đồng 5 field (thừa={thua}, thiếu={thieu}).")
            continue
        if s["status"] not in VALID_STATUSES:
            cac_loi.append(f"Semantic '{sid}' có status không hợp lệ: '{s['status']}'.")
        if not _SHA256_HEX_RE.fullmatch(str(s["content_sha256"])):
            cac_loi.append(f"Semantic '{sid}' có content_sha256 không đúng định dạng 64 ký tự hex.")
        if s["parent_chunk_id"] not in tap_parent_id:
            cac_loi.append(f"Semantic '{sid}' trỏ tới parent_chunk_id không nằm trong lô mới: '{s['parent_chunk_id']}'.")

    return cac_loi


def _xac_dinh_expiry_mode(effective_date: str | None, today_iso: str, action_type: str) -> str:
    """Quyết định chế độ hết hiệu lực mặc định bằng parse_iso_date_strict: immediate hay scheduled."""
    # Kiểm tra nghiêm ngặt ngày hôm nay trước khi so sánh lịch
    ngay_hom_nay = parse_iso_date_strict(today_iso)

    # Nếu có ngày hiệu lực thì bắt buộc kiểm tra hợp lệ trên lịch Gregorian (ném ValueError nếu sai)
    ngay_hl_date: date | None = None
    if effective_date and str(effective_date).strip():
        ngay_hl_date = parse_iso_date_strict(effective_date)

    # Nếu DeepSeek đã chủ động đánh dấu DEFER_PENDING_EFFECTIVE -> chắc chắn hẹn ngày
    if action_type == "DEFER_PENDING_EFFECTIVE":
        return "scheduled"
    # Lớp bảo vệ thứ 2: so sánh đối tượng date chuẩn để không bao giờ tắt sớm luật chưa đến ngày hiệu lực
    if ngay_hl_date is not None and ngay_hl_date > ngay_hom_nay:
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
    new_form_chunks: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Kiểm định toàn bộ UpdateAction và đóng gói ReviewBatch (NEW / FORM_TEMPLATE / UPDATE_REPLACE / EXPIRE / OCR_REVIEW / SKIPPED)."""
    cac_loi = kiem_tra_schema_chunk_moi(new_parent_chunks, new_semantic_chunks)
    ds_form_moi = list(new_form_chunks or [])
    if ds_form_moi:
        cac_loi.extend(kiem_tra_hop_dong_form_chunks(ds_form_moi))
    ban_do_ocr = ocr_results or {}  # Toán tử 'or {}' tránh None khi không bật kiểm tra OCR

    # Kiểm tra nghiêm ngặt today_iso bằng parse_iso_date_strict (ghi lỗi nếu sai, dùng ngày hiện tại làm mốc an toàn)
    try:
        ngay_hom_nay_date = parse_iso_date_strict(today_iso)
        today_iso_hop_le = ngay_hom_nay_date.isoformat()
    except ValueError as err:
        cac_loi.append(f"today_iso không hợp lệ ({today_iso!r}): {err}")
        ngay_hom_nay_date = datetime.now(_VN_TZ).date()
        today_iso_hop_le = ngay_hom_nay_date.isoformat()

    # Tạo bản đồ tra cứu nhanh Parent theo chunk_id và đếm số Semantic con theo từng Parent (dùng .get() chống KeyError)
    ban_do_parent_moi: dict[str, dict[str, Any]] = {}
    # Duyệt từng Parent Chunk và bỏ qua phần tử thiếu chunk_id (đã báo lỗi ở kiem_tra_schema_chunk_moi)
    for p in new_parent_chunks:
        if not isinstance(p, dict):
            continue
        cid_p = str(p.get("chunk_id") or "").strip()
        if cid_p:
            ban_do_parent_moi[cid_p] = p

    dem_semantic_con: dict[str, int] = {}
    # Đếm số Semantic con theo parent_chunk_id an toàn không crash khi thiếu khóa
    for s in new_semantic_chunks:
        if not isinstance(s, dict):
            continue
        pid = str(s.get("parent_chunk_id") or "").strip()
        if pid:
            dem_semantic_con[pid] = dem_semantic_con.get(pid, 0) + 1

    # Tập các chunk trùng SHA-256 (sẽ đưa vào nhóm SKIPPED)
    tap_trung_id: set[str] = set()
    nhom_skipped: list[dict[str, Any]] = []
    # Duyệt danh sách chunk trùng SHA-256 để lập nhóm SKIPPED
    for chi_so, dup in enumerate(duplicate_chunks, start=1):
        if not isinstance(dup, dict):
            continue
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

    # Xây dựng nhóm OCR_REVIEW TRƯỚC khi xử lý proposed_actions để chặn ngay hành động sửa Điều cũ từ chunk lỗi OCR
    nhom_ocr_review: list[dict[str, Any]] = []
    tap_ocr_loi_id: set[str] = set()
    # Duyệt từng Parent Chunk mới để tách các chunk bị gắn cờ lỗi OCR
    for p in new_parent_chunks:
        if not isinstance(p, dict):
            continue
        cid = str(p.get("chunk_id") or "").strip()
        if not cid or cid in tap_trung_id:
            continue
        kq_ocr = ban_do_ocr.get(cid)
        if isinstance(kq_ocr, dict) and kq_ocr.get("has_ocr_error"):
            tap_ocr_loi_id.add(cid)
            nhom_ocr_review.append(
                {
                    # Cú pháp :02d định dạng số thứ tự đủ 2 chữ số
                    "review_id": f"rev-ocr-{len(nhom_ocr_review) + 1:02d}",
                    "selected": False,  # Mặc định KHÔNG nạp vào Qdrant DB
                    "blocked_from_db": True,
                    "new_chunk_id": cid,
                    "law_clause_title": str(p.get("law_clause_title") or ""),
                    "original_law_name": str(p.get("original_law_name") or ""),
                    "semantic_children_count": dem_semantic_con.get(cid, 0),
                    "severity": str(kq_ocr.get("severity") or "medium"),
                    "error_types": list(kq_ocr.get("error_types") or []),
                    "snippets": list(kq_ocr.get("snippets") or []),
                    "reason": str(kq_ocr.get("reason") or "Phát hiện lỗi chính tả / xót chữ OCR."),
                    "checked_by": str(kq_ocr.get("checked_by") or ""),
                    "text_preview": _cat_xem_truoc(str(p.get("text") or ""), 300),
                }
            )

    nhom_update_replace: list[dict[str, Any]] = []
    nhom_expire: list[dict[str, Any]] = []
    tap_new_da_vao_update: set[str] = set()
    tap_expire_trung_khoa: set[tuple[str, str, tuple[str, ...]]] = set()
    # Đồ thị cạnh thay thế đã chấp nhận trong cùng batch để phát hiện vòng lặp A->B / B->A và quá max_ref_hops
    accepted_batch_edges: dict[str, str] = {}
    # Bản đồ theo dõi các hành động tác động lên cùng 1 target_old_chunk_id để chặn xung đột cùng batch
    target_actions_map: dict[str, list[tuple[str, str]]] = {}
    # Tập khử trùng lặp y hệt (action, new_cid, target_old_chunk_id) khi nhiều lô agent cùng báo lại
    tap_hanh_dong_trung_y_het: set[tuple[str, str, str]] = set()

    # Duyệt từng hành động mà DeepSeek đã đề xuất qua submit_update_actions
    for act in proposed_actions:
        if not isinstance(act, dict):
            cac_loi.append(f"Bỏ qua proposed_action sai kiểu (kỳ vọng dict, nhận {type(act).__name__}).")
            continue
        loai = str(act.get("action") or "").strip()
        new_cid = str(act.get("new_chunk_id") or "").strip()
        old_ids_tho = list(act.get("target_old_chunk_ids") or [])
        target_law_code = str(act.get("target_law_code") or "").strip()
        # Toán tử 'or' ưu tiên ngày hiệu lực riêng của action, nếu trống lấy ngày hiệu lực văn bản
        ngay_hl = str(act.get("effective_date") or document_effective_date or "").strip()
        # Đọc confidence an toàn, không crash TypeError khi confidence=None hoặc chuỗi lỗi
        raw_conf = act.get("confidence")
        if raw_conf is None:
            confidence = 0.9
        else:
            try:
                confidence = float(raw_conf)
            except (TypeError, ValueError):
                confidence = 0.9
        reason = str(act.get("reason") or "").strip()

        # Kiểm định action bắt buộc thuộc 6 loại ALLOWED_ACTIONS (không bỏ qua im lặng action lạ như NO_CHANGE)
        if loai not in ALLOWED_ACTIONS:
            cac_loi.append(
                f"Action không hợp lệ '{loai}' cho chunk '{new_cid}': chỉ chấp nhận {sorted(ALLOWED_ACTIONS)}."
            )
            continue

        if new_cid not in ban_do_parent_moi:
            cac_loi.append(f"Bỏ qua action '{loai}': new_chunk_id '{new_cid}' không thuộc danh sách chunk mới.")
            continue

        # Bỏ qua nếu chunk mới này đã bị nhận diện trùng SHA-256
        if new_cid in tap_trung_id:
            continue

        new_chunk = ban_do_parent_moi[new_cid]

        # Nhánh 1: Sửa đổi / thay thế chunk cũ (UPDATE_REPLACE)
        if loai in ("REPLACE_FULL_ARTICLE", "AMEND_PARTIAL_ATTACH_REF"):
            # Kiểm tra định dạng ngày hiệu lực nghiêm ngặt nếu có cung cấp
            if ngay_hl:
                try:
                    ngay_hl_date = parse_iso_date_strict(ngay_hl)
                    # Nếu văn bản sửa đổi CHƯA TỚI ngày hiệu lực -> cảnh báo để Admin cân nhắc
                    if ngay_hl_date > ngay_hom_nay_date:
                        cac_loi.append(
                            f"Cảnh báo hiệu lực tương lai ({ngay_hl} > {today_iso_hop_le}) cho {loai} trên {new_cid}."
                        )
                except ValueError:
                    cac_loi.append(
                        f"Action {loai} ({new_cid}): effective_date '{ngay_hl}' không hợp lệ (bắt buộc YYYY-MM-DD)."
                    )

            # Nếu chunk mới bị chặn OCR -> ghi cảnh báo và đặt selected=False để không vá Điều cũ thành con trỏ treo
            bi_chan_ocr = new_cid in tap_ocr_loi_id
            if bi_chan_ocr:
                cac_loi.append(
                    f"Cảnh báo OCR: chunk mới '{new_cid}' bị chặn do lỗi OCR -> đặt selected=False cho {loai} để bảo vệ Điều cũ."
                )

            cac_chunk_cu_hop_le: list[dict[str, Any]] = []
            # Duyệt từng target_old_chunk_id để kiểm định tồn tại, xung đột và vòng lặp/max_ref_hops
            for oid in old_ids_tho:
                khoa_trung = (loai, new_cid, str(oid))
                if khoa_trung in tap_hanh_dong_trung_y_het:
                    continue
                chunk_cu = store.get_parent_silent(oid)
                if chunk_cu is None:
                    cac_loi.append(f"Action {loai} ({new_cid}): target_old_chunk_id '{oid}' không tồn tại trong kho.")
                    continue
                # Kiểm tra đụng độ hành động trên cùng target_old_chunk_id trong cùng batch
                loi_xung_dot = _kiem_tra_xung_dot_target(oid, loai, new_cid, target_actions_map)
                if loi_xung_dot:
                    cac_loi.append(loi_xung_dot)
                    continue
                if loai == "REPLACE_FULL_ARTICLE":
                    loi_vong = _kiem_tra_vong_lap_thay_the(
                        oid,
                        new_cid,
                        store,
                        max_hops=max_ref_hops,
                        batch_edges=accepted_batch_edges,
                    )
                    if loi_vong:
                        cac_loi.append(loi_vong)
                        continue
                    # Ghi nhận cạnh mới vào đồ thị cùng batch ngay khi hợp lệ
                    accepted_batch_edges[oid] = new_cid

                target_actions_map.setdefault(oid, []).append((loai, new_cid))
                tap_hanh_dong_trung_y_het.add(khoa_trung)
                cac_chunk_cu_hop_le.append(
                    {
                        "chunk_id": str(chunk_cu.get("chunk_id") or ""),
                        "original_law_name": str(chunk_cu.get("original_law_name") or ""),
                        "law_clause_title": str(chunk_cu.get("law_clause_title") or ""),
                        "current_status": str(chunk_cu.get("status") or ""),
                        "issue_date": str(chunk_cu.get("issue_date") or ""),
                        "text_preview": _cat_xem_truoc(str(chunk_cu.get("text") or ""), 360),
                        "full_text": str(chunk_cu.get("text") or ""),
                    }
                )

            if not cac_chunk_cu_hop_le:
                # Nếu không có target cũ hợp lệ nào -> giữ chunk mới rơi vào nhóm NEW (hoặc OCR_REVIEW) để không mất dữ liệu
                continue

            tap_new_da_vao_update.add(new_cid)
            nhom_update_replace.append(
                {
                    # Cú pháp :02d định dạng số thứ tự đủ 2 chữ số
                    "review_id": f"rev-upd-{len(nhom_update_replace) + 1:02d}",
                    # Mặc định bỏ chọn (selected=False) nếu chunk mới đang bị chặn lỗi OCR
                    "selected": not bi_chan_ocr,
                    "blocked_by_ocr": bi_chan_ocr,
                    "recommended_mode": loai,
                    "allowed_modes": ["REPLACE_FULL_ARTICLE", "AMEND_PARTIAL_ATTACH_REF", "INSERT_NEW"],
                    "effective_date": ngay_hl or None,
                    "new_chunk": {
                        "chunk_id": str(new_chunk.get("chunk_id") or ""),
                        "original_law_name": str(new_chunk.get("original_law_name") or ""),
                        "law_clause_title": str(new_chunk.get("law_clause_title") or ""),
                        "semantic_children_count": dem_semantic_con.get(new_cid, 0),
                        "est_bge_tokens": uoc_luong_token_bge_m3(str(new_chunk.get("text") or "")),
                        "text_preview": _cat_xem_truoc(str(new_chunk.get("text") or ""), 360),
                        "full_text": str(new_chunk.get("text") or ""),
                    },
                    "old_chunks": cac_chunk_cu_hop_le,
                    "confidence": round(confidence, 2),
                    "reason": reason,
                }
            )
            continue

        # Nhánh 2: Hết hiệu lực ngay hoặc hẹn ngày (EXPIRE kèm khối expiry_settings chi tiết)
        if loai in ("EXPIRE_EXISTING", "DEFER_PENDING_EFFECTIVE"):
            # Kiểm định ngày hiệu lực NGHIÊM NGẶT trước khi cho vào nhóm EXPIRE (tuyệt đối không rơi về immediate!)
            if loai == "DEFER_PENDING_EFFECTIVE" and not ngay_hl:
                cac_loi.append(
                    f"Action {loai} ({new_cid}): thiếu effective_date bắt buộc (YYYY-MM-DD) -> từ chối xếp EXPIRE."
                )
                continue
            if ngay_hl:
                try:
                    parse_iso_date_strict(ngay_hl)
                except ValueError:
                    cac_loi.append(
                        f"Action {loai} ({new_cid}): effective_date '{ngay_hl}' không hợp lệ (bắt buộc YYYY-MM-DD trên lịch thật) -> từ chối xếp EXPIRE."
                    )
                    continue

            scope = str(act.get("expiry_scope") or "").strip()
            if scope not in ("full_law", "specific_articles"):
                # Tự suy luận an toàn nếu LLM để trống expiry_scope (toán tử if/else rút gọn)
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
                target_law_code = trich_so_hieu_tu_ten_luat(str(cac_parent_bi_tat[0].get("original_law_name") or ""))

            # Kiểm tra xung đột trên từng target_old_chunk_id trước khi chấp nhận mục EXPIRE
            cac_parent_khong_xung_dot: list[dict[str, Any]] = []
            for p_tat in cac_parent_bi_tat:
                oid = str(p_tat.get("chunk_id") or "")
                loi_xd = _kiem_tra_xung_dot_target(oid, loai, new_cid, target_actions_map)
                if loi_xd:
                    cac_loi.append(loi_xd)
                    continue
                cac_parent_khong_xung_dot.append(p_tat)

            if not cac_parent_khong_xung_dot:
                continue

            # Set comprehension trích danh sách chunk_id các Parent bị tắt và khử trùng lặp
            ds_parent_id_tat = sorted(list({str(p.get("chunk_id") or "") for p in cac_parent_khong_xung_dot}))
            khoa_chong_trung = (scope, chuan_hoa_so_hieu_thanh_slug(target_law_code), tuple(ds_parent_id_tat))
            if khoa_chong_trung in tap_expire_trung_khoa:
                continue
            tap_expire_trung_khoa.add(khoa_chong_trung)

            # Ghi nhận hành động EXPIRE vào bản đồ chống xung đột cho từng Parent bị tắt
            for pid in ds_parent_id_tat:
                target_actions_map.setdefault(pid, []).append((loai, new_cid))

            # Đếm toàn bộ Semantic Chunk con và tìm các liên kết ngược (incoming replaced_by_chunk_id)
            tong_semantic_bi_tat = 0
            cac_incoming_links: list[str] = []
            for pid in ds_parent_id_tat:
                tong_semantic_bi_tat += len(store.list_children_semantics(pid))
                for incoming in store.find_incoming_replacements(pid):
                    cac_incoming_links.append(str(incoming.get("chunk_id") or ""))

            che_do_het_hl = _xac_dinh_expiry_mode(ngay_hl or None, today_iso_hop_le, loai)
            # Xác định cách xử lý liên kết ngược mặc định (toán tử if/else rút gọn)
            xu_ly_lien_ket = "repoint_to_replacement" if new_so_hieu else "mark_expired_notice"
            # Cảnh báo và bỏ chọn nếu chunk nguồn dẫn chiếu hết hiệu lực đang bị lỗi OCR
            bi_chan_ocr_exp = new_cid in tap_ocr_loi_id
            if bi_chan_ocr_exp:
                cac_loi.append(
                    f"Cảnh báo OCR: chunk nguồn '{new_cid}' của {loai} bị chặn lỗi OCR -> đặt selected=False."
                )

            nhom_expire.append(
                {
                    "review_id": f"rev-exp-{len(nhom_expire) + 1:02d}",
                    "selected": not bi_chan_ocr_exp,
                    "source_new_chunk_id": new_cid,
                    "target_law_code": target_law_code,
                    "affected_parent_count": len(ds_parent_id_tat),
                    "affected_semantic_count": tong_semantic_bi_tat,
                    "target_old_chunk_ids": ds_parent_id_tat,
                    # Cú pháp [:5] lấy tối đa 5 tiêu đề mẫu cho giao diện xem nhanh
                    "affected_titles_sample": [str(p.get("law_clause_title") or "") for p in cac_parent_khong_xung_dot[:5]],
                    "incoming_link_chunk_ids": sorted(list(set(cac_incoming_links))),
                    "confidence": round(confidence, 2),
                    # Khối cài đặt hết hiệu lực chi tiết đúng 6 trường theo đặc tả Mục 6.2
                    "expiry_settings": {
                        "expiry_mode": che_do_het_hl,
                        "effective_date": ngay_hl or today_iso_hop_le,
                        "scope": scope,
                        "propagate_to_semantics": True,
                        "handle_incoming_links": xu_ly_lien_ket,
                        "expiry_reason": reason or f"Hết hiệu lực theo {new_so_hieu}.",
                    },
                }
            )
            continue

    # Nhóm 1 (NEW): Toàn bộ Parent Chunk mới chưa trùng hash, KHÔNG lỗi OCR và chưa thuộc UPDATE_REPLACE
    nhom_new: list[dict[str, Any]] = []
    tap_uu_tien_direct = set(direct_new_ids)
    # Duyệt lại các Parent Chunk mới bằng .get() an toàn để xếp vào nhóm NEW
    for p in new_parent_chunks:
        if not isinstance(p, dict):
            continue
        cid = str(p.get("chunk_id") or "").strip()
        if not cid or cid in tap_trung_id or cid in tap_new_da_vao_update or cid in tap_ocr_loi_id:
            continue
        nguon_phan_loai = (
            "direct_new_rule" if cid in tap_uu_tien_direct else "analyzed_by_deepseek"
        )  # Toán tử if/else rút gọn ghi chú nguồn gốc xếp vào nhóm NEW
        nhom_new.append(
            {
                "review_id": f"rev-new-{len(nhom_new) + 1:02d}",
                "selected": True,
                "new_chunk_id": cid,
                "law_clause_title": str(p.get("law_clause_title") or ""),
                "original_law_name": str(p.get("original_law_name") or ""),
                "issue_date": str(p.get("issue_date") or ""),
                "semantic_children_count": dem_semantic_con.get(cid, 0),
                "est_bge_tokens": uoc_luong_token_bge_m3(str(p.get("text") or "")),
                "classification_source": nguon_phan_loai,
                "text_preview": _cat_xem_truoc(str(p.get("text") or ""), 300),
            }
        )

    # Nhóm riêng FORM_TEMPLATE: Biểu mẫu / Mẫu đơn đã trích nguyên vẹn (KHÔNG nạp vào kho luật edu_law_bge_m3)
    nhom_form: list[dict[str, Any]] = []
    for form in ds_form_moi:
        if not isinstance(form, dict):
            continue
        fcid = str(form.get("chunk_id") or "").strip()
        if not fcid or fcid in tap_trung_id:
            continue
        ten_don = str(form.get("form_title") or form.get("law_clause_title") or fcid).strip()
        nhom_form.append(
            {
                "review_id": f"rev-form-{len(nhom_form) + 1:02d}",
                "selected": True,
                "chunk_kind": "form_template",
                "is_form_template": True,
                "new_chunk_id": fcid,
                "form_code": str(form.get("form_code") or ""),
                "form_title": ten_don,
                "law_clause_title": f"[BIỂU MẪU] {ten_don}",
                "original_law_name": str(form.get("original_law_name") or ""),
                "issue_date": str(form.get("issue_date") or ""),
                "form_summary": str(form.get("form_summary") or ""),
                "extracted_form_path": str(form.get("extracted_form_path") or ""),
                "semantic_children_count": 0,
                "est_bge_tokens": uoc_luong_token_bge_m3(str(form.get("text") or "")),
                "classification_source": "form_template_extractor",
                "text_preview": _cat_xem_truoc(str(form.get("text") or ""), 300),
            }
        )

    # Tạo mã batch_id duy nhất theo ngày + slug số hiệu + giờ phút giây + 4 ký tự hex ngẫu nhiên (chống trùng trong cùng ngày)
    ngay_ngan = today_iso_hop_le.replace("-", "")
    gio_ngan = datetime.now(_VN_TZ).strftime("%H%M%S")
    # Cú pháp [:4] lấy 4 ký tự hex đầu của UUID4 để đảm bảo duy nhất ngay cả trong cùng 1 giây
    hau_to_hex = uuid.uuid4().hex[:4]
    # Toán tử 'or "van-ban-moi"' đảm bảo slug không rỗng ngay cả khi số hiệu chỉ gồm ký tự đặc biệt
    slug_luat = chuan_hoa_so_hieu_thanh_slug(new_so_hieu or "van-ban-moi") or "van-ban-moi"
    batch_id = f"upd-{ngay_ngan}-{slug_luat}-{gio_ngan}-{hau_to_hex}"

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
            "form_template_count": len(nhom_form),
            "update_replace_count": len(nhom_update_replace),
            "expire_count": len(nhom_expire),
            "ocr_review_count": len(nhom_ocr_review),
            "skipped_count": len(nhom_skipped),
        },
        "groups": {
            "NEW": nhom_new,
            "FORM_TEMPLATE": nhom_form,
            "UPDATE_REPLACE": nhom_update_replace,
            "EXPIRE": nhom_expire,
            "OCR_REVIEW": nhom_ocr_review,
            "SKIPPED": nhom_skipped,
        },
    }
    return (review_batch, cac_loi)
