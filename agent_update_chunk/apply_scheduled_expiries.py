"""Kích hoạt hàng loạt các mục hết hiệu lực hẹn ngày (expiry_mode='scheduled').

Khi quản trị viên duyệt một văn bản có ngày hiệu lực tương lai (VD: NĐ 399/2026
có hiệu lực 01/01/2027 thay thế NĐ 293/2025), hệ thống chưa tắt luật cũ ngay mà
lưu lịch hẹn vào pending_effective.yaml (hoặc bộ nhớ Mock khi kiểm thử).
Khi đến ngày today_iso >= effective_date, hàm này sẽ tự động đổi status='expired'
cho toàn bộ Parent + Semantic con đúng theo cài đặt Human đã duyệt.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

# Bổ sung thư mục gốc dự án vào sys.path để tái sử dụng parse_iso_date_strict dùng chung
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from agent_node.backend_utils import parse_iso_date_strict
from qdrant_applier import _dong_bo_law_lifecycle
from store import QdrantChunkStore


def chay_kich_hoat_het_hieu_luc_hen_ngay(
    today_iso: str,
    store: Any,
    pending_file: Path | None = None,
    lifecycle_file: Path | None = None,
) -> dict[str, Any]:
    """Quét danh sách lịch hẹn và tắt hiệu lực mọi mục đã đến hạn (so sánh date chuẩn, đồng bộ incoming links & lifecycle)."""
    # Kiểm định nghiêm ngặt today_iso bằng parse_iso_date_strict (ném ValueError nếu sai định dạng/ngày không có thật)
    ngay_hom_nay_date = parse_iso_date_strict(today_iso)
    today_iso_chuan = ngay_hom_nay_date.isoformat()

    is_mock = bool(getattr(store, "is_mock", False))
    cac_loi: list[str] = []

    if is_mock:
        danh_sach_hen = list(store.memory_pending_expiries)
    else:
        if pending_file is None or not pending_file.exists():
            return {
                "today_iso": today_iso_chuan,
                "activated_items": 0,
                "expired_parents": 0,
                "expired_semantics": 0,
                "errors": cac_loi,
            }
        # Bọc yaml.safe_load bằng try/except để xử lý an toàn file YAML hỏng cú pháp
        try:
            du_lieu = yaml.safe_load(pending_file.read_text(encoding="utf-8"))
        except yaml.YAMLError as err:
            return {
                "today_iso": today_iso_chuan,
                "activated_items": 0,
                "expired_parents": 0,
                "expired_semantics": 0,
                "errors": [f"Tệp pending_effective.yaml hỏng cú pháp YAML: {err}"],
            }
        # Xử lý file rỗng (None) thành dict rỗng; từ chối cấu trúc gốc không phải dict (VD: root là list)
        if du_lieu is None:
            du_lieu = {}
        if not isinstance(du_lieu, dict):
            return {
                "today_iso": today_iso_chuan,
                "activated_items": 0,
                "expired_parents": 0,
                "expired_semantics": 0,
                "errors": [
                    f"Cấu trúc gốc của pending_effective.yaml phải là dict, nhưng nhận {type(du_lieu).__name__}."
                ],
            }
        ds_tho = du_lieu.get("pending_expiries")
        # Chỉ chấp nhận pending_expiries là None hoặc list
        if ds_tho is None:
            danh_sach_hen = []
        elif not isinstance(ds_tho, list):
            return {
                "today_iso": today_iso_chuan,
                "activated_items": 0,
                "expired_parents": 0,
                "expired_semantics": 0,
                "errors": ["Khóa 'pending_expiries' trong YAML phải có kiểu list."],
            }
        else:
            danh_sach_hen = list(ds_tho)

    so_muc_kich_hoat = 0
    so_parent_tat = 0
    so_semantic_tat = 0
    danh_sach_sau_chay: list[dict[str, Any]] = []
    cac_muc_lifecycle: list[dict[str, Any]] = []

    # Duyệt từng mục lịch hẹn một cách phòng thủ (kiểm tra kiểu dict & ngày ISO nghiêm ngặt)
    for muc in danh_sach_hen:
        if not isinstance(muc, dict):
            cac_loi.append(f"Bỏ qua mục lịch hẹn sai kiểu dữ liệu (nhận {type(muc).__name__}).")
            continue

        trang_thai = str(muc.get("status") or "pending").strip()
        ngay_hl = str(muc.get("effective_date") or "").strip()

        # Chỉ xét kích hoạt các mục còn đang chờ (pending)
        if trang_thai == "pending":
            # Nếu thiếu hoặc sai định dạng ngày YYYY-MM-DD -> báo lỗi và bỏ qua (KHÔNG so sánh chuỗi thô!)
            if not ngay_hl:
                cac_loi.append(f"Bỏ qua lịch hẹn batch='{muc.get('batch_id')}': thiếu effective_date.")
                danh_sach_sau_chay.append(muc)
                continue
            try:
                ngay_hl_date = parse_iso_date_strict(ngay_hl)
            except ValueError as err:
                cac_loi.append(f"Bỏ qua lịch hẹn batch='{muc.get('batch_id')}': {err}")
                danh_sach_sau_chay.append(muc)
                continue

            # Chỉ kích hoạt khi ngày hôm nay đã đến hoặc vượt qua ngày hiệu lực
            if ngay_hom_nay_date >= ngay_hl_date:
                scope = str(muc.get("scope") or "specific_articles").strip()
                target_law = str(muc.get("target_law_code") or "").strip()
                propagate_sem = bool(muc.get("propagate_to_semantics", True))
                handle_incoming = str(muc.get("handle_incoming_links") or "mark_expired_notice").strip()
                replacement_hint = str(muc.get("source_new_chunk_id") or "").strip()

                if scope == "full_law" and target_law:
                    # List comprehension lấy toàn bộ Parent còn hiệu lực của văn bản đến hạn tắt
                    ds_ids = [p["chunk_id"] for p in store.list_by_law_code(target_law, include_expired=False)]
                else:
                    ds_ids = list(muc.get("target_old_chunk_ids") or [])

                # Cập nhật status='expired' cho từng Parent, lan truyền xuống Semantic và đồng bộ liên kết ngược
                for oid in ds_ids:
                    if not store.has_parent(oid):
                        continue
                    store.update_payload(oid, {"status": "expired"}, is_semantic=False)
                    so_parent_tat += 1
                    if propagate_sem:
                        for sem in store.list_children_semantics(oid):
                            store.update_payload(sem["chunk_id"], {"status": "expired"}, is_semantic=True)
                            so_semantic_tat += 1

                    # Xử lý các chunk đời cũ hơn đang trỏ replaced_by_chunk_id tới oid vừa hết hiệu lực
                    if handle_incoming != "keep":
                        for incoming in store.find_incoming_replacements(oid):
                            inc_id = incoming["chunk_id"]
                            if (
                                handle_incoming == "repoint_to_replacement"
                                and replacement_hint
                                and store.has_parent(replacement_hint)
                            ):
                                store.update_payload(
                                    inc_id,
                                    {"replaced_by_chunk_id": replacement_hint},
                                    is_semantic=False,
                                )
                            else:
                                # Gỡ liên kết trỏ tới chunk đã hết hiệu lực để bảo toàn tính toàn vẹn metadata
                                store.update_payload(inc_id, {"replaced_by_chunk_id": None}, is_semantic=False)

                # Nếu tắt toàn bộ văn bản (full_law) thì ghi nhận để đồng bộ sang law_lifecycle.yaml
                if scope == "full_law" and target_law:
                    cac_muc_lifecycle.append(
                        {
                            "so_hieu": target_law,
                            # Toán tử 'or' dùng lý do mặc định nếu lịch hẹn không lưu expiry_reason
                            "reason": str(
                                muc.get("expiry_reason") or f"Hết hiệu lực theo lịch hẹn ngày {ngay_hl}."
                            ).strip(),
                            "replaced_by_so_hieu": str(muc.get("replaced_by_so_hieu") or "").strip(),
                            "batch_id": str(muc.get("batch_id") or "").strip(),
                        }
                    )

                muc_da_chay = dict(muc)
                muc_da_chay["status"] = "activated"
                muc_da_chay["activated_on"] = today_iso_chuan
                danh_sach_sau_chay.append(muc_da_chay)
                so_muc_kich_hoat += 1
                continue

        danh_sach_sau_chay.append(muc)

    # Cập nhật lại danh sách trạng thái lịch hẹn sau khi kích hoạt
    if is_mock:
        store.memory_pending_expiries = danh_sach_sau_chay
    elif pending_file is not None:
        pending_file.write_text(
            yaml.safe_dump({"pending_expiries": danh_sach_sau_chay}, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    # Đồng bộ danh sách văn bản hết hiệu lực toàn phần sang RAM (Mock) hoặc law_lifecycle.yaml
    if cac_muc_lifecycle:
        _dong_bo_law_lifecycle(cac_muc_lifecycle, store=store, lifecycle_file=lifecycle_file)

    return {
        "today_iso": today_iso_chuan,
        "activated_items": so_muc_kich_hoat,
        "expired_parents": so_parent_tat,
        "expired_semantics": so_semantic_tat,
        "errors": cac_loi,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kích hoạt các mục hết hiệu lực hẹn ngày đã đến hạn.")
    parser.add_argument("--today", required=True, help="Ngày đối chiếu dạng YYYY-MM-DD (VD: 2027-01-02).")
    parser.add_argument("--qdrant-url", default="http://127.0.0.1:6333", help="Địa chỉ Qdrant thật.")
    parser.add_argument("--pending-file", default="ingestion_chunk/pending_effective.yaml", help="Tệp lịch hẹn YAML.")
    parser.add_argument("--lifecycle-file", default="ingestion_chunk/law_lifecycle.yaml", help="Tệp vòng đời văn bản YAML.")
    args = parser.parse_args()

    kho_that = QdrantChunkStore(qdrant_url=args.qdrant_url)
    ket_qua = chay_kich_hoat_het_hieu_luc_hen_ngay(
        today_iso=args.today,
        store=kho_that,
        pending_file=Path(args.pending_file),
        lifecycle_file=Path(args.lifecycle_file),
    )
    print(json.dumps(ket_qua, ensure_ascii=False, indent=2))
