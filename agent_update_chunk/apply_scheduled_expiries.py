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
from pathlib import Path
from typing import Any

import yaml

from store import QdrantChunkStore


def chay_kich_hoat_het_hieu_luc_hen_ngay(
    today_iso: str,
    store: Any,
    pending_file: Path | None = None,
) -> dict[str, Any]:
    """Quét danh sách lịch hẹn và tắt hiệu lực mọi mục đã đến hạn (effective_date <= today_iso)."""
    is_mock = bool(getattr(store, "is_mock", False))

    if is_mock:
        danh_sach_hen = list(store.memory_pending_expiries)
    else:
        if pending_file is None or not pending_file.exists():
            return {"today_iso": today_iso, "activated_items": 0, "expired_parents": 0, "expired_semantics": 0}
        du_lieu = yaml.safe_load(pending_file.read_text(encoding="utf-8")) or {}
        danh_sach_hen = list(du_lieu.get("pending_expiries") or [])

    so_muc_kich_hoat = 0
    so_parent_tat = 0
    so_semantic_tat = 0
    danh_sach_sau_chay: list[dict[str, Any]] = []

    for muc in danh_sach_hen:
        trang_thai = str(muc.get("status") or "pending")
        ngay_hl = str(muc.get("effective_date") or "").strip()

        # Chỉ kích hoạt mục đang ở trạng thái pending và đã đến hoặc qua ngày hiệu lực
        if trang_thai == "pending" and ngay_hl and today_iso >= ngay_hl:
            scope = str(muc.get("scope") or "specific_articles")
            target_law = str(muc.get("target_law_code") or "").strip()
            propagate_sem = bool(muc.get("propagate_to_semantics", True))

            if scope == "full_law" and target_law:
                # List comprehension lấy toàn bộ Parent còn hiệu lực của văn bản đến hạn tắt
                ds_ids = [p["chunk_id"] for p in store.list_by_law_code(target_law, include_expired=False)]
            else:
                ds_ids = list(muc.get("target_old_chunk_ids") or [])

            for oid in ds_ids:
                if not store.has_parent(oid):
                    continue
                store.update_payload(oid, {"status": "expired"}, is_semantic=False)
                so_parent_tat += 1
                if propagate_sem:
                    for sem in store.list_children_semantics(oid):
                        store.update_payload(sem["chunk_id"], {"status": "expired"}, is_semantic=True)
                        so_semantic_tat += 1

            muc_da_chay = dict(muc)
            muc_da_chay["status"] = "activated"
            muc_da_chay["activated_on"] = today_iso
            danh_sach_sau_chay.append(muc_da_chay)
            so_muc_kich_hoat += 1
        else:
            danh_sach_sau_chay.append(muc)

    # Cập nhật lại danh sách trạng thái sau khi kích hoạt
    if is_mock:
        store.memory_pending_expiries = danh_sach_sau_chay
    elif pending_file is not None:
        pending_file.write_text(
            yaml.safe_dump({"pending_expiries": danh_sach_sau_chay}, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    return {
        "today_iso": today_iso,
        "activated_items": so_muc_kich_hoat,
        "expired_parents": so_parent_tat,
        "expired_semantics": so_semantic_tat,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kích hoạt các mục hết hiệu lực hẹn ngày đã đến hạn.")
    parser.add_argument("--today", required=True, help="Ngày đối chiếu dạng YYYY-MM-DD (VD: 2027-01-02).")
    parser.add_argument("--qdrant-url", default="http://127.0.0.1:6333", help="Địa chỉ Qdrant thật.")
    parser.add_argument("--pending-file", default="ingestion_chunk/pending_effective.yaml", help="Tệp lịch hẹn YAML.")
    args = parser.parse_args()

    kho_that = QdrantChunkStore(qdrant_url=args.qdrant_url)
    ket_qua = chay_kich_hoat_het_hieu_luc_hen_ngay(
        today_iso=args.today,
        store=kho_that,
        pending_file=Path(args.pending_file),
    )
    print(json.dumps(ket_qua, ensure_ascii=False, indent=2))
