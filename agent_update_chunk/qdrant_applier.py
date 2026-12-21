"""Bộ thực thi hàng loạt lên kho (Mock RAM hoặc Qdrant thật) + Rollback nguyên lô theo batch_id.

Nguyên tắc an toàn:
1. Chỉ chạy sau khi Human bấm duyệt ("decision": "apply_batch") tại LangGraph interrupt().
2. Nếu Human chọn "cancel" -> dừng ngay, 0 lệnh ghi vào kho.
3. Trước khi thay đổi bất kỳ chunk nào: lưu bản sao before_payload vào audit snapshot theo batch_id.
4. Khi store.is_mock == True: 100% thao tác chỉ diễn ra trong RAM của MockInMemoryChunkStore,
   TUYỆT ĐỐI KHÔNG chạm Qdrant Docker, KHÔNG ghi law_lifecycle.yaml hay pending_effective.yaml thật.
"""

from __future__ import annotations

import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

# Bổ sung thư mục ingestion_chunk vào sys.path để dùng hằng số schema 13/5 field khi khôi phục payload
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_INGESTION_DIR = _PROJECT_ROOT / "ingestion_chunk"
if str(_INGESTION_DIR) not in sys.path:
    sys.path.insert(0, str(_INGESTION_DIR))

from form_extractor import luu_cac_file_bieu_mau_doc_lap
from legal_chunker import PARENT_REQUIRED_KEYS, SEMANTIC_REQUIRED_KEYS


# Múi giờ Việt Nam (UTC+7)
_VN_TZ = timezone(timedelta(hours=7))

# Tập giá trị expiry_mode hợp lệ duy nhất (chặn typo kiểu "schedule" rơi xuống tắt luật ngay)
ALLOWED_EXPIRY_MODES: frozenset[str] = frozenset({"immediate", "scheduled", "keep_active"})


def _ghi_audit_snapshot(
    ban_ghi_audit: dict[str, Any],
    store: Any,
    audit_log_path: Path | None = None,
) -> None:
    """Lưu snapshot trước khi cập nhật vào RAM (nếu Mock) hoặc file JSONL (nếu chạy thật)."""
    if getattr(store, "is_mock", False):
        store.memory_audit_logs.append(copy.deepcopy(ban_ghi_audit))
        return

    if audit_log_path is not None:
        audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_log_path.open("a", encoding="utf-8") as tep:
            tep.write(json.dumps(ban_ghi_audit, ensure_ascii=False) + "\n")


