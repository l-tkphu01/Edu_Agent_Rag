"""Quản lý Nhật ký Admin (admin_events.jsonl), Snapshot Rollback và Hàng chờ duyệt bền vững.

Tất cả tệp dữ liệu được lưu trong thư mục ingestion_chunk/output/ (mount volume Docker):
- admin_events.jsonl     : Lịch sử thao tác quản trị (nạp đầu, tạo lô duyệt, duyệt, hủy, rollback, hẹn giờ).
- update_audit_log.jsonl : Bản chụp trạng thái trước khi sửa phục vụ rollback nguyên lô theo batch_id.
- pending_reviews/*.json : Các lô chunking đang tạm dừng tại LangGraph interrupt() chờ admin duyệt.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


# Múi giờ Việt Nam (UTC+7)
_VN_TZ = timezone(timedelta(hours=7))

# Khóa luồng bảo đảm ghi nối tiếp JSONL an toàn khi nhiều request đến cùng lúc
_LOG_LOCK = threading.Lock()


def lay_thoi_gian_hien_tai_vn() -> str:
    """Trả về chuỗi thời gian ISO-8601 theo giờ Việt Nam (UTC+7)."""
    return datetime.now(_VN_TZ).isoformat(timespec="seconds")


def doc_jsonl_an_toan(duong_dan: Path) -> list[dict[str, Any]]:
    """Đọc từng dòng tệp JSONL ở chế độ nhị phân để tiết kiệm RAM và tránh lỗi mã hóa trên Windows."""
    if not duong_dan.exists():
        return []

    ket_qua: list[dict[str, Any]] = []
    with duong_dan.open("rb") as tep:
        # Đọc lần lượt từng dòng JSONL và chỉ giữ đối tượng JSON dạng dict hợp lệ
        for dong_byte in tep:
            if not dong_byte.strip():
                continue
            try:
                obj = json.loads(dong_byte.decode("utf-8"))
                # Bỏ qua các dòng JSON không phải dict (VD: mảng [1,2,3], số, chuỗi) để tránh crash AttributeError
                if isinstance(obj, dict):
                    ket_qua.append(obj)
            except Exception:
                # Bỏ qua dòng hỏng nếu lần ghi trước bị tắt nguồn đột ngột
                continue
    return ket_qua


def ghi_su_kien_admin(
    admin_events_path: Path,
    event_type: str,
    title: str,
    summary: str,
    batch_id: str = "",
    actor: str = "admin",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ghi thêm 1 sự kiện quản trị vào admin_events.jsonl và trả về bản ghi vừa lưu."""
    ban_ghi = {
        "event_id": f"evt-{datetime.now(_VN_TZ).strftime('%Y%m%d%H%M%S%f')[:17]}",  # Cắt 17 chữ số đầu làm mã sự kiện duy nhất
        "timestamp": lay_thoi_gian_hien_tai_vn(),
        "event_type": event_type,
        "title": title,
        "summary": summary,
        "batch_id": batch_id,
        "actor": actor,
        # Toán tử 'or {}' đổi giá trị None thành dict rỗng
        "details": details or {},
    }

    admin_events_path.parent.mkdir(parents=True, exist_ok=True)
    with _LOG_LOCK:
        with admin_events_path.open("a", encoding="utf-8") as tep:
            tep.write(json.dumps(ban_ghi, ensure_ascii=False) + "\n")
    return ban_ghi


