"""Chạy kiểm tra OCR bằng DeepSeek trên toàn bộ 3.983 Parent Chunk & nạp lại Qdrant chỉ gồm chunk sạch.

Quy trình thực thi:
1. Đọc streaming toàn bộ parent_chunks.jsonl và semantic_chunks.jsonl (tiết kiệm RAM).
2. Cho DeepSeek đọc kiểm tra lỗi chính tả / mất dấu / xót chữ OCR trên TOÀN BỘ Parent Chunk
   (có lưu cache resumable theo content_sha256 tại ingestion_chunk/output/ocr_audit_cache.jsonl).
3. Tách riêng các Parent Chunk bị lỗi OCR (kèm toàn bộ Semantic con) ra:
   - Tệp kiểm duyệt: ingestion_chunk/output/ocr_review_list.json
   - Một lô chờ duyệt bền vững trong Hàng chờ duyệt Admin (pending_reviews/rev-ocr-corpus.json),
     mặc định CHẶN không nạp vào DB (selected=False).
4. Làm sạch mọi liên kết replaced_by_chunk_id trỏ vào chunk bị cách ly (chỉ trên bản nạp DB,
   không sửa tệp nguồn parent_chunks.jsonl).
5. Nạp lại (recreate) collection edu_law_bge_m3 trên Qdrant bằng 100% vector từ embedding_cache.jsonl
   (chỉ nạp các chunk SẠCH lỗi OCR) và ghi nhật ký Admin.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
for duong_dan in (
    str(SCRIPT_DIR),
    str(PROJECT_ROOT / "agent_update_chunk"),
    str(PROJECT_ROOT / "admin_api"),
):
    if duong_dan not in sys.path:
        sys.path.insert(0, duong_dan)

from admin_log import ghi_su_kien_admin, lay_thoi_gian_hien_tai_vn, luu_phien_cho_duyet
from ingest_qdrant import chay_nhung_va_nap_qdrant, nap_bien_moi_truong_tu_env
from ocr_checker import kiem_tra_ocr_hang_loat

_VN_TZ = timezone(timedelta(hours=7))


def doc_jsonl_streaming(duong_dan: Path) -> list[dict[str, Any]]:
    """Đọc tệp JSONL theo từng dòng nhị phân để tránh lỗi MemoryError trên Windows."""
    ket_qua: list[dict[str, Any]] = []
    with duong_dan.open("rb") as tep:
        for dong in tep:
            if dong.strip():
                ket_qua.append(json.loads(dong.decode("utf-8")))
    return ket_qua


def main() -> None:
    parser = argparse.ArgumentParser(description="Rà soát lỗi OCR toàn bộ chunk bằng DeepSeek và nạp lại Qdrant sạch.")
    parser.add_argument("--batch-size", type=int, default=12, help="Số Parent Chunk mỗi lượt gọi DeepSeek.")
    parser.add_argument("--workers", type=int, default=8, help="Số luồng gọi DeepSeek song song.")
    parser.add_argument("--audit-only", action="store_true", help="Chỉ quét OCR và xuất list, chưa nạp lại Qdrant.")
    args = parser.parse_args()

    nap_bien_moi_truong_tu_env(PROJECT_ROOT / ".env")
    cfg = yaml.safe_load((SCRIPT_DIR / "config.yaml").read_text(encoding="utf-8"))
    out_dir = SCRIPT_DIR / "output"

    parents = doc_jsonl_streaming(out_dir / "parent_chunks.jsonl")
    semantics = doc_jsonl_streaming(out_dir / "semantic_chunks.jsonl")
    forms_path = out_dir / "form_templates.jsonl"
    forms = doc_jsonl_streaming(forms_path) if forms_path.exists() else []
    print(
        f"[OCR-Audit] Bắt đầu quét {len(parents)} Parent Chunk luật (+ {len(forms)} Biểu mẫu tách riêng) "
        f"(batch_size={args.batch_size}, workers={args.workers})..."
    )

    t0 = time.perf_counter()
    buoc_in_cuoi = {"val": -1}

    def _tien_do(done: int, total: int, errors: int) -> None:
        if done == total or done - buoc_in_cuoi["val"] >= 120:
            buoc_in_cuoi["val"] = done
            elapsed = time.perf_counter() - t0
            print(f"  -> Đã đọc {done}/{total} Parent Chunk | Phát hiện lỗi OCR: {errors} | {elapsed:.1f}s")

    cache_path = out_dir / "ocr_audit_cache.jsonl"
    ket_qua_ocr = kiem_tra_ocr_hang_loat(
        parent_chunks=parents,
        cache_path=cache_path,
        batch_size=args.batch_size,
        max_workers=args.workers,
        progress_callback=_tien_do,
    )

    # Tách riêng Parent bị lỗi OCR (cách ly khỏi DB) và Parent sạch (được nạp vào DB)
    dem_sem_theo_parent: dict[str, int] = {}
    for s in semantics:
        pid = str(s["parent_chunk_id"])
        dem_sem_theo_parent[pid] = dem_sem_theo_parent.get(pid, 0) + 1

    parents_sach: list[dict[str, Any]] = []
    parents_loi_ocr: list[dict[str, Any]] = []
    tap_loi_id: set[str] = set()
    ocr_review_items: list[dict[str, Any]] = []

    for p in parents:
        cid = str(p["chunk_id"])
        kq = ket_qua_ocr.get(cid) or {}
        if kq.get("has_ocr_error"):
            tap_loi_id.add(cid)
            parents_loi_ocr.append(copy.deepcopy(p))
            ocr_review_items.append(
                {
                    "review_id": f"rev-ocr-{len(ocr_review_items) + 1:04d}",
                    "selected": False,
                    "blocked_from_db": True,
                    "new_chunk_id": cid,
                    "law_clause_title": p["law_clause_title"],
                    "original_law_name": p["original_law_name"],
                    "semantic_children_count": dem_sem_theo_parent.get(cid, 0),
                    "severity": str(kq.get("severity") or "medium"),
                    "error_types": list(kq.get("error_types") or []),
                    "snippets": list(kq.get("snippets") or []),
                    "reason": str(kq.get("reason") or "Phát hiện lỗi chính tả / xót chữ OCR."),
                    "checked_by": str(kq.get("checked_by") or ""),
                    "text_preview": " ".join(str(p["text"]).split())[:300],
                }
            )
        else:
            parents_sach.append(copy.deepcopy(p))

    # Gỡ liên kết replaced_by_chunk_id nếu nó trỏ tới chunk đang bị cách ly OCR (tránh dangling link trên Qdrant)
    so_link_go = 0
    for p in parents_sach:
        dich = p.get("replaced_by_chunk_id")
        if dich and dich in tap_loi_id:
            p["replaced_by_chunk_id"] = None
            so_link_go += 1

    tap_parent_sach_id = {p["chunk_id"] for p in parents_sach}
    semantics_sach: list[dict[str, Any]] = []
    semantics_loi_ocr: list[dict[str, Any]] = []
    for s in semantics:
        if s["parent_chunk_id"] in tap_parent_sach_id:
            semantics_sach.append(copy.deepcopy(s))
        else:
            semantics_loi_ocr.append(copy.deepcopy(s))

    # Xuất báo cáo JSON đầy đủ các chunk cần kiểm duyệt OCR
    bao_cao_ocr = {
        "generated_at": lay_thoi_gian_hien_tai_vn(),
        "total_parents_scanned": len(parents),
        "clean_parents_count": len(parents_sach),
        "clean_semantics_count": len(semantics_sach),
        "flagged_ocr_parents_count": len(parents_loi_ocr),
        "flagged_ocr_semantics_count": len(semantics_loi_ocr),
        "cleared_dangling_replacement_links": so_link_go,
        "flagged_items": ocr_review_items,
    }
    tep_bao_cao = out_dir / "ocr_review_list.json"
    tep_bao_cao.write_text(json.dumps(bao_cao_ocr, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[OCR-Audit] HOÀN TẤT sau {time.perf_counter() - t0:.1f}s | "
        f"Sạch: {len(parents_sach)}P + {len(semantics_sach)}S | "
        f"Cách ly lỗi OCR: {len(parents_loi_ocr)}P + {len(semantics_loi_ocr)}S | "
        f"Dangling links cleared: {so_link_go}"
    )

    # Tạo 1 lô chờ duyệt bền vững trong Hàng chờ duyệt Admin (mặc định CHẶN không nạp DB)
    ngay_iso = datetime.now(_VN_TZ).strftime("%Y-%m-%d")
    batch_id = f"ocr-audit-{ngay_iso.replace('-', '')}-corpus"
    review_batch = {
        "batch_id": batch_id,
        "new_document": {
            "so_hieu": "Rà soát OCR toàn kho 77 văn bản",
            "original_law_name": f"Danh sách {len(parents_loi_ocr)} Parent Chunk lỗi chính tả / xót chữ OCR bị chặn khỏi DB",
            "effective_date": ngay_iso,
            "today_iso": ngay_iso,
        },
        "summary_counts": {
            "new_count": 0,
            "update_replace_count": 0,
            "expire_count": 0,
            "ocr_review_count": len(ocr_review_items),
            "skipped_count": 0,
        },
        "groups": {
            "NEW": [],
            "UPDATE_REPLACE": [],
            "EXPIRE": [],
            "OCR_REVIEW": ocr_review_items,
            "SKIPPED": [],
        },
    }
    ban_luu = {
        "session_id": "rev-ocr-corpus",
        "created_at": lay_thoi_gian_hien_tai_vn(),
        "filename": "ocr_review_list.json",
        "elapsed_ms": float(f"{(time.perf_counter() - t0) * 1000:.1f}"),
        "review_batch": review_batch,
        "attention_required": {
            "OCR_REVIEW": ocr_review_items,
            "UPDATE_REPLACE": [],
            "EXPIRE": [],
            "SKIPPED": [],
            "validation_errors": [],
            "total_attention": len(ocr_review_items),
        },
        "auto_pass": [],
        "validation_errors": [],
        "tool_call_history": [],
        "audit_logs": [
            f"[ocr_audit] Đã quét {len(parents)} Parent Chunk bằng DeepSeek: cách ly {len(parents_loi_ocr)} Parent + {len(semantics_loi_ocr)} Semantic lỗi OCR."
        ],
        "new_parent_chunks": parents_loi_ocr,
        "new_semantic_chunks": semantics_loi_ocr,
    }
    if ocr_review_items:
        luu_phien_cho_duyet(out_dir / "pending_reviews", "rev-ocr-corpus", ban_luu)

    if args.audit_only:
        return

    # Nạp lại (recreate) Qdrant CHỈ gồm các chunk luật sạch lỗi OCR + collection biểu mẫu riêng (tái dùng cache bge-m3)
    kq_nap = chay_nhung_va_nap_qdrant(
        thu_muc_goc_du_an=PROJECT_ROOT,
        cau_hinh=cfg,
        parent_chunks=parents_sach,
        semantic_chunks=semantics_sach,
        form_chunks=forms,
        recreate=True,
    )
    print("[QDRANT_REINGEST_CLEAN]", json.dumps(kq_nap, ensure_ascii=False, indent=2))

    # Ghi log Admin minh bạch kết quả nạp lại sạch OCR & tách biểu mẫu
    ghi_su_kien_admin(
        admin_events_path=out_dir / "admin_events.jsonl",
        event_type="INITIAL_INGEST",
        title="Nạp lại kho luật sạch OCR và tách riêng kho Biểu mẫu",
        summary=(
            f"Đã quét {len(parents)} Parent luật: nạp {len(parents_sach)} Parent + {len(semantics_sach)} Semantic "
            f"({kq_nap['collection_points_count']} điểm) vào {kq_nap['collection_name']}; "
            f"tách riêng {kq_nap.get('form_collection_points_count', 0)} Biểu mẫu vào {kq_nap.get('form_collection_name', 'edu_form_templates_bge_m3')}. "
            f"Cách ly {len(parents_loi_ocr)} Parent + {len(semantics_loi_ocr)} Semantic lỗi OCR vào Hàng chờ duyệt."
        ),
        batch_id=batch_id,
        actor="deepseek-ocr-audit",
        details={
            "total_scanned_parents": len(parents),
            "inserted_parents": len(parents_sach),
            "inserted_semantics": len(semantics_sach),
            "inserted_forms": kq_nap.get("upserted_form_points", 0),
            "quarantined_ocr_parents": len(parents_loi_ocr),
            "quarantined_ocr_semantics": len(semantics_loi_ocr),
            "cleared_dangling_links": so_link_go,
            "qdrant_points_count": kq_nap["collection_points_count"],
            "form_collection_points_count": kq_nap.get("form_collection_points_count", 0),
        },
    )


if __name__ == "__main__":
    main()