def _ghi_pending_effective(
    cac_muc_hen_ngay: list[dict[str, Any]],
    store: Any,
    pending_file: Path | None = None,
) -> None:
    """Lưu danh sách lịch hẹn hết hiệu lực tương lai vào RAM (nếu Mock) hoặc pending_effective.yaml."""
    if not cac_muc_hen_ngay:
        return

    if getattr(store, "is_mock", False):
        for muc in cac_muc_hen_ngay:
            store.memory_pending_expiries.append(copy.deepcopy(muc))
        return

    if pending_file is None:
        return

    du_lieu_cu: dict[str, Any] = {"pending_expiries": []}
    if pending_file.exists():
        doc_ra = yaml.safe_load(pending_file.read_text(encoding="utf-8"))
        if isinstance(doc_ra, dict) and isinstance(doc_ra.get("pending_expiries"), list):
            du_lieu_cu = doc_ra

    du_lieu_cu["pending_expiries"].extend(cac_muc_hen_ngay)
    pending_file.parent.mkdir(parents=True, exist_ok=True)
    pending_file.write_text(
        yaml.safe_dump(du_lieu_cu, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _dong_bo_law_lifecycle(
    cac_muc_lifecycle: list[dict[str, Any]],
    store: Any,
    lifecycle_file: Path | None = None,
) -> None:
    """Cập nhật đồng bộ danh sách văn bản hết hiệu lực toàn phần vào RAM (Mock) hoặc law_lifecycle.yaml."""
    if not cac_muc_lifecycle:
        return

    if getattr(store, "is_mock", False):
        for muc in cac_muc_lifecycle:
            store.memory_lifecycle_updates.append(copy.deepcopy(muc))
        return

    if lifecycle_file is None or not lifecycle_file.exists():
        return

    # Đọc YAML hiện có một cách an toàn, tránh crash nếu tệp rỗng hoặc hỏng cấu trúc
    try:
        doc_ra = yaml.safe_load(lifecycle_file.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return
    # Toán tử if/else rút gọn đảm bảo root phải là dict
    du_lieu = doc_ra if isinstance(doc_ra, dict) else {}
    ds_expired_tho = du_lieu.get("expired_laws")
    # Chỉ nhận danh sách hợp lệ; nếu thiếu thì khởi tạo list rỗng
    ds_expired = list(ds_expired_tho) if isinstance(ds_expired_tho, list) else []
    # Set comprehension lấy tập số hiệu đã có sẵn để không ghi trùng lặp
    da_co = {str(item.get("so_hieu") or "").strip() for item in ds_expired if isinstance(item, dict)}

    for muc in cac_muc_lifecycle:
        ma = str(muc.get("so_hieu") or "").strip()
        if ma and ma not in da_co:
            ds_expired.append(copy.deepcopy(muc))
            da_co.add(ma)

    du_lieu["expired_laws"] = ds_expired
    lifecycle_file.write_text(
        yaml.safe_dump(du_lieu, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _doc_so_hieu_lifecycle_da_co(lifecycle_file: Path | None, store: Any) -> set[str]:
    """Đọc tập số hiệu đã tồn tại trong law_lifecycle trước khi chạy batch để rollback chỉ gỡ đúng mục batch mới thêm."""
    # Nếu là chế độ Mock thì đọc từ RAM
    if getattr(store, "is_mock", False):
        # Set comprehension lấy các số hiệu đã có trong bộ nhớ mock
        return {
            str(item.get("so_hieu") or "").strip()
            for item in getattr(store, "memory_lifecycle_updates", [])
            if isinstance(item, dict)
        }
    # Nếu chưa có file hoặc đường dẫn None thì tập rỗng
    if lifecycle_file is None or not lifecycle_file.exists():
        return set()
    try:
        doc_ra = yaml.safe_load(lifecycle_file.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return set()
    if not isinstance(doc_ra, dict) or not isinstance(doc_ra.get("expired_laws"), list):
        return set()
    # Set comprehension trích số hiệu các văn bản đã ghi từ trước
    return {
        str(item.get("so_hieu") or "").strip()
        for item in doc_ra["expired_laws"]
        if isinstance(item, dict)
    }


def _hoan_tac_yaml_theo_batch(
    batch_id: str,
    pending_path: Path | None,
    lifecycle_path: Path | None,
    added_lifecycle_codes: set[str],
) -> None:
    """Gỡ bỏ các mục pending_effective.yaml và law_lifecycle.yaml đã phát sinh từ batch_id khi rollback ở chế độ thật."""
    # 1. Hoàn tác lịch hẹn tương lai trong pending_effective.yaml theo batch_id
    if pending_path is not None and pending_path.exists():
        try:
            doc_pend = yaml.safe_load(pending_path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            doc_pend = None
        if isinstance(doc_pend, dict) and isinstance(doc_pend.get("pending_expiries"), list):
            # List comprehension chỉ giữ lại các lịch hẹn KHÔNG thuộc batch_id đang hoàn tác
            sau_loc = [
                item
                for item in doc_pend["pending_expiries"]
                if not (isinstance(item, dict) and item.get("batch_id") == batch_id)
            ]
            doc_pend["pending_expiries"] = sau_loc
            pending_path.write_text(
                yaml.safe_dump(doc_pend, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )

    # 2. Hoàn tác các văn bản hết hiệu lực toàn phần mới thêm bởi batch này trong law_lifecycle.yaml
    if lifecycle_path is not None and lifecycle_path.exists():
        try:
            doc_lc = yaml.safe_load(lifecycle_path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            doc_lc = None
        if isinstance(doc_lc, dict) and isinstance(doc_lc.get("expired_laws"), list):
            sau_loc_lc: list[Any] = []
            # Duyệt từng mục expired_laws và chỉ bỏ mục do chính batch_id này thêm vào
            for item in doc_lc["expired_laws"]:
                if isinstance(item, dict):
                    ma = str(item.get("so_hieu") or "").strip()
                    if item.get("batch_id") == batch_id or (ma and ma in added_lifecycle_codes):
                        continue
                sau_loc_lc.append(item)
            doc_lc["expired_laws"] = sau_loc_lc
            lifecycle_path.write_text(
                yaml.safe_dump(doc_lc, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )


def _chup_before_state(
    chunk_id: str,
    store: Any,
    snapshot_parents: dict[str, dict[str, Any]],
    snapshot_semantics: dict[str, dict[str, Any]],
) -> None:
    """Chụp trạng thái trước khi sửa của 1 Parent và toàn bộ Semantic con (chỉ chụp lần đầu)."""
    if chunk_id not in snapshot_parents:
        p = store.get_parent_silent(chunk_id)
        if p is not None:
            snapshot_parents[chunk_id] = copy.deepcopy(p)
    for s in store.list_children_semantics(chunk_id):
        sid = s["chunk_id"]
        if sid not in snapshot_semantics:
            snapshot_semantics[sid] = copy.deepcopy(s)


def apply_human_batch_decision(
    review_batch: dict[str, Any],
    human_decision: dict[str, Any],
    new_parent_chunks: list[dict[str, Any]],
    new_semantic_chunks: list[dict[str, Any]],
    store: Any,
    audit_log_path: Path | None = None,
    pending_file: Path | None = None,
    lifecycle_file: Path | None = None,
    new_form_chunks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Thực thi cập nhật hàng loạt đúng theo lựa chọn và cài đặt chi tiết của Human (tách riêng Luật & Biểu mẫu)."""
    batch_id = str(review_batch.get("batch_id") or "upd-unknown")
    quyet_dinh = str(human_decision.get("decision") or "cancel").strip().lower()
    admin_note = str(human_decision.get("admin_note") or "").strip()
    thoi_diem = datetime.now(_VN_TZ).isoformat(timespec="seconds")

    # Nhánh Hủy: dừng ngay lập tức, 0 thay đổi trên kho
    if quyet_dinh != "apply_batch":
        return {
            "batch_id": batch_id,
            "status": "cancelled_by_human",
            "applied_at": thoi_diem,
            "is_mock_store": bool(getattr(store, "is_mock", False)),
            "inserted_parents": 0,
            "inserted_semantics": 0,
            "inserted_forms": 0,
            "replaced_full_articles": 0,
            "partial_attached_refs": 0,
            "expired_immediate_parents": 0,
            "expired_immediate_semantics": 0,
            "expired_scheduled_items": 0,
            "kept_active_by_human": 0,
            "skipped_by_human": 0,
            "admin_note": admin_note,
        }

    # Lập bản đồ tra cứu nhanh Parent/Semantic/Form mới
    ban_do_parent_moi: dict[str, dict[str, Any]] = {}
    for p in new_parent_chunks:
        ban_do_parent_moi[p["chunk_id"]] = p

    ban_do_form_moi: dict[str, dict[str, Any]] = {}
    for f in list(new_form_chunks or []):
        if isinstance(f, dict) and f.get("chunk_id"):
            ban_do_form_moi[f["chunk_id"]] = f

    nhom_sem_theo_parent: dict[str, list[dict[str, Any]]] = {}
    for s in new_semantic_chunks:
        pid = s["parent_chunk_id"]
        nhom_sem_theo_parent.setdefault(pid, []).append(s)

    groups = review_batch.get("groups") or {}
    new_items_goc = groups.get("NEW") or []
    form_items_goc = groups.get("FORM_TEMPLATE") or []
    upd_items_goc = groups.get("UPDATE_REPLACE") or []
    exp_items_goc = groups.get("EXPIRE") or []
    ocr_items_goc = groups.get("OCR_REVIEW") or []

    # Mặc định CHẶN toàn bộ nhóm OCR_REVIEW (chỉ nạp nếu admin chủ động gửi trong approved_ocr_ids)
    tap_ocr_chan_id: set[str] = {
        str(item.get("new_chunk_id") or "") for item in ocr_items_goc
    }
    tap_ocr_duyet_rev = set(human_decision.get("approved_ocr_ids") or [])
    for item in ocr_items_goc:
        if item.get("review_id") in tap_ocr_duyet_rev:
            tap_ocr_chan_id.discard(str(item.get("new_chunk_id") or ""))

    # --- Bước chuẩn bị 1: Phân giải quyết định Human cho nhóm NEW và FORM_TEMPLATE ---
    # Nếu Human không truyền approved_new_ids -> mặc định lấy tất cả mục selected=True
    if "approved_new_ids" in human_decision:
        tap_new_duyet = set(human_decision.get("approved_new_ids") or [])
    else:
        tap_new_duyet = {item["review_id"] for item in new_items_goc if item.get("selected", True)}

    # Hỗ trợ cả approved_form_ids riêng lẫn chọn chung trong approved_new_ids (tương thích nguyên bản AdminApp.jsx)
    if "approved_form_ids" in human_decision:
        tap_form_duyet = set(human_decision.get("approved_form_ids") or [])
    elif "approved_new_ids" in human_decision:
        tap_form_duyet = set(human_decision.get("approved_new_ids") or [])
    else:
        tap_form_duyet = {item["review_id"] for item in form_items_goc if item.get("selected", True)}

    # --- Bước chuẩn bị 2: Phân giải quyết định Human cho nhóm UPDATE_REPLACE ---
    ban_do_upd_human: dict[str, dict[str, Any]] = {}
    for muc in human_decision.get("approved_updates") or []:
        ban_do_upd_human[str(muc.get("review_id") or "")] = muc

    # --- Bước chuẩn bị 3: Phân giải quyết định Human cho nhóm EXPIRE ---
    ban_do_exp_human: dict[str, dict[str, Any]] = {}
    for muc in human_decision.get("approved_expiries") or []:
        ban_do_exp_human[str(muc.get("review_id") or "")] = muc

    # Bộ sưu tập phục vụ ghi snapshot rollback trước khi thay đổi dữ liệu
    snapshot_before_parents: dict[str, dict[str, Any]] = {}
    snapshot_before_semantics: dict[str, dict[str, Any]] = {}
    cac_parent_can_upsert: list[dict[str, Any]] = []
    tap_parent_upsert_id: set[str] = set()
    cac_form_can_upsert: list[dict[str, Any]] = []
    tap_form_upsert_id: set[str] = set()

    # Thống kê báo cáo kết quả
    dem_skipped_human = 0
    dem_replaced = 0
    dem_partial = 0
    dem_exp_now_parents = 0
    dem_exp_now_semantics = 0
    dem_exp_scheduled = 0
    dem_kept_active = 0

    # --- Lô 1A: Gom các chunk được duyệt trong nhóm NEW, FORM_TEMPLATE và các mục OCR đã được admin duyệt ---
    for item in new_items_goc:
        rev_id = item["review_id"]
        if rev_id not in tap_new_duyet:
            dem_skipped_human += 1
            continue
        cid = item["new_chunk_id"]
        if cid in ban_do_parent_moi and cid not in tap_parent_upsert_id and cid not in tap_ocr_chan_id:
            cac_parent_can_upsert.append(ban_do_parent_moi[cid])
            tap_parent_upsert_id.add(cid)

    # Biểu mẫu được duyệt chỉ đi vào lô biểu mẫu riêng (TUYỆT ĐỐI KHÔNG trộn vào cac_parent_can_upsert)
    for item in form_items_goc:
        rev_id = item["review_id"]
        if rev_id not in tap_form_duyet:
            dem_skipped_human += 1
            continue
        fcid = str(item.get("new_chunk_id") or "")
        if fcid in ban_do_form_moi and fcid not in tap_form_upsert_id:
            cac_form_can_upsert.append(ban_do_form_moi[fcid])
            tap_form_upsert_id.add(fcid)

    for item in ocr_items_goc:
        cid = str(item.get("new_chunk_id") or "")
        if item.get("review_id") in tap_ocr_duyet_rev:
            if cid in ban_do_parent_moi and cid not in tap_parent_upsert_id:
                cac_parent_can_upsert.append(ban_do_parent_moi[cid])
                tap_parent_upsert_id.add(cid)
        else:
            dem_skipped_human += 1

    # --- Lô 1B + Lô 2: Duyệt nhóm UPDATE_REPLACE (tách phần chunk mới để upsert và kế hoạch patch chunk cũ) ---
    ke_hoach_patch_cu: list[dict[str, Any]] = []
    for item in upd_items_goc:
        rev_id = item["review_id"]
        ghi_de = ban_do_upd_human.get(rev_id)

        # Xác định dòng này có được Human tick chọn hay không
        duoc_chon = bool(ghi_de.get("selected", True)) if ghi_de is not None else bool(item.get("selected", True))
        if not duoc_chon:
            dem_skipped_human += 1
            continue

        # Chế độ xử lý Human chọn (có thể đổi từ REPLACE -> AMEND_PARTIAL hoặc INSERT_NEW)
        che_do = str(
            (ghi_de.get("chosen_mode") if ghi_de else None) or item.get("recommended_mode")
        ).strip()
        new_cid = item["new_chunk"]["chunk_id"]

        # Nếu chunk mới vẫn nằm trong tập bị chặn OCR (chưa được Admin duyệt trong approved_ocr_ids) ->
        # bỏ qua toàn bộ (KHÔNG upsert và KHÔNG patch Điều cũ để tuyệt đối chống con trỏ treo!)
        if new_cid in tap_ocr_chan_id:
            dem_skipped_human += 1
            continue

        # Đưa chunk mới vào lô upsert
        if new_cid in ban_do_parent_moi and new_cid not in tap_parent_upsert_id:
            cac_parent_can_upsert.append(ban_do_parent_moi[new_cid])
            tap_parent_upsert_id.add(new_cid)

        # Nếu Human ép sang INSERT_NEW -> chỉ thêm mới, không đụng chunk cũ
        if che_do == "INSERT_NEW":
            continue

        # Lấy danh sách target_old_chunk_ids (ưu tiên danh sách Human chỉnh sửa nếu có)
        if ghi_de is not None and "target_old_chunk_ids" in ghi_de:
            target_olds = list(ghi_de.get("target_old_chunk_ids") or [])
        else:
            # List comprehension trích chunk_id từ mảng old_chunks
            target_olds = [cu["chunk_id"] for cu in (item.get("old_chunks") or [])]

        for oid in target_olds:
            if not store.has_parent(oid):
                continue
            _chup_before_state(oid, store, snapshot_before_parents, snapshot_before_semantics)
            ke_hoach_patch_cu.append({"mode": che_do, "old_chunk_id": oid, "new_chunk_id": new_cid})

    # --- Chuẩn bị Lô 3: Duyệt nhóm EXPIRE theo khối expiry_settings chi tiết ---
    ke_hoach_het_hl_ngay: list[dict[str, Any]] = []
    cac_muc_hen_ngay: list[dict[str, Any]] = []
    cac_muc_lifecycle: list[dict[str, Any]] = []
    so_hieu_moi = str((review_batch.get("new_document") or {}).get("so_hieu") or "")

    for item in exp_items_goc:
        rev_id = item["review_id"]
        ghi_de = ban_do_exp_human.get(rev_id)

        duoc_chon = bool(ghi_de.get("selected", True)) if ghi_de is not None else bool(item.get("selected", True))
        if not duoc_chon:
            dem_skipped_human += 1
            continue

        # Gộp cài đặt mặc định từ AI với cài đặt Human đã chỉnh tay (khóa bên phải ghi đè bên trái)
        cai_dat_goc = dict(item.get("expiry_settings") or {})
        cai_dat_human = dict(ghi_de.get("expiry_settings") or {}) if ghi_de else {}
        cai_dat = {**cai_dat_goc, **cai_dat_human}

        expiry_mode = str(cai_dat.get("expiry_mode") or "immediate").strip()
        # Chặn tuyệt đối các giá trị expiry_mode sai chính tả (VD: "schedule" thiếu 'd') để không rơi xuống tắt luật ngay!
        if expiry_mode not in ALLOWED_EXPIRY_MODES:
            raise ValueError(
                f"expiry_mode không hợp lệ tại '{rev_id}': '{expiry_mode}' "
                f"(chỉ chấp nhận {sorted(ALLOWED_EXPIRY_MODES)})."
            )
        effective_date = str(cai_dat.get("effective_date") or "").strip()
        scope = str(cai_dat.get("scope") or "specific_articles").strip()
        propagate_sem = bool(cai_dat.get("propagate_to_semantics", True))
        handle_incoming = str(cai_dat.get("handle_incoming_links") or "mark_expired_notice").strip()
        expiry_reason = str(cai_dat.get("expiry_reason") or "").strip()
        target_law = str(item.get("target_law_code") or "").strip()

        # Xác định danh sách Parent ID bị ảnh hưởng theo scope Human chọn
        if scope == "full_law" and target_law:
            # List comprehension lấy toàn bộ chunk_id active của văn bản đó
            ds_old_ids = [p["chunk_id"] for p in store.list_by_law_code(target_law, include_expired=False)]
        else:
            ds_old_ids = list(
                (ghi_de.get("target_old_chunk_ids") if ghi_de and "target_old_chunk_ids" in ghi_de else None)
                or item.get("target_old_chunk_ids")
                or []
            )

        if expiry_mode == "keep_active":
            dem_kept_active += 1
            continue

        if expiry_mode == "scheduled":
            cac_muc_hen_ngay.append(
                {
                    "batch_id": batch_id,
                    "target_law_code": target_law,
                    "scope": scope,
                    "effective_date": effective_date,
                    "target_old_chunk_ids": ds_old_ids,
                    "propagate_to_semantics": propagate_sem,
                    "handle_incoming_links": handle_incoming,
                    "expiry_reason": expiry_reason,
                    "replaced_by_so_hieu": so_hieu_moi,
                    "source_new_chunk_id": item.get("source_new_chunk_id"),
                    "status": "pending",
                }
            )
            dem_exp_scheduled += 1
            continue

        # Chế độ "immediate": chụp before_payload trước khi tắt ngay lập tức
        for oid in ds_old_ids:
            if store.has_parent(oid):
                _chup_before_state(oid, store, snapshot_before_parents, snapshot_before_semantics)
                # Chụp luôn các chunk đời cũ hơn đang trỏ replaced_by_chunk_id tới oid (nếu cần xử lý liên kết ngược)
                for incoming in store.find_incoming_replacements(oid):
                    _chup_before_state(incoming["chunk_id"], store, snapshot_before_parents, snapshot_before_semantics)

        ke_hoach_het_hl_ngay.append(
            {
                "target_law_code": target_law,
                "scope": scope,
                "effective_date": effective_date,
                "target_old_chunk_ids": ds_old_ids,
                "propagate_to_semantics": propagate_sem,
                "handle_incoming_links": handle_incoming,
                "expiry_reason": expiry_reason,
                "source_new_chunk_id": item.get("source_new_chunk_id"),
            }
        )
        if scope == "full_law" and target_law:
            cac_muc_lifecycle.append(
                {
                    "so_hieu": target_law,
                    "reason": expiry_reason,
                    "replaced_by_so_hieu": so_hieu_moi,
                    "batch_id": batch_id,
                }
            )

    # Gom toàn bộ Semantic Chunk con của những Parent mới được duyệt upsert
    cac_semantic_can_upsert: list[dict[str, Any]] = []
    for p in cac_parent_can_upsert:
        cac_semantic_can_upsert.extend(nhom_sem_theo_parent.get(p["chunk_id"], []))

    # Danh sách chunk_id mới hoàn toàn (trước batch này chưa có trong kho) để phục vụ rollback xóa sạch
    inserted_new_ids: list[str] = []
    for p in cac_parent_can_upsert:
        if store.has_parent(p["chunk_id"]):
            _chup_before_state(p["chunk_id"], store, snapshot_before_parents, snapshot_before_semantics)
        else:
            inserted_new_ids.append(p["chunk_id"])
    for s in cac_semantic_can_upsert:
        if s["chunk_id"] not in snapshot_before_semantics:
            inserted_new_ids.append(s["chunk_id"])

    # Xác định đúng những mã số hiệu mới sẽ thêm vào law_lifecycle (tránh rollback xóa nhầm văn bản của batch cũ)
    so_hieu_lifecycle_truoc = _doc_so_hieu_lifecycle_da_co(lifecycle_file, store)
    # List comprehension lấy danh sách số hiệu thực sự do batch hiện tại thêm mới
    added_lifecycle_codes = [
        str(m.get("so_hieu") or "").strip()
        for m in cac_muc_lifecycle
        if str(m.get("so_hieu") or "").strip() and str(m.get("so_hieu") or "").strip() not in so_hieu_lifecycle_truoc
    ]

    # --- Bước 1: Ghi Snapshot Rollback TRƯỚC KHI thực hiện bất kỳ lệnh ghi nào ---
    # List comprehension ghi nhận các form_chunk_id mới thêm trong batch này để rollback xóa sạch
    inserted_form_ids = [str(f["chunk_id"]) for f in cac_form_can_upsert]
    ban_ghi_audit = {
        "batch_id": batch_id,
        "applied_at": thoi_diem,
        "new_so_hieu": so_hieu_moi,
        "admin_note": admin_note,
        "inserted_chunk_ids": inserted_new_ids,
        "inserted_form_ids": inserted_form_ids,
        "before_parents": snapshot_before_parents,
        "before_semantics": snapshot_before_semantics,
        # Lưu đường dẫn tệp phụ để rollback_batch tự hoàn tác đồng bộ mà không cần truyền lại tham số
        "pending_file": str(pending_file) if pending_file is not None else None,
        "lifecycle_file": str(lifecycle_file) if lifecycle_file is not None else None,
        "added_lifecycle_codes": added_lifecycle_codes,
    }
    _ghi_audit_snapshot(ban_ghi_audit, store=store, audit_log_path=audit_log_path)

    # Bọc toàn bộ các bước ghi trong try/except để TỰ ĐỘNG ROLLBACK sạch nếu upsert/patch đứt giữa chừng
    kq_upsert_form = {"upserted_forms": 0}
    try:
        # --- Bước 2 (Lô 1): Upsert toàn bộ Parent + Semantic mới vào kho luật & Biểu mẫu vào kho biểu mẫu riêng ---
        kq_upsert = store.upsert_chunks(cac_parent_can_upsert, cac_semantic_can_upsert)
        if cac_form_can_upsert and hasattr(store, "upsert_form_chunks"):
            kq_upsert_form = store.upsert_form_chunks(cac_form_can_upsert)
            # Khi chạy kho thật (không phải Mock), đồng thời xuất tệp mẫu đơn độc lập ra thư mục extracted_forms/
            if not getattr(store, "is_mock", False):
                luu_cac_file_bieu_mau_doc_lap(cac_form_can_upsert, _PROJECT_ROOT, xoa_file_cu=False)

        # --- Bước 3 (Lô 2): Cập nhật payload cho các chunk cũ thuộc nhóm UPDATE_REPLACE ($0 re-embed) ---
        for muc in ke_hoach_patch_cu:
            oid = muc["old_chunk_id"]
            new_cid = muc["new_chunk_id"]
            che_do = muc["mode"]

            if che_do == "REPLACE_FULL_ARTICLE":
                store.update_payload(
                    oid,
                    {"status": "amended", "replaced_by_chunk_id": new_cid},
                    is_semantic=False,
                )
                # Đồng bộ status='amended' xuống toàn bộ Semantic Chunk con của Điều cũ
                for sem in store.list_children_semantics(oid):
                    store.update_payload(sem["chunk_id"], {"status": "amended"}, is_semantic=True)
                dem_replaced += 1

            elif che_do == "AMEND_PARTIAL_ATTACH_REF":
                # Sửa 1 phần Khoản/Điểm: GIỮ status='active' và gắn thêm new_cid vào law_references
                ban_ghi_cu = store.get_parent_silent(oid)
                ds_refs = list((ban_ghi_cu or {}).get("law_references") or [])
                if new_cid not in ds_refs:
                    ds_refs.append(new_cid)
                store.update_payload(
                    oid,
                    {"status": "active", "law_references": ds_refs},
                    is_semantic=False,
                )
                dem_partial += 1

        # --- Bước 4 (Lô 3): Thực thi hết hiệu lực ngay (immediate) & ghi lịch hẹn (scheduled) ---
        for muc_exp in ke_hoach_het_hl_ngay:
            propagate_sem = muc_exp["propagate_to_semantics"]
            handle_incoming = muc_exp["handle_incoming_links"]
            replacement_hint = muc_exp.get("source_new_chunk_id")

            for oid in muc_exp["target_old_chunk_ids"]:
                if not store.has_parent(oid):
                    continue
                store.update_payload(oid, {"status": "expired"}, is_semantic=False)
                dem_exp_now_parents += 1

                # Đồng bộ status='expired' cho toàn bộ Semantic con (chống rò rỉ chunk cũ khi search)
                if propagate_sem:
                    for sem in store.list_children_semantics(oid):
                        store.update_payload(sem["chunk_id"], {"status": "expired"}, is_semantic=True)
                        dem_exp_now_semantics += 1

                # Xử lý các chunk đời cũ hơn đang trỏ replaced_by_chunk_id tới oid sắp tắt
                if handle_incoming != "keep":
                    for incoming in store.find_incoming_replacements(oid):
                        inc_id = incoming["chunk_id"]
                        if handle_incoming == "repoint_to_replacement" and replacement_hint and store.has_parent(replacement_hint):
                            store.update_payload(inc_id, {"replaced_by_chunk_id": replacement_hint}, is_semantic=False)
                        else:
                            # Gỡ liên kết trỏ tới chunk expired để không vi phạm quy tắc toàn vẹn metadata
                            store.update_payload(inc_id, {"replaced_by_chunk_id": None}, is_semantic=False)

        _ghi_pending_effective(cac_muc_hen_ngay, store=store, pending_file=pending_file)
        _dong_bo_law_lifecycle(cac_muc_lifecycle, store=store, lifecycle_file=lifecycle_file)
    except Exception:
        # Nếu bất kỳ bước ghi nào thất bại giữa chừng -> tự động hoàn tác sạch bằng snapshot vừa lưu
        try:
            rollback_batch(
                batch_id=batch_id,
                store=store,
                audit_log_path=audit_log_path,
                pending_file=pending_file,
                lifecycle_file=lifecycle_file,
            )
        except Exception:
            # Không che khuất lỗi gốc khi auto-rollback gặp thêm sự cố mạng
            pass
        raise

    return {
        "batch_id": batch_id,
        "status": "applied",
        "applied_at": thoi_diem,
        "is_mock_store": bool(getattr(store, "is_mock", False)),
        "inserted_parents": kq_upsert["upserted_parents"],
        "inserted_semantics": kq_upsert["upserted_semantics"],
        "inserted_forms": kq_upsert_form["upserted_forms"],
        "replaced_full_articles": dem_replaced,
        "partial_attached_refs": dem_partial,
        "expired_immediate_parents": dem_exp_now_parents,
        "expired_immediate_semantics": dem_exp_now_semantics,
        "expired_scheduled_items": dem_exp_scheduled,
        "kept_active_by_human": dem_kept_active,
        "skipped_by_human": dem_skipped_human,
        "admin_note": admin_note,
    }


def rollback_batch(
    batch_id: str,
    store: Any,
    audit_log_path: Path | None = None,
    pending_file: Path | None = None,
    lifecycle_file: Path | None = None,
) -> dict[str, Any]:
    """Khôi phục nguyên trạng thái kho trước khi chạy batch_id (dùng set_payload không cần re-embed & hoàn tác YAML)."""
    ban_ghi: dict[str, Any] | None = None
    is_mock = bool(getattr(store, "is_mock", False))

    if is_mock:
        # Cú pháp [::-1] đảo ngược danh sách để lấy lần ghi gần nhất trùng batch_id
        for muc in store.memory_audit_logs[::-1]:
            if isinstance(muc, dict) and muc.get("batch_id") == batch_id:
                ban_ghi = muc
                break
    elif audit_log_path is not None and audit_log_path.exists():
        cac_dong = audit_log_path.read_text(encoding="utf-8").splitlines()
        # Cú pháp [::-1] duyệt từ dòng mới nhất về cũ nhất và bỏ qua an toàn các dòng JSON bị cắt cụt/hỏng
        for dong in cac_dong[::-1]:
            if not dong.strip():
                continue
            try:
                muc = json.loads(dong)
            except json.JSONDecodeError:
                continue
            if isinstance(muc, dict) and muc.get("batch_id") == batch_id:
                ban_ghi = muc
                break

    if ban_ghi is None:
        raise KeyError(f"Không tìm thấy snapshot rollback cho batch_id: '{batch_id}'.")

    # Bước 1: Xóa sạch các chunk luật & biểu mẫu mới hoàn toàn đã thêm trong lô này
    inserted_ids = list(ban_ghi.get("inserted_chunk_ids") or [])
    so_da_xoa = store.delete_chunks(inserted_ids)
    inserted_form_ids = list(ban_ghi.get("inserted_form_ids") or [])
    so_form_da_xoa = 0
    if inserted_form_ids and hasattr(store, "delete_form_chunks"):
        so_form_da_xoa = store.delete_form_chunks(inserted_form_ids)
        if not is_mock:
            # Xóa tệp biểu mẫu độc lập vừa sinh trong batch rollback
            for fcid in inserted_form_ids:
                (_PROJECT_ROOT / "ingestion_chunk" / "output" / "extracted_forms" / f"{fcid}.md").unlink(missing_ok=True)

    # Bước 2: Khôi phục nguyên trạng 13 field Parent và 5 field Semantic trước thời điểm chạy batch
    before_parents = ban_ghi.get("before_parents") or {}
    before_semantics = ban_ghi.get("before_semantics") or {}
    if before_parents or before_semantics:
        if is_mock:
            # Ở chế độ Mock RAM: upsert_chunks chạy 100% trong bộ nhớ, không gọi OpenRouter
            store.upsert_chunks(
                list(before_parents.values()),
                list(before_semantics.values()),
            )
        else:
            # Ở chế độ thật (QdrantChunkStore): ưu tiên dùng update_payload (Qdrant set_payload) để KHÔNG phụ thuộc OPENROUTER_API_KEY
            parents_can_upsert_lai: list[dict[str, Any]] = []
            semantics_can_upsert_lai: list[dict[str, Any]] = []
            co_point_exists = hasattr(store, "point_exists")

            # Duyệt từng Parent cần khôi phục metadata
            for cid, payload in before_parents.items():
                if not isinstance(payload, dict):
                    continue
                # Kiểm tra điểm có đang tồn tại trên kho không để gọi set_payload ($0 re-embed)
                ton_tai = store.point_exists(cid) if co_point_exists else store.has_parent(cid)
                if ton_tai:
                    # Dict comprehension chỉ giữ đúng các khóa thuộc hợp đồng 13 field Parent
                    patch_sach = {k: v for k, v in payload.items() if k in PARENT_REQUIRED_KEYS}
                    store.update_payload(cid, patch_sach, is_semantic=False)
                else:
                    parents_can_upsert_lai.append(payload)

            # Duyệt từng Semantic cần khôi phục metadata
            for sid, payload in before_semantics.items():
                if not isinstance(payload, dict):
                    continue
                ton_tai_sem = store.point_exists(sid) if co_point_exists else False
                if ton_tai_sem:
                    # Dict comprehension chỉ giữ đúng các khóa thuộc hợp đồng 5 field Semantic
                    patch_sach_sem = {k: v for k, v in payload.items() if k in SEMANTIC_REQUIRED_KEYS}
                    store.update_payload(sid, patch_sach_sem, is_semantic=True)
                else:
                    semantics_can_upsert_lai.append(payload)

            # Chỉ fallback sang upsert_chunks nếu thực sự có điểm đã bị xóa mất khỏi Qdrant
            if parents_can_upsert_lai or semantics_can_upsert_lai:
                store.upsert_chunks(parents_can_upsert_lai, semantics_can_upsert_lai)

    # Bước 3: Hoàn tác đồng bộ lịch hẹn pending_effective & danh sách law_lifecycle sinh ra bởi batch_id này
    if is_mock:
        # List comprehension giữ lại các lịch hẹn không thuộc batch_id đang rollback
        store.memory_pending_expiries = [
            item for item in store.memory_pending_expiries if item.get("batch_id") != batch_id
        ]
        # List comprehension giữ lại các mục lifecycle không thuộc batch_id đang rollback
        store.memory_lifecycle_updates = [
            item for item in store.memory_lifecycle_updates if item.get("batch_id") != batch_id
        ]
    else:
        # Toán tử if/else ưu tiên tham số truyền trực tiếp, nếu None thì lấy đường dẫn đã ghi trong snapshot
        pend_path = pending_file if pending_file is not None else (
            Path(ban_ghi["pending_file"]) if ban_ghi.get("pending_file") else None
        )
        lc_path = lifecycle_file if lifecycle_file is not None else (
            Path(ban_ghi["lifecycle_file"]) if ban_ghi.get("lifecycle_file") else None
        )
        # Set comprehension lấy các số hiệu luật đã được chính batch này thêm mới vào law_lifecycle.yaml
        added_codes = {
            str(code).strip() for code in (ban_ghi.get("added_lifecycle_codes") or []) if str(code).strip()
        }
        _hoan_tac_yaml_theo_batch(
            batch_id=batch_id,
            pending_path=pend_path,
            lifecycle_path=lc_path,
            added_lifecycle_codes=added_codes,
        )

    return {
        "batch_id": batch_id,
        "status": "rolled_back",
        "deleted_new_chunks": so_da_xoa,
        "deleted_new_forms": so_form_da_xoa,
        "restored_parents": len(before_parents),
        "restored_semantics": len(before_semantics),
    }