def khoi_tao_log_nap_ban_dau(
    admin_events_path: Path,
    audit_log_path: Path,
    total_documents: int,
    parent_count: int,
    semantic_count: int,
    collection_name: str,
    batch_id: str = "init-20261221-77-laws",
) -> bool:
    """Ghi bản ghi khởi tạo kho ban đầu (chỉ ghi 1 lần nếu batch_id chưa có trong log)."""
    cac_su_kien = doc_jsonl_an_toan(admin_events_path)
    for sk in cac_su_kien:
        if sk.get("batch_id") == batch_id and sk.get("event_type") == "INITIAL_INGEST":
            return False

    # Ghi nhật ký quản trị dễ đọc
    ghi_su_kien_admin(
        admin_events_path=admin_events_path,
        event_type="INITIAL_INGEST",
        title="Nạp kho luật nền ban đầu vào Qdrant",
        summary=(
            f"Đã nạp {parent_count + semantic_count} điểm "
            f"({parent_count} Parent + {semantic_count} Semantic) từ {total_documents} văn bản "
            f"vào collection {collection_name}."
        ),
        batch_id=batch_id,
        actor="system",
        details={
            "total_documents": total_documents,
            "parent_count": parent_count,
            "semantic_count": semantic_count,
            "collection_name": collection_name,
        },
    )

    # Ghi mốc đối chiếu ban đầu vào update_audit_log.jsonl (đánh dấu không rollback xóa cả kho nền)
    cac_snapshot = doc_jsonl_an_toan(audit_log_path)
    da_co_snapshot = any(s.get("batch_id") == batch_id for s in cac_snapshot)
    if not da_co_snapshot:
        audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        ban_ghi_audit = {
            "batch_id": batch_id,
            "applied_at": lay_thoi_gian_hien_tai_vn(),
            "new_so_hieu": f"KHO-NEN-{total_documents}-VAN-BAN",
            "admin_note": "Nạp kho dữ liệu nền ban đầu (không dùng rollback để tránh xóa trắng hệ thống).",
            "inserted_chunk_ids": [],
            "before_parents": {},
            "before_semantics": {},
            "is_initial_seed": True,
        }
        with _LOG_LOCK:
            with audit_log_path.open("a", encoding="utf-8") as tep:
                tep.write(json.dumps(ban_ghi_audit, ensure_ascii=False) + "\n")
    return True


def lay_danh_sach_log_co_rollback(
    admin_events_path: Path,
    audit_log_path: Path,
    limit: int = 100,
) -> dict[str, Any]:
    """Đọc danh sách log Admin mới nhất kèm cờ can_rollback cho các lô cập nhật thật."""
    cac_su_kien = doc_jsonl_an_toan(admin_events_path)
    cac_snapshot = doc_jsonl_an_toan(audit_log_path)

    # Tập các batch_id đã từng được rollback để không hiện nút hoàn tác lần 2
    da_rollback: set[str] = set()
    for sk in cac_su_kien:
        if sk.get("event_type") == "BATCH_ROLLBACK" and sk.get("batch_id"):
            da_rollback.add(str(sk["batch_id"]))

    # Tạo bảng tra nhanh batch_id -> thông tin snapshot rollback
    ban_do_snapshot: dict[str, dict[str, Any]] = {}
    for snap in cac_snapshot:
        bid = str(snap.get("batch_id") or "")
        if not bid or snap.get("is_initial_seed"):
            continue
        inserted_len = len(snap.get("inserted_chunk_ids") or [])
        before_len = len(snap.get("before_parents") or {})
        ban_do_snapshot[bid] = {
            "batch_id": bid,
            "applied_at": snap.get("applied_at", ""),
            "new_so_hieu": snap.get("new_so_hieu", ""),
            "inserted_count": inserted_len,
            "modified_old_count": before_len,
            "rolled_back": bid in da_rollback,
            "can_rollback": (bid not in da_rollback) and (inserted_len > 0 or before_len > 0),
        }

    # Kẹp limit trong khoảng [1, 500] để tránh lỗi slice âm [:-1] hoặc đọc quá lớn
    safe_limit = max(1, min(500, int(limit)))
    # Đảo ngược danh sách sự kiện để sự kiện mới nhất nằm trên đầu; [::-1] đảo thứ tự, [:safe_limit] cắt đúng giới hạn
    su_kien_moi_nhat = cac_su_kien[::-1][:safe_limit]
    for sk in su_kien_moi_nhat:
        bid = str(sk.get("batch_id") or "")
        snap_info = ban_do_snapshot.get(bid)
        if snap_info and sk.get("event_type") == "BATCH_APPLIED":
            sk["can_rollback"] = snap_info["can_rollback"]
            sk["rolled_back"] = snap_info["rolled_back"]
        else:
            sk["can_rollback"] = False
            sk["rolled_back"] = bid in da_rollback

    # Liệt kê danh sách các lô có thể rollback
    ds_rollback = list(ban_do_snapshot.values())[::-1]
    return {"events": su_kien_moi_nhat, "rollbackable_batches": ds_rollback}


def _duong_dan_phien_an_toan(pending_dir: Path, session_id: str) -> Path | None:
    """Tạo và xác thực đường dẫn tệp chờ duyệt nằm hoàn toàn trong pending_dir (chống path traversal)."""
    # Chặn sớm session_id rỗng, sai kiểu hoặc chứa ký tự điều hướng/null byte
    if not isinstance(session_id, str) or not session_id:
        return None
    if "/" in session_id or "\\" in session_id or ".." in session_id or "\x00" in session_id:
        return None
    base_dir = pending_dir.resolve()
    # Bọc resolve() trong try/except tránh lỗi hệ điều hành với ký tự đường dẫn lạ
    try:
        tep = (base_dir / f"{session_id}.json").resolve()
    except (OSError, ValueError):
        return None
    # Xác nhận đường dẫn đích nằm tuyệt đối bên trong thư mục pending_dir
    if not tep.is_relative_to(base_dir):
        return None
    return tep


def luu_phien_cho_duyet(pending_dir: Path, session_id: str, payload: dict[str, Any]) -> Path:
    """Lưu gói chờ duyệt (ReviewBatch + chunk mới) ra đĩa để không mất khi khởi động lại container."""
    pending_dir.mkdir(parents=True, exist_ok=True)
    tep = _duong_dan_phien_an_toan(pending_dir, session_id)
    # Từ chối lưu nếu session_id chứa ký tự path traversal hoặc trỏ ra ngoài pending_dir
    if tep is None:
        raise ValueError(f"session_id chờ duyệt không hợp lệ: {session_id!r}")
    tep.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return tep


def doc_phien_cho_duyet(pending_dir: Path, session_id: str) -> dict[str, Any] | None:
    """Đọc 1 phiên chờ duyệt theo session_id từ đĩa (trả None nếu tệp thiếu hoặc JSON hỏng)."""
    tep = _duong_dan_phien_an_toan(pending_dir, session_id)
    # Trả None ngay nếu session_id không an toàn hoặc tệp chưa tồn tại
    if tep is None or not tep.exists():
        return None
    # Bọc đọc và giải mã JSON trong try/except để tệp hỏng không gây crash HTTP 500
    try:
        du_lieu = json.loads(tep.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    # Toán tử if/else chỉ trả về khi nội dung JSON là đối tượng dict hợp lệ
    return du_lieu if isinstance(du_lieu, dict) else None


def xoa_phien_cho_duyet(pending_dir: Path, session_id: str) -> None:
    """Xóa tệp phiên chờ duyệt sau khi admin đã duyệt hoặc hủy."""
    tep = _duong_dan_phien_an_toan(pending_dir, session_id)
    # Chỉ xóa khi đường dẫn hợp lệ và tệp tồn tại trong pending_dir
    if tep is not None and tep.exists():
        tep.unlink()


def liet_ke_phien_cho_duyet(pending_dir: Path) -> list[dict[str, Any]]:
    """Trả về danh sách tóm tắt toàn bộ các lô chunking đang chờ admin duyệt."""
    if not pending_dir.exists():
        return []

    ket_qua: list[dict[str, Any]] = []
    # Sắp xếp tệp mới nhất lên đầu bằng lambda lấy thời điểm chỉnh sửa tệp
    cac_tep = sorted(pending_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for tep in cac_tep:
        try:
            du_lieu = json.loads(tep.read_text(encoding="utf-8"))
        except Exception:
            continue
        # Bỏ qua tệp JSON không phải đối tượng dict hợp lệ
        if not isinstance(du_lieu, dict):
            continue
        rb = du_lieu.get("review_batch") or {}
        attn = du_lieu.get("attention_required") or {}
        auto_pass = du_lieu.get("auto_pass") or []
        ket_qua.append(
            {
                "session_id": du_lieu.get("session_id", tep.stem),
                "created_at": du_lieu.get("created_at", ""),
                "filename": du_lieu.get("filename", ""),
                "batch_id": rb.get("batch_id", ""),
                "new_document": rb.get("new_document") or {},
                "attention_count": int(attn.get("total_attention", 0)),
                "auto_pass_count": len(auto_pass),
                "elapsed_ms": du_lieu.get("elapsed_ms", 0),
                "validation_errors_count": len(du_lieu.get("validation_errors") or []),
            }
        )
    return ket_qua
