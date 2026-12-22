"""Backend HTTP đa luồng hợp nhất cho Edu_Agent_Rag (chạy trên 0.0.0.0:8010 trong Docker).

Cung cấp đầy đủ 3 nhóm route trên 1 cổng duy nhất (không cần cài thêm FastAPI/Uvicorn):
1. Static UI (frontend/dist/) : phục vụ Giao diện Hỏi đáp (/) và Giao diện Admin (/admin).
2. Node 1 API (giữ tương thích) : /test/1_nodeQueryRewrite, /cancel, /review.
3. Admin Chunking API (Qdrant thật):
   - GET  /admin/overview                : thống kê trực tiếp collection edu_law_bge_m3.
   - GET  /admin/chunks                  : tra cứu, lọc & xem metadata 13/5 field trong Qdrant.
   - GET  /admin/pending-reviews         : danh sách các lô đang chờ admin duyệt.
   - GET  /admin/pending-reviews/<id>    : chi tiết 1 lô (tách rõ Cần lưu ý & Tự động cho qua).
   - POST /admin/ingest/analyze          : chạy agent_update_chunk (DeepSeek thật) -> dừng chờ duyệt.
   - POST /admin/ingest/decision         : duyệt chọn lọc / duyệt hàng loạt / hủy (ghi log & rollback snapshot).
   - GET  /admin/logs                    : lịch sử log admin kèm cờ rollback.
   - POST /admin/rollback                : hoàn tác nguyên lô theo batch_id trên Qdrant thật.
   - GET  /admin/scheduled-expiries      : xem lịch hẹn hết hiệu lực trong pending_effective.yaml.
   - POST /admin/scheduled-expiries/run  : kích hoạt các mục hết hiệu lực đã đến ngày.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import mimetypes
import os
import queue
import re
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import yaml

# Đường dẫn gốc dự án (/app trong Docker, e:\TLCN khi chạy local)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ADMIN_API_DIR = PROJECT_ROOT / "admin_api"
AGENT_NODE_DIR = PROJECT_ROOT / "agent_node"
AGENT_UPDATE_DIR = PROJECT_ROOT / "agent_update_chunk"
INGESTION_DIR = PROJECT_ROOT / "ingestion_chunk"
TEST_NODES_DIR = PROJECT_ROOT / "test_nodes"
NODE1_TEST_DIR = TEST_NODES_DIR / "1_testQueryRewrite"
UPDATE_TEST_DIR = TEST_NODES_DIR / "test_agent_update_chunk"
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
PUBLIC_LAWS_DIR = PROJECT_ROOT / "public" / "laws"

for duong_dan in (
    str(ADMIN_API_DIR),
    str(AGENT_NODE_DIR),
    str(AGENT_UPDATE_DIR),
    str(INGESTION_DIR),
    str(TEST_NODES_DIR),
):
    if duong_dan not in sys.path:
        sys.path.insert(0, duong_dan)

import edu_rag_pipeline as rag_pipeline
from admin_auth_service import AdminAuthService
from auth_service import AuthService
from chunk_editor import (
    add_chunk_to_pending_review,
    build_parent_chunk_13,
    delete_chunk_from_pending_review,
    fetch_raw_chunk_payload,
    update_chunk_in_pending_review,
    validate_chunk_for_upsert,
)
from feedback_service import FeedbackService
from pdf_ocr_service import check_ocr_health, run_pdf_ocr_to_markdown
from backend_utils import validate_safe_url
from session_store import SessionStore, make_user_thread_id, sanitize_thread_id, strip_user_thread_prefix

from admin_log import (
    doc_phien_cho_duyet,
    ghi_su_kien_admin,
    lay_danh_sach_log_co_rollback,
    lay_thoi_gian_hien_tai_vn,
    liet_ke_phien_cho_duyet,
    luu_phien_cho_duyet,
    xoa_phien_cho_duyet,
)
from apply_scheduled_expiries import chay_kich_hoat_het_hieu_luc_hen_ngay
from graph import build_update_chunk_graph
from ingest_qdrant import nap_bien_moi_truong_tu_env
from qdrant_applier import apply_human_batch_decision, rollback_batch
from store import QdrantChunkStore

# Đọc .env nếu chạy local ngoài Docker (trong Docker Compose đã truyền env_file)
nap_bien_moi_truong_tu_env(PROJECT_ROOT / ".env")

# Các đường dẫn dữ liệu bền vững (được mount volume trong docker-compose.yml)
OUTPUT_DIR = INGESTION_DIR / "output"
ADMIN_EVENTS_PATH = OUTPUT_DIR / "admin_events.jsonl"
AUDIT_LOG_PATH = OUTPUT_DIR / "update_audit_log.jsonl"
PENDING_REVIEWS_DIR = OUTPUT_DIR / "pending_reviews"
UPLOADED_DOCS_DIR = OUTPUT_DIR / "uploaded_docs"
LIFECYCLE_PATH = INGESTION_DIR / "law_lifecycle.yaml"
PENDING_EFFECTIVE_PATH = INGESTION_DIR / "pending_effective.yaml"
INGESTION_CONFIG_PATH = INGESTION_DIR / "config.yaml"

# Múi giờ Việt Nam (UTC+7)
_VN_TZ = timezone(timedelta(hours=7))

# Khóa quản lý hủy request đang chạy cho Node 1 & luồng Chat Pipeline (lưu danh sách (event, owner_uid, owner_ip))
_CANCEL_LOCK = threading.Lock()
_ACTIVE_REQUESTS: dict[str, list[tuple[threading.Event, str, str]]] = {}

# Khởi tạo SessionStore (ưu tiên Supabase Postgres + LangGraph PostgresSaver, tự xóa sau 30 ngày)
_SESSION_STORE = SessionStore(sqlite_path=OUTPUT_DIR / "chat_sessions.sqlite3")
# Dịch vụ xác thực tài khoản (Họ tên, username, email, mật khẩu scrypt + OTP 6 số SMTP) dùng chung kết nối DB
_AUTH_SERVICE = AuthService(session_store=_SESSION_STORE)
# Dịch vụ xác thực Admin tách biệt hoàn toàn (scrypt password + scrypt secret key + SHA-256 token 12h)
_ADMIN_AUTH = AdminAuthService(session_store=_SESSION_STORE)
# Dịch vụ lưu Đánh giá Hữu ích & Góp ý rà soát thông tin (Supabase Postgres, fallback SQLite)
_FEEDBACK_SERVICE = FeedbackService(session_store=_SESSION_STORE)
# Graph downstream compile ĐÚNG 1 LẦN dùng chung mọi phiên — mỗi phiên chỉ khác thread_id / context
_SHARED_DOWNSTREAM_GRAPH = rag_pipeline.build_downstream_graph(checkpointer=_SESSION_STORE.checkpointer)
# Graph stateless riêng cho chế độ Khách (không ghi checkpoint xuống Supabase Postgres)
_GUEST_STATELESS_GRAPH = rag_pipeline.build_downstream_graph(checkpointer=None)

# Giới hạn tần suất gọi API theo IP (sliding window 60s) kèm tự dọn khóa rỗng chống rò rỉ RAM
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, deque[float]] = {}
_RATE_OPS_COUNT = 0
_RATE_SWEEP_EVERY_OPS = 32
_MAX_RATE_BUCKETS = 4096
CHAT_RATE_LIMIT_PER_MIN = int(os.getenv("CHAT_RATE_LIMIT_PER_MIN", "60"))
ADMIN_LOGIN_RATE_LIMIT_PER_MIN = int(os.getenv("ADMIN_LOGIN_RATE_LIMIT_PER_MIN", "15"))

# Cache nhẹ danh sách payload khi browse Admin (tự làm mới mỗi khi có ghi/rollback/xóa)
_CACHE_LOCK = threading.Lock()
_CHUNKS_CACHE: dict[str, Any] = {"loaded_at": 0.0, "points": []}
_CACHE_TTL_SEC = 15.0


def _tao_qdrant_store_that() -> QdrantChunkStore:
    """Khởi tạo QdrantChunkStore kết nối trực tiếp container Qdrant theo biến môi trường."""
    cfg_ing = yaml.safe_load(INGESTION_CONFIG_PATH.read_text(encoding="utf-8"))
    cfg_qdrant = cfg_ing["qdrant"]
    cfg_emb = cfg_ing["embedding"]
    # Ưu tiên QDRANT_URL trong env (http://qdrant:6333 khi chạy Docker Compose)
    qdrant_url = (os.getenv(str(cfg_qdrant["url_env"])) or str(cfg_qdrant["default_url"])).strip()
    return QdrantChunkStore(
        qdrant_url=qdrant_url,
        collection_name=str(cfg_qdrant["collection_name"]),
        form_collection_name=str(cfg_qdrant.get("form_collection_name") or "edu_form_templates_bge_m3"),
        dense_vector_name=str(cfg_qdrant["dense_vector_name"]),
        sparse_vector_name=str(cfg_qdrant["sparse_vector_name"]),
        embedding_config=cfg_emb,
    )


def _xoa_cache_chunks() -> None:
    """Làm mới cache sau mỗi lần duyệt cập nhật, rollback hoặc chạy hết hiệu lực."""
    with _CACHE_LOCK:
        _CHUNKS_CACHE["loaded_at"] = 0.0
        _CHUNKS_CACHE["points"] = []


def _lay_toan_bo_payload_qdrant(store: QdrantChunkStore, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Đọc toàn bộ payload trong edu_law_bge_m3 (chỉ giữ trường cần cho trang Admin, có cache 15s)."""
    now = time.monotonic()
    with _CACHE_LOCK:
        if (not force_refresh) and _CHUNKS_CACHE["points"] and (now - _CHUNKS_CACHE["loaded_at"] < _CACHE_TTL_SEC):
            return _CHUNKS_CACHE["points"]

    tat_ca: list[dict[str, Any]] = []
    offset = None
    while True:
        cac_diem, offset = store.client.scroll(
            collection_name=store.collection_name,
            limit=512,
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )
        for diem in cac_diem:
            if diem.payload:
                tat_ca.append(dict(diem.payload))
        if offset is None:
            break

    with _CACHE_LOCK:
        _CHUNKS_CACHE["loaded_at"] = time.monotonic()
        _CHUNKS_CACHE["points"] = tat_ca
    return tat_ca


def _tach_nhom_duyet_admin(
    review_batch: dict[str, Any],
    validation_errors: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Phân tách ReviewBatch thành đúng 2 nhóm dễ hiểu cho Admin:

    1. attention_required (Cần lưu ý / Bắt buộc xem duyệt):
       - OCR_REVIEW     (lỗi chính tả / xót chữ OCR — mặc định CHẶN không nạp DB)
       - UPDATE_REPLACE (luật thay thế / sửa đổi / bổ sung 1 phần)
       - EXPIRE         (luật hết hạn / bãi bỏ kèm expiry_settings chi tiết)
       - SKIPPED        (trùng lặp content_sha256)
       - validation_errors (nếu có cảnh báo kiểm định)
    2. auto_pass (Phù hợp — Tự động cho qua):
       - Các chunk NEW hợp lệ, sạch lỗi OCR, không cảnh báo, không sửa/thay thế/hết hạn.
    """
    groups = review_batch.get("groups") or {}
    ocr_list = list(groups.get("OCR_REVIEW") or [])
    upd_list = list(groups.get("UPDATE_REPLACE") or [])
    exp_list = list(groups.get("EXPIRE") or [])
    skip_list = list(groups.get("SKIPPED") or [])
    new_list = list(groups.get("NEW") or [])
    form_list = list(groups.get("FORM_TEMPLATE") or [])

    # Các chunk mới nằm trong NEW và biểu mẫu trong FORM_TEMPLATE đều đưa vào danh sách cho phép chọn duyệt
    auto_pass: list[dict[str, Any]] = []
    for item in new_list:
        ban_sao = dict(item)
        ban_sao["selected"] = True
        ban_sao["auto_pass"] = True
        auto_pass.append(ban_sao)
    for item in form_list:
        ban_sao = dict(item)
        ban_sao["selected"] = True
        ban_sao["auto_pass"] = True
        ban_sao["is_form_template"] = True
        auto_pass.append(ban_sao)

    attention_required = {
        "OCR_REVIEW": ocr_list,
        "UPDATE_REPLACE": upd_list,
        "EXPIRE": exp_list,
        "SKIPPED": skip_list,
        "FORM_TEMPLATE": form_list,
        "validation_errors": list(validation_errors or []),
        "total_attention": (
            len(ocr_list)
            + len(upd_list)
            + len(exp_list)
            + len(skip_list)
            + len(validation_errors or [])
        ),
    }
    return (attention_required, auto_pass)


def _chuan_hoa_ten_file_md(raw_name: str, so_hieu: str) -> str:
    """Làm sạch tên tệp Markdown tải lên để lưu an toàn trong uploaded_docs/."""
    ten_goc = raw_name.strip() or f"{so_hieu or 'van-ban-moi'}.md"
    ten_goc = Path(ten_goc).name
    ten_sach = re.sub(r"[^A-Za-z0-9._-]+", "-", ten_goc).strip("-")
    if not ten_sach.lower().endswith(".md"):
        ten_sach = f"{ten_sach}.md"
    return ten_sach


def _tu_trich_metadata_tu_markdown(
    noi_dung: str,
    filename: str = "",
    today_iso: str = "",
) -> dict[str, str]:
    """Tự nhận diện so_hieu, loai_van_ban, ten_van_ban và ngay_ban_hanh (YYYY-MM-DD) từ nội dung OCR/Markdown."""
    dau = noi_dung[:3000]
    cuoi = noi_dung[-2000:] if len(noi_dung) > 2000 else noi_dung

    # 1. Số hiệu văn bản (ưu tiên trong nội dung đầu trang 1, sau đó đến tên file)
    so_hieu = ""
    khop_sh = re.search(
        r"\b(\d{1,3}/(?:\d{4}/)?(?:QH\d{1,2}|NĐ-CP|ND-CP|NQ-CP|NQ-QH\d{1,2}|NQ-UBTVQH\d{1,2}|TT-[A-ZĐ]{2,10}|TTLT-[A-ZĐ\-]{3,15}|QĐ-TTg|QD-TTg|VBHN-[A-ZĐ\-]{2,12}))\b",
        dau,
        flags=re.IGNORECASE,
    )
    if khop_sh:
        so_hieu = khop_sh.group(1).strip().upper().replace("ND-CP", "NĐ-CP").replace("QD-TTG", "QĐ-TTg").replace("TT-BGDDT", "TT-BGDĐT")
    elif filename:
        stem = Path(filename).stem
        khop_fn = re.search(r"(\d{1,3})-(\d{4})-([A-Za-z]+(?:-[A-Za-z]+)?)", stem)
        if khop_fn:
            loai_fn = khop_fn.group(3).upper().replace("ND-CP", "NĐ-CP").replace("QD-TTG", "QĐ-TTg").replace("TT-BGDDT", "TT-BGDĐT")
            so_hieu = f"{khop_fn.group(1)}/{khop_fn.group(2)}/{loai_fn}"
        else:
            khop_vbhn = re.search(r"(\d{1,3})-(VBHN-[A-Za-z]+)", stem, flags=re.IGNORECASE)
            if khop_vbhn:
                so_hieu = f"{khop_vbhn.group(1)}/{khop_vbhn.group(2).upper().replace('BGDDT', 'BGDĐT')}"
            else:
                so_hieu = stem
    if not so_hieu:
        so_hieu = "VAN-BAN-MOI"

    # 2. Ngày ban hành YYYY-MM-DD (tìm 'ngày DD tháng MM năm YYYY' ở đầu trang 1, rồi ở cuối văn bản)
    ngay_iso = ""
    for vung in (dau, cuoi):
        khop_ngay = re.search(
            r"ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+(\d{4})",
            vung,
            flags=re.IGNORECASE,
        )
        if khop_ngay:
            dd, mm, yyyy = int(khop_ngay.group(1)), int(khop_ngay.group(2)), int(khop_ngay.group(3))
            if 1 <= mm <= 12 and 1 <= dd <= 31:
                ngay_iso = f"{yyyy:04d}-{mm:02d}-{dd:02d}"
                break
    if not ngay_iso:
        ngay_iso = today_iso or datetime.now(_VN_TZ).strftime("%Y-%m-%d")

    # 3. Loại văn bản & Tên văn bản (từ dòng tiêu đề ngay sau NGHỊ ĐỊNH / NGHỊ QUYẾT / THÔNG TƯ / LUẬT / QUYẾT ĐỊNH)
    loai_vb = ""
    ten_vb = ""
    dong_list = [d.strip() for d in dau.splitlines() if d.strip() and not d.strip().startswith("<!--")]
    loai_map = [
        ("VĂN BẢN HỢP NHẤT", "Văn bản hợp nhất"),
        ("NGHỊ QUYẾT", "Nghị quyết"),
        ("NGHỊ ĐỊNH", "Nghị định"),
        ("THÔNG TƯ LIÊN TỊCH", "Thông tư liên tịch"),
        ("THÔNG TƯ", "Thông tư"),
        ("QUYẾT ĐỊNH", "Quyết định"),
        ("LUẬT", "Luật"),
    ]
    dung_re = re.compile(r"^(Căn cứ|QUỐC HỘI|CHÍNH PHỦ|BỘ TRƯỞNG|QUYẾT NGHỊ|QUYẾT ĐỊNH:|Chương\b|#{1,3}\s*Điều\b|Điều\s+\d)", re.IGNORECASE)
    for idx, dong in enumerate(dong_list[:35]):
        upper_d = dong.upper()
        matched_label = ""
        for pat, label in loai_map:
            if pat in upper_d and len(dong) <= 180 and not dong.lower().startswith("căn cứ"):
                matched_label = label
                break
        if matched_label:
            loai_vb = matched_label
            # Gom tối đa 4 dòng mô tả tên văn bản ngay bên dưới tiêu đề loại văn bản
            ten_parts: list[str] = []
            for j in range(idx + 1, min(idx + 6, len(dong_list))):
                cand = dong_list[j]
                if dung_re.match(cand):
                    break
                ten_parts.append(cand)
                if len(" ".join(ten_parts)) >= 220:
                    break
            if ten_parts:
                ten_vb = re.sub(r"\s+", " ", " ".join(ten_parts)).strip(" .,:;")
            break

    if not ten_vb:
        ten_vb = f"{loai_vb} {so_hieu}".strip() if loai_vb else so_hieu

    return {
        "so_hieu": so_hieu,
        "loai_van_ban": loai_vb,
        "ten_van_ban": ten_vb[:260],
        "ngay_ban_hanh": ngay_iso,
    }


def _dam_bao_frontmatter_markdown(
    markdown_text: str,
    so_hieu: str,
    original_law_name: str,
    effective_date: str,
    filename: str = "",
    today_iso: str = "",
) -> str:
    """Bảo đảm Markdown luôn có YAML frontmatter hợp lệ (tự trích metadata từ OCR nếu admin để trống)."""
    noi_dung = markdown_text.lstrip("\ufeff").strip()
    # Nếu đã có khối YAML frontmatter thật sự hợp lệ (không phải ---\n--- rỗng) thì giữ nguyên
    khop_cu = re.match(r"^---\s*\n(.*?)\n---\s*\n", noi_dung, flags=re.DOTALL)
    if khop_cu:
        try:
            fm_cu = yaml.safe_load(khop_cu.group(1))
            if isinstance(fm_cu, dict) and fm_cu.get("so_hieu") and fm_cu.get("ngay_ban_hanh"):
                return noi_dung + "\n"
        except Exception:
            pass
        # Nếu frontmatter cũ bị rỗng hoặc thiếu trường -> gỡ phần --- ... --- cũ để tạo lại chuẩn
        noi_dung = noi_dung[khop_cu.end() :].lstrip()

    tu_trich = _tu_trich_metadata_tu_markdown(noi_dung, filename=filename, today_iso=today_iso)
    eff_so_hieu = so_hieu.strip() or tu_trich["so_hieu"]
    eff_ten_vb = original_law_name.strip() or tu_trich["ten_van_ban"]
    eff_ngay = effective_date.strip() or tu_trich["ngay_ban_hanh"]

    fm_dict: dict[str, str] = {
        "so_hieu": eff_so_hieu,
        "ten_van_ban": eff_ten_vb,
        "ngay_ban_hanh": eff_ngay,
    }
    if tu_trich.get("loai_van_ban"):
        fm_dict["loai_van_ban"] = tu_trich["loai_van_ban"]
    if effective_date.strip():
        fm_dict["ngay_hieu_luc"] = effective_date.strip()

    yaml_str = yaml.safe_dump(fm_dict, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{yaml_str}\n---\n\n{noi_dung}\n"


def _doc_pending_effective() -> list[dict[str, Any]]:
    """Đọc danh sách lịch hẹn hết hiệu lực trong pending_effective.yaml."""
    if not PENDING_EFFECTIVE_PATH.exists():
        return []
    try:
        du_lieu = yaml.safe_load(PENDING_EFFECTIVE_PATH.read_text(encoding="utf-8")) or {}
        if isinstance(du_lieu, dict) and isinstance(du_lieu.get("pending_expiries"), list):
            return list(du_lieu["pending_expiries"])
    except Exception:
        return []
    return []


def _load_node7_module():
    """Nạp module thật agent_node/7_nodeWebAgenticSearch/7_nodeWebAgenticSearch.py bằng importlib."""
    node7_py = AGENT_NODE_DIR / "7_nodeWebAgenticSearch" / "7_nodeWebAgenticSearch.py"
    spec = importlib.util.spec_from_file_location("node7_web_search_mod", node7_py)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _demo_mock_web_search_runner(tagged_query: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """Kết quả Perplexity Search API giả lập chỉ dùng khi client chủ động truyền _use_mock=true."""
    return {
        "id": "mock-pplx-search",
        "results": [
            {
                "title": "Nghị định quy định học phí và hỗ trợ sinh viên sư phạm",
                "url": "https://vbpl.vn/van-ban/chi-tiet/nghi-dinh-ho-tro-sinh-vien-su-pham--1",
                "snippet": "<b>Học sinh, sinh viên sư phạm</b> được hỗ trợ tiền đóng học phí và chi phí sinh hoạt theo quy định mới nhất.",
                "date": "2026-04-23",
            },
            {
                "title": "Trang giả mạo ngoài danh sách",
                "url": "https://vbpl.vn.evil.com/spam",
                "snippet": "Nội dung rác phải bị bộ lọc 2 lớp loại bỏ.",
                "date": "2026-04-23",
            },
            {
                "title": "Tổng hợp hướng dẫn trên Thư viện Pháp luật",
                "url": "https://thuvienphapluat.vn/van-ban/Giao-duc/sample.aspx",
                "snippet": "Tổng hợp bình luận tham khảo về chính sách hỗ trợ học phí.",
                "date": "2026-03-10",
            },
        ],
    }


def _demo_mock_web_llm_runner(role: str, cfg: dict[str, Any], messages: Any, max_tokens: int) -> dict[str, Any]:
    """LLM tổng hợp web giả lập chỉ dùng khi client chủ động truyền _use_mock=true."""
    return {
        "content": json.dumps(
            {
                "answer_status": "partial",
                "answer_text": "Kết quả mô phỏng từ vbpl.vn cho thấy học sinh, sinh viên sư phạm được hỗ trợ học phí và chi phí sinh hoạt theo quy định mới nhất. [1]",
                "cited_urls": ["https://vbpl.vn/van-ban/chi-tiet/nghi-dinh-ho-tro-sinh-vien-su-pham--1"],
                "missing_info_note": "Dữ liệu giả lập (_use_mock=true) dùng kiểm thử giao diện.",
            },
            ensure_ascii=False,
        )
    }


# --- Giữ nguyên các hàm hỗ trợ Node 1 từ test_nodes/test_server.py ---
def _load_node1_tester():
    """Nạp class QueryRewriteNodeTester từ file test của Node 1."""
    test_py = NODE1_TEST_DIR / "1_testQueryRewrite.py"
    spec = importlib.util.spec_from_file_location("node1_tester_mod", test_py)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.QueryRewriteNodeTester()


def _demo_mock_llm_runner(role, cfg, messages, max_tokens):
    """Mock runner dùng riêng khi client chủ động chọn _use_mock=true."""
    human_text = messages[-1][1]
    query_text = human_text.replace("<user_query>", "").replace("</user_query>", "").strip()
    payload = {
        "context_anchor": query_text,
        "items": [
            {"text": f"Quy định áp dụng cho: {query_text}"},
            {"text": f"Điều kiện và trường hợp liên quan đến: {query_text}"},
        ],
    }
    return {
        "content": json.dumps(payload, ensure_ascii=False),
        "response_metadata": {"finish_reason": "stop"},
    }


def _trich_bearer_token(headers: Any) -> str:
    """Lấy JWT từ header Authorization: Bearer <token>."""
    raw = str(headers.get("Authorization") or "").strip()
    if raw.lower().startswith("bearer "):
        # Cú pháp [7:] cắt bỏ tiền tố "Bearer "
        return raw[7:].strip()
    return ""


def _xac_dinh_nguoi_dung(headers: Any) -> dict[str, Any] | None:
    """Xác thực Bearer token trong bảng user_auth_sessions nếu client có gửi token hợp lệ."""
    token = _trich_bearer_token(headers)
    if not token:
        return None
    return _AUTH_SERVICE.get_user_by_token(token)


def _xac_dinh_admin(headers: Any) -> dict[str, Any] | None:
    """Xác thực Bearer token Admin CHỈ trong bảng admin_sessions (tách biệt hoàn toàn user thường)."""
    token = _trich_bearer_token(headers)
    if not token:
        return None
    return _ADMIN_AUTH.get_admin_by_token(token)


def _don_dep_rate_buckets_locked(now: float) -> None:
    """Dọn toàn bộ khóa IP hết hạn/rỗng khỏi _RATE_BUCKETS và kẹp trần bộ nhớ tối đa (gọi trong _RATE_LOCK)."""
    stale_keys: list[str] = []
    # Quét từng khóa IP để bỏ các mốc thời gian cũ hơn 60 giây
    for key, bucket in _RATE_BUCKETS.items():
        while bucket and (now - bucket[0]) > 60.0:
            bucket.popleft()
        # Gom các khóa đã rỗng để xóa hẳn khỏi dict
        if not bucket:
            stale_keys.append(key)
    # Xóa từng khóa rỗng khỏi RAM
    for key in stale_keys:
        _RATE_BUCKETS.pop(key, None)

    # Nếu tổng số IP vẫn vượt trần _MAX_RATE_BUCKETS thì loại bỏ các khóa hoạt động cũ nhất
    if len(_RATE_BUCKETS) >= _MAX_RATE_BUCKETS:
        # Sắp xếp khóa theo mốc request gần nhất tăng dần bằng lambda
        ordered = sorted(_RATE_BUCKETS.items(), key=lambda item: item[1][-1] if item[1] else 0.0)
        to_drop = len(_RATE_BUCKETS) - _MAX_RATE_BUCKETS + 1
        # Cú pháp [:to_drop] cắt đúng số lượng khóa cũ nhất cần thu hồi
        for key, _ in ordered[:to_drop]:
            _RATE_BUCKETS.pop(key, None)


def _kiem_tra_rate_limit(client_ip: str, max_per_min: int | None = None) -> bool:
    """Giới hạn tần suất gọi API theo cửa sổ trượt 60s cho từng IP và tự dọn khóa hết hạn khỏi RAM."""
    global _RATE_OPS_COUNT
    # Toán tử if/else dùng ngưỡng riêng (VD: đăng nhập Admin) hoặc ngưỡng chung CHAT_RATE_LIMIT_PER_MIN
    limit = CHAT_RATE_LIMIT_PER_MIN if max_per_min is None else max_per_min
    if limit <= 0:
        return True
    now = time.monotonic()
    with _RATE_LOCK:
        _RATE_OPS_COUNT += 1
        # Định kỳ dọn khóa hết hạn hoặc dọn ngay khi chạm trần bộ nhớ tối đa
        if _RATE_OPS_COUNT >= _RATE_SWEEP_EVERY_OPS or len(_RATE_BUCKETS) >= _MAX_RATE_BUCKETS:
            _don_dep_rate_buckets_locked(now)
            _RATE_OPS_COUNT = 0

        bucket = _RATE_BUCKETS.get(client_ip)
        # Loại bỏ các mốc thời gian đã quá 60 giây của IP hiện tại
        if bucket is not None:
            while bucket and (now - bucket[0]) > 60.0:
                bucket.popleft()
            # Xóa khóa nếu deque đã rỗng để không giữ rác trong dict
            if not bucket:
                _RATE_BUCKETS.pop(client_ip, None)
                bucket = None

        # Từ chối 429 nếu số lượt trong 60s gần nhất đã chạm hoặc vượt giới hạn
        if bucket is not None and len(bucket) >= limit:
            return False

        # Khởi tạo deque mới khi IP chưa có khóa trong dict
        if bucket is None:
            bucket = deque()
            _RATE_BUCKETS[client_ip] = bucket
        bucket.append(now)
        return True


def _demo_mock_pipeline_runners():
    """Tạo bộ runner giả lập tối thiểu khi UI/test chủ động gửi _use_mock=true (không đụng Qdrant)."""
    chunk_mau = {
        "chunk_id": "72-vbhn-vpqh-d85-parent",
        "original_law_name": "Luật Giáo dục (72/VBHN-VPQH)",
        "law_clause_title": "Điều 85. Học bổng, trợ cấp xã hội, hỗ trợ tiền đóng học phí và chi phí sinh hoạt",
        "issue_date": "2019-06-14",
        "status": "active",
        "source_url": "https://vbpl.vn",
        "public_source_path": "/public/laws/01_Nen-tang-giao-duc-va-nha-giao/43-2019-QH14_d197310.pdf",
        "updated_at": "2026-01-01",
        "law_references": [],
        "replaced_by_chunk_id": None,
        "char_start": 0,
        "content_sha256": "mock-d85",
        "text": (
            "Điều 85. Học bổng, trợ cấp xã hội, miễn, giảm học phí, hỗ trợ tiền đóng học phí và chi phí sinh hoạt. "
            "4. Học sinh, sinh viên sư phạm được hỗ trợ tiền đóng học phí và chi phí sinh hoạt trong toàn khóa học. "
            "Người được hưởng chính sách sau 02 năm kể từ khi tốt nghiệp nếu không công tác trong ngành giáo dục thì phải bồi hoàn."
        ),
        "is_parent": True,
        "parent_chunk_id": None,
    }

    class _MockPoint:
        """Điểm dữ liệu Qdrant giả lập cho chế độ _use_mock."""

        def __init__(self, pid: str, payload: dict[str, Any], score: float, vec: list[float]):
            """Lưu id, payload, score và vector giả lập."""
            self.id = pid
            self.payload = payload
            self.score = score
            self.vector = {"dense": vec}

    class _MockResp:
        """Kết quả query_points giả lập."""

        def __init__(self, points: list[_MockPoint]):
            """Gắn danh sách điểm giả lập."""
            self.points = points

    class _MockQdrant:
        """QdrantClient giả lập trả về 7 Parent khác nhau."""

        def _ds(self) -> list[_MockPoint]:
            """Sinh 7 Parent giả lập có vector đơn vị trực giao 1024 chiều (đúng chuẩn BGE-M3)."""
            out: list[_MockPoint] = []
            for idx in range(7):
                p = dict(chunk_mau)
                if idx > 0:
                    p["chunk_id"] = f"mock-d{idx}-parent"
                    p["law_clause_title"] = f"Điều {idx}. Quy định bổ trợ giáo dục số {idx}"
                    p["content_sha256"] = f"mock-sha-{idx}"
                    p["text"] = f"Điều {idx}. Quy định bổ trợ giáo dục số {idx}."
                # List comprehension tạo vector đơn vị 1024 chiều khớp ràng buộc của Node 3
                vec = [1.0 if j == idx else 0.0 for j in range(1024)]
                out.append(_MockPoint(f"pid-{idx}", p, 1.0 - idx * 0.05, vec))
            return out

        def query_points(self, **kwargs):
            """Trả về tập 7 Parent giả lập."""
            return _MockResp(self._ds())

        def retrieve(self, **kwargs):
            """Tra cứu Parent theo danh sách id."""
            # Dict comprehension lập bảng tra nhanh id -> point
            bang = {pt.id: pt for pt in self._ds()}
            # List comprehension trả đúng điểm khớp hoặc điểm đầu
            return [bang.get(i, self._ds()[0]) for i in (kwargs.get("ids") or [])]

        def scroll(self, **kwargs):
            """Quét toàn bộ 7 Parent giả lập cho bước Cosine."""
            return (self._ds(), None)

        def close(self) -> None:
            """Không cần đóng tài nguyên với mock client."""
            return None

    def _mock_embed(texts: list[str], cfg: dict[str, Any]) -> list[list[float]]:
        """Trả vector 1024 chiều khớp với _MockQdrant và chuẩn BGE-M3."""
        # List comprehension tạo vector đơn vị 1024 chiều (trùng chiều 0 với Điều 85) cho từng chuỗi đầu vào
        return [[1.0 if j == 0 else 0.0 for j in range(1024)] for _ in texts]

    def _mock_n2(role, cfg, messages, max_tokens):
        """Mock Node 2 trả về 1 câu q_policy."""
        return {
            "content": json.dumps({"status": "ok", "q_policy": "Chính sách hỗ trợ học phí sinh viên sư phạm"}, ensure_ascii=False),
            "response_metadata": {"finish_reason": "stop"},
        }

    def _mock_n6(role, cfg, messages, max_tokens):
        """Mock Node 6 cho cả Main (6b) và Verifier (6b2)."""
        sys_txt = str(messages[0][1] or "").lower()
        # Phân biệt đúng Agent Kiểm duyệt (6b2) theo cụm từ mở đầu duy nhất của SECTION:VERIFIER
        if "bạn là **agent kiểm duyệt trích dẫn pháp luật việt nam**" in sys_txt:
            return {
                "content": json.dumps(
                    {"verdict": "pass", "cleaned_answer_text": "", "issues": [], "rewrite_instruction": "", "unsupported_claims": []},
                    ensure_ascii=False,
                ),
                "response_metadata": {"finish_reason": "stop"},
            }
        return {
            "content": json.dumps(
                {
                    "answer_status": "sufficient",
                    "answer_text": (
                        "Theo khoản 4 Điều 85 Luật Giáo dục (72/VBHN-VPQH), học sinh, sinh viên sư phạm "
                        "được hỗ trợ tiền đóng học phí và chi phí sinh hoạt trong toàn khóa học. "
                        "Sau 02 năm kể từ khi tốt nghiệp nếu không công tác trong ngành giáo dục thì phải bồi hoàn."
                    ),
                    "citations": [
                        {
                            "chunk_id": "72-vbhn-vpqh-d85-parent",
                            "article": "Điều 85",
                            "clause": "Khoản 4",
                            "quote_snippet": "Học sinh, sinh viên sư phạm được hỗ trợ tiền đóng học phí và chi phí sinh hoạt trong toàn khóa học.",
                            "reason": "Quy định trực tiếp chế độ hỗ trợ",
                        }
                    ],
                    "missing_info_note": "",
                },
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    def _mock_n10a(role, cfg, messages, max_tokens):
        """Mock Node 10a tạo bản tóm tắt tích lũy."""
        return {
            "content": json.dumps(
                {"conversation_summary": "Đã hỏi về chế độ hỗ trợ học phí và sinh hoạt phí cho sinh viên sư phạm (Điều 85 K.4, 72/VBHN-VPQH)."},
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    return {
        "node2_llm_runner": _mock_n2,
        "node3_qdrant_client": _MockQdrant(),
        "node3_embed_fn": _mock_embed,
        "node6_llm_runner": _mock_n6,
        "node10a_llm_runner": _mock_n10a,
    }


def _dang_ky_request(request_id: str, owner_user_id: str = "", owner_ip: str = "") -> threading.Event:
    """Đăng ký event hủy cho request_id kèm chủ sở hữu (user_id, client_ip), hỗ trợ nhiều request trùng mã."""
    event = threading.Event()
    # Chỉ ghi nhận vào bảng đang chạy khi caller có truyền request_id
    if request_id:
        with _CANCEL_LOCK:
            ds = _ACTIVE_REQUESTS.setdefault(request_id, [])
            # Toán tử 'or ""' chuẩn hóa chủ sở hữu và IP về chuỗi an toàn
            ds.append((event, str(owner_user_id or ""), str(owner_ip or "")))
    return event


def _huy_request(request_id: str, caller_user_id: str = "", caller_ip: str = "") -> bool:
    """Kích hoạt hủy toàn bộ request khớp request_id và đúng quyền sở hữu (chặn hủy trộm giữa các client)."""
    if not request_id:
        return False
    # Toán tử 'or ""' chuẩn hóa thông tin người gọi hủy
    uid = str(caller_user_id or "")
    ip = str(caller_ip or "")
    with _CANCEL_LOCK:
        entries = _ACTIVE_REQUESTS.get(request_id)
        if not entries:
            return False
        cancelled_any = False
        # Duyệt từng request cùng mã và chỉ hủy các mục khớp quyền sở hữu
        for event, owner_uid, owner_ip in entries:
            # Nếu người gọi có Bearer token: bắt buộc khớp đúng user_id với request có chủ sở hữu
            if uid:
                # Toán tử if/else phân biệt request đã đăng nhập vs request khách
                allowed = (uid == owner_uid) if owner_uid else (not owner_ip or owner_ip == ip)
            else:
                # Người gọi không gửi token (Khách hoặc nút Hủy frontend): chỉ cho phép hủy từ đúng IP khởi tạo
                allowed = (not owner_ip) or (owner_ip == ip)
            if allowed:
                event.set()
                cancelled_any = True
        return cancelled_any


def _xoa_request(request_id: str, event: threading.Event) -> None:
    """Gỡ đúng event đã hoàn tất khỏi danh sách theo dõi và xóa hẳn khóa nếu không còn request nào."""
    if not request_id:
        return
    with _CANCEL_LOCK:
        entries = _ACTIVE_REQUESTS.get(request_id)
        if not entries:
            return
        # List comprehension giữ lại các request khác đang dùng chung request_id
        remaining = [item for item in entries if item[0] is not event]
        if remaining:
            _ACTIVE_REQUESTS[request_id] = remaining
        else:
            _ACTIVE_REQUESTS.pop(request_id, None)


def _chay_co_the_huy(fn, cancel_event: threading.Event):
    hop: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            hop.put((True, fn()))
        except BaseException as err:
            hop.put((False, err))

    threading.Thread(target=_worker, daemon=True).start()
    while True:
        if cancel_event.is_set():
            return (True, None)
        try:
            thanh_cong, du_lieu = hop.get(timeout=0.05)
            if thanh_cong:
                return (False, du_lieu)
            raise du_lieu
        except queue.Empty:
            continue


class EduRagRequestHandler(BaseHTTPRequestHandler):
    """Bộ xử lý HTTP thống nhất cho Chat UI, Node 1 và Trang Admin Quản lý Chunking."""

    def log_message(self, format: str, *args: Any) -> None:
        # Ghi gọn log HTTP ra stdout để dễ theo dõi qua `docker logs`
        print(f"[HTTP] {self.address_string()} - {format % args}")

    def _la_duong_dan_nhay_cam(self) -> tuple[bool, bool]:
        """Xác định request hiện tại có thuộc nhóm /admin/* hoặc /auth/* hay không."""
        raw_path = unquote(urlparse(self.path).path)
        # Bóc tiền tố /api nếu client gọi qua proxy /api/...
        norm_path = raw_path[4:] if raw_path.startswith("/api/") else raw_path  # Cú pháp [4:] cắt bỏ "/api"
        is_admin = norm_path == "/admin" or norm_path.startswith("/admin/")
        is_auth = norm_path == "/auth" or norm_path.startswith("/auth/")
        return (is_admin, is_auth)

    def _lay_cors_origin(self, is_admin: bool) -> str | None:
        """Tính giá trị Access-Control-Allow-Origin theo CORS_ALLOWED_ORIGINS (không dùng '*' cho /admin/*)."""
        # Toán tử 'or ""' tránh None khi client không gửi header Origin
        req_origin = str(self.headers.get("Origin") or "").strip()
        allowed_raw = (os.getenv("CORS_ALLOWED_ORIGINS") or "").strip()
        # Nếu đã cấu hình danh sách CORS_ALLOWED_ORIGINS thì chỉ cho phép đúng origin trong danh sách
        if allowed_raw:
            # Set comprehension tách danh sách origin hợp lệ phân tách bằng dấu phẩy
            allowed_set = {item.strip().rstrip("/") for item in allowed_raw.split(",") if item.strip()}
            if req_origin and req_origin.rstrip("/") in allowed_set:
                return req_origin
            return None

        # Với nhóm /admin/* khi chưa set CORS_ALLOWED_ORIGINS: tuyệt đối không trả '*' (chỉ phản hồi localhost/127.0.0.1 hợp lệ)
        if is_admin:
            if req_origin:
                try:
                    safe_origin = validate_safe_url(req_origin, field_name="Origin").rstrip("/")
                    parsed_o = urlparse(safe_origin)
                    if (parsed_o.hostname or "").lower() in ("localhost", "127.0.0.1"):
                        return req_origin
                except ValueError:
                    return None
            return None

        # Giữ '*' mặc định cho các API hỏi đáp công khai khi chưa cấu hình CORS_ALLOWED_ORIGINS
        return "*"

    def _gui_header_bao_mat(self, *, is_json: bool = False, is_pdf: bool = False) -> None:
        """Gắn đầy đủ header bảo mật (nosniff, X-Frame-Options, Cache-Control) và CORS nhất quán."""
        is_admin, is_auth = self._la_duong_dan_nhay_cam()
        self.send_header("X-Content-Type-Options", "nosniff")
        # Cho phép iframe cùng nguồn đối với file PDF văn bản gốc; các nội dung khác đặt DENY chống clickjacking
        frame_policy = "SAMEORIGIN" if is_pdf else "DENY"  # Toán tử if/else phân biệt PDF xem nhúng vs API/HTML
        self.send_header("X-Frame-Options", frame_policy)
        # Chống cache trình duyệt/proxy với dữ liệu JSON nhạy cảm và toàn bộ route /auth/*, /admin/*
        if is_json or is_admin or is_auth:
            self.send_header("Cache-Control", "no-store")

        cors_origin = self._lay_cors_origin(is_admin=is_admin)
        # Chỉ gửi Access-Control-Allow-Origin khi origin được phép
        if cors_origin:
            self.send_header("Access-Control-Allow-Origin", cors_origin)
            if cors_origin != "*":
                self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, PUT, DELETE, OPTIONS")

    def _send_json(self, code: int, data: dict[str, Any]) -> None:
        """Gửi phản hồi JSON UTF-8 kèm header bảo mật và CORS."""
        try:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self._gui_header_bao_mat(is_json=True)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _send_file(self, file_path: Path) -> None:
        """Phục vụ tệp tĩnh (PDF/HTML/JS/CSS) kèm header bảo mật chuẩn."""
        mime, _ = mimetypes.guess_type(str(file_path))
        content_type = mime or "application/octet-stream"
        if content_type.startswith("text/") or content_type == "application/javascript":
            content_type = f"{content_type}; charset=utf-8"
        raw = file_path.read_bytes()
        is_pdf = file_path.suffix.lower() == ".pdf" or content_type == "application/pdf"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self._gui_header_bao_mat(is_json=False, is_pdf=is_pdf)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        """Phản hồi preflight CORS (204) theo chính sách bảo mật thống nhất."""
        self.send_response(204)
        self._gui_header_bao_mat(is_json=False)
        self.end_headers()

    def _doc_json_body(self, max_bytes: int = 25 * 1024 * 1024) -> dict[str, Any] | None:
        """Đọc và giải mã JSON body an toàn; tự trả HTTP 400 nếu sai định dạng hoặc vượt max_bytes."""
        # Bắt lỗi Content-Length, UTF-8 hoặc JSON hỏng để không làm đứt socket TCP
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > max_bytes:
                self._send_json(400, {"status": "FAIL", "error": "Kích thước dữ liệu gửi lên vượt giới hạn cho phép."})
                return None
            # Toán tử if/else chỉ đọc luồng socket khi Content-Length > 0
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            # Toán tử 'or "{}"' coi body rỗng là JSON object rỗng
            data = json.loads(raw or "{}")
            if not isinstance(data, dict):
                self._send_json(400, {"status": "FAIL", "error": "Dữ liệu JSON phải là đối tượng (object)."})
                return None
            return data
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"status": "FAIL", "error": "Nội dung JSON không hợp lệ."})
            return None

    def do_PUT(self) -> None:
        """Cập nhật toàn bộ nội dung phiên chat (dùng khóa u_<user_id>_<session_id> thống nhất)."""
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path.startswith("/api/"):
            path = path[4:]  # Cắt bỏ tiền tố "/api"
        body = self._doc_json_body()
        if body is None:
            return
        try:
            if path.startswith("/sessions/"):
                # Áp giới hạn tần suất theo IP cho thao tác ghi phiên
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                user = _xac_dinh_nguoi_dung(self.headers)
                if not user:
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập để lưu phiên lên Supabase PostgreSQL."})
                    return
                raw_sid = path[len("/sessions/") :].strip()  # Lấy mã phiên sau tiền tố
                if not raw_sid:
                    raise ValueError("Thiếu session_id.")
                uid = str(user["id"])
                thread_id = make_user_thread_id(uid, raw_sid)
                saved = _SESSION_STORE.upsert_session(session_id=thread_id, user_id=uid, payload=body)
                self._send_json(
                    200,
                    {
                        "status": "OK",
                        "session": {
                            "session_id": raw_sid,
                            "thread_id": thread_id,
                            "title": saved["title"],
                            "retention_days": saved["retention_days"],
                        },
                    },
                )
                return
            self._send_json(404, {"error": "Không tìm thấy endpoint"})
        except PermissionError as perm_err:
            self._send_json(403, {"status": "FAIL", "error": str(perm_err)})
        except Exception as err:
            self._send_json(400, {"status": "FAIL", "error": str(err)})

    def do_DELETE(self) -> None:
        """Xóa phiên chat và toàn bộ checkpoint LangGraph theo đúng khóa u_<user_id>_<session_id>."""
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path.startswith("/api/"):
            path = path[4:]  # Cắt bỏ tiền tố "/api"
        try:
            if path.startswith("/sessions/"):
                # Áp giới hạn tần suất theo IP cho thao tác xóa phiên
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                user = _xac_dinh_nguoi_dung(self.headers)
                if not user:
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập để xóa phiên trên Supabase PostgreSQL."})
                    return
                raw_sid = path[len("/sessions/") :].strip()  # Lấy mã phiên sau tiền tố
                # Chặn session_id rỗng (DELETE /sessions/) thống nhất với do_PUT
                if not raw_sid:
                    raise ValueError("Thiếu session_id.")
                uid = str(user["id"])
                thread_id = make_user_thread_id(uid, raw_sid)
                deleted = _SESSION_STORE.delete_session(session_id=thread_id, user_id=uid)
                self._send_json(200, {"status": "OK", "deleted": deleted, "session_id": raw_sid, "thread_id": thread_id})
                return
            if path.startswith("/admin/feedback/"):
                if not _xac_dinh_admin(self.headers):
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập tài khoản Admin để xóa góp ý."})
                    return
                fb_id = path[len("/admin/feedback/") :].strip()
                deleted = _FEEDBACK_SERVICE.delete_feedback(fb_id)
                self._send_json(200, {"status": "OK", "deleted": deleted, "feedback_id": fb_id})
                return
            self._send_json(404, {"error": "Không tìm thấy endpoint"})
        except PermissionError as perm_err:
            self._send_json(403, {"status": "FAIL", "error": str(perm_err)})
        except Exception as err:
            self._send_json(400, {"status": "FAIL", "error": str(err)})

    def do_GET(self) -> None:
        """Xử lý toàn bộ route GET (API công khai, Sessions, Admin, tài liệu PDF và SPA tĩnh)."""
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        # Lưu cờ is_api TRƯỚC khi cắt '/api' để mọi GET /api/* không khớp trả 401/404 JSON thay vì rơi xuống index.html
        is_api = path.startswith("/api/")
        # Hỗ trợ đồng thời đường dẫn trực tiếp và tiền tố /api (dùng chung cho Vite dev và frontend/dist)
        if is_api:
            # Cắt bỏ đúng 4 ký tự "/api" ở đầu đường dẫn
            path = path[4:]
        query = parse_qs(parsed.query)

        try:
            if path == "/health":
                self._send_json(200, {"status": "ok"})
                return

            if path == "/chat/storage-status":
                info = _SESSION_STORE.status_info()
                # Ẩn chi tiết chuỗi lỗi DB nội bộ (host/user/cổng Postgres) trên endpoint công khai
                raw_init_err = str(info.get("init_error") or "").strip()
                info["has_init_error"] = bool(raw_init_err)
                # Toán tử if/else thay thông báo kỹ thuật nhạy cảm bằng thông báo rút gọn an toàn
                info["init_error"] = "Không thể kết nối cơ sở dữ liệu đám mây, đang dùng bộ nhớ cục bộ." if raw_init_err else ""
                info["auth_backend"] = _AUTH_SERVICE.backend_name
                info["smtp_configured"] = _AUTH_SERVICE.smtp_configured
                info["supabase_auth_configured"] = _SESSION_STORE.backend_name == "supabase_postgres"
                info["web_search_configured"] = bool((os.getenv("PERPLEXITY_API_KEY") or "").strip())
                self._send_json(200, info)
                return

            if path == "/auth/me":
                user = _xac_dinh_nguoi_dung(self.headers)
                if not user:
                    self._send_json(401, {"status": "FAIL", "error": "Chưa đăng nhập hoặc phiên đã hết hạn."})
                    return
                self._send_json(200, {"status": "OK", "user": user})
                return

            if path == "/sessions":
                # Áp giới hạn tần suất theo IP cho thao tác liệt kê phiên
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                user = _xac_dinh_nguoi_dung(self.headers)
                if not user:
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập để đọc danh sách phiên trên Supabase."})
                    return
                uid = str(user["id"])
                raw_items = _SESSION_STORE.list_sessions(user_id=uid)
                items: list[dict[str, Any]] = []
                # Tách tiền tố u_<user_id>_ để trả về mã phiên gọn thống nhất cho giao diện
                for muc in raw_items:
                    ban_sao = dict(muc)
                    ban_sao["thread_id"] = ban_sao["id"]
                    ban_sao["id"] = strip_user_thread_prefix(uid, str(ban_sao["id"]))
                    items.append(ban_sao)
                self._send_json(
                    200,
                    {
                        "status": "OK",
                        "items": items,
                        "retention_days": _SESSION_STORE.ttl_days,
                        "storage_backend": _SESSION_STORE.backend_name,
                    },
                )
                return

            # --- Nhóm endpoint Admin GET (BẮT BUỘC có phiên Admin hợp lệ trong bảng admin_sessions) ---
            if path == "/admin/auth/me":
                admin = _xac_dinh_admin(self.headers)
                if not admin:
                    self._send_json(401, {"status": "FAIL", "error": "Chưa đăng nhập Admin hoặc phiên đã hết hạn."})
                    return
                self._send_json(200, {"status": "OK", "admin": admin, "configured": _ADMIN_AUTH.configured})
                return

            if (
                path in ("/admin/overview", "/admin/chunks", "/admin/pending-reviews", "/admin/logs", "/admin/scheduled-expiries", "/admin/feedback", "/admin/ocr/status")
                or path.startswith("/admin/pending-reviews/")
            ):
                if not _xac_dinh_admin(self.headers):
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập tài khoản Admin để truy cập."})
                    return

            if path == "/admin/overview":
                self._handle_admin_overview()
                return

            if path == "/admin/chunks":
                self._handle_admin_chunks(query)
                return

            if path == "/admin/pending-reviews":
                self._send_json(200, {"items": liet_ke_phien_cho_duyet(PENDING_REVIEWS_DIR)})
                return

            if path.startswith("/admin/pending-reviews/"):
                # Cắt lấy phần session_id phía sau tiền tố "/admin/pending-reviews/"
                session_id = path[len("/admin/pending-reviews/") :].strip()
                du_lieu = doc_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id)
                if du_lieu is None:
                    self._send_json(404, {"error": f"Không tìm thấy lô chờ duyệt: {session_id}"})
                    return
                # Gắn full_text thật cho từng mục OCR / UPDATE_REPLACE / auto_pass để Admin sửa đúng toàn văn
                tra_ve = self._dong_goi_chi_tiet_pending_review(du_lieu)
                self._send_json(200, tra_ve)
                return

            if path == "/admin/ocr/status":
                self._send_json(200, check_ocr_health())
                return

            if path == "/admin/logs":
                # Parse tham số limit an toàn trong try/except để trả 400 JSON thay vì crash 500
                try:
                    raw_limit = int((query.get("limit") or ["100"])[0])
                except ValueError:
                    self._send_json(400, {"status": "FAIL", "error": "Tham số limit phải là số nguyên hợp lệ."})
                    return
                # Kẹp limit trong khoảng [1, 500] chống slice âm hoặc truy vấn quá lớn
                limit = max(1, min(500, raw_limit))
                self._send_json(200, lay_danh_sach_log_co_rollback(ADMIN_EVENTS_PATH, AUDIT_LOG_PATH, limit=limit))
                return

            if path == "/admin/scheduled-expiries":
                self._send_json(200, {"items": _doc_pending_effective()})
                return

            if path == "/admin/feedback":
                try:
                    raw_limit = int((query.get("limit") or ["40"])[0])
                    raw_offset = int((query.get("offset") or ["0"])[0])
                except ValueError:
                    self._send_json(400, {"status": "FAIL", "error": "Tham số limit/offset phải là số nguyên hợp lệ."})
                    return
                kq = _FEEDBACK_SERVICE.list_feedback(
                    feedback_type=(query.get("type") or [""])[0],
                    source_mode=(query.get("source_mode") or [""])[0],
                    review_status=(query.get("review_status") or [""])[0],
                    q=(query.get("q") or [""])[0],
                    limit=raw_limit,
                    offset=raw_offset,
                )
                self._send_json(200, kq)
                return

            # Phục vụ trực tiếp file PDF/tài liệu luật gốc trong public/laws/ (chặn path traversal & null byte)
            if path.startswith("/public/laws/") or path.startswith("/laws/"):
                # Cắt bỏ tiền tố "/public/laws/" hoặc "/laws/" để lấy đường dẫn tương đối an toàn
                rel_str = path[len("/public/laws/") :] if path.startswith("/public/laws/") else path[len("/laws/") :]
                # Chặn null byte ngay từ đầu để trả 400 thay vì crash 500 ở Path.is_file()
                if "\x00" in rel_str:
                    self._send_json(400, {"status": "FAIL", "error": "Đường dẫn tài liệu không hợp lệ."})
                    return
                base_dir = PUBLIC_LAWS_DIR.resolve()
                # Bọc resolve() trong try/except để chặn lỗi hệ điều hành với ký tự đường dẫn bất thường
                try:
                    target = (base_dir / rel_str).resolve()
                except (OSError, ValueError):
                    self._send_json(400, {"status": "FAIL", "error": "Đường dẫn tài liệu không hợp lệ."})
                    return
                # Dùng is_relative_to bảo đảm tệp đích nằm tuyệt đối bên trong PUBLIC_LAWS_DIR
                if not target.is_relative_to(base_dir):
                    self._send_json(403, {"error": "Đường dẫn tài liệu không hợp lệ."})
                    return
                if not target.is_file():
                    self._send_json(404, {"error": "Không tìm thấy tệp văn bản gốc."})
                    return
                self._send_file(target)
                return

            # Mọi yêu cầu GET mang tiền tố /api/ không khớp endpoint nào đều trả 401/404 JSON (không rơi xuống index.html)
            if is_api:
                # Chặn 401 trước nếu là đường dẫn /api/admin* chưa có token Admin hợp lệ
                if (path == "/admin" or path.startswith("/admin/")) and not _xac_dinh_admin(self.headers):
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập tài khoản Admin để truy cập."})
                    return
                self._send_json(404, {"status": "FAIL", "error": "Không tìm thấy endpoint."})
                return

            # Giữ nguyên 2 form HTML kiểm thử cũ
            if path == "/1_testQueryRewrite.html" and (NODE1_TEST_DIR / "1_testQueryRewrite.html").exists():
                self._send_file(NODE1_TEST_DIR / "1_testQueryRewrite.html")
                return

            if path == "/agent_update_chunk" and (UPDATE_TEST_DIR / "test_agent_update_chunk.html").exists():
                self._send_file(UPDATE_TEST_DIR / "test_agent_update_chunk.html")
                return

            # Phục vụ frontend React build sẵn (frontend/dist/) cho cả / và /admin
            if FRONTEND_DIST_DIR.exists():
                if path != "/" and not path.startswith("/admin"):
                    # Chặn null byte trước khi gọi Path.resolve()/is_file()
                    if "\x00" in path:
                        self._send_json(400, {"status": "FAIL", "error": "Đường dẫn không hợp lệ."})
                        return
                    dist_root = FRONTEND_DIST_DIR.resolve()
                    # Bọc resolve() an toàn để chặn lỗi đường dẫn không hợp lệ
                    try:
                        # Cắt bỏ dấu "/" đầu đường dẫn để nối an toàn vào FRONTEND_DIST_DIR
                        candidate = (dist_root / path.lstrip("/")).resolve()
                    except (OSError, ValueError):
                        self._send_json(400, {"status": "FAIL", "error": "Đường dẫn không hợp lệ."})
                        return
                    # Dùng is_relative_to thay cho str.startswith để chặn partial path traversal (CWE-22, VD: dist_secret)
                    if candidate.is_relative_to(dist_root) and candidate.is_file():
                        self._send_file(candidate)
                        return
                index_file = FRONTEND_DIST_DIR / "index.html"
                if index_file.exists():
                    self._send_file(index_file)
                    return

            if path == "/" and (NODE1_TEST_DIR / "1_testQueryRewrite.html").exists():
                self._send_file(NODE1_TEST_DIR / "1_testQueryRewrite.html")
                return

            self._send_json(404, {"error": "Không tìm thấy đường dẫn"})
        except Exception as err:
            self._send_json(500, {"status": "FAIL", "error": str(err)})

    def _handle_admin_overview(self) -> None:
        """Trả thống kê trực tiếp từ Qdrant Docker và trạng thái hàng chờ duyệt."""
        store = _tao_qdrant_store_that()
        qdrant_ok = False
        total_points = 0
        parent_count = 0
        semantic_count = 0
        form_template_count = 0
        status_counts = {"active": 0, "amended": 0, "expired": 0}
        distinct_laws: set[str] = set()
        error_msg = ""

        try:
            if store.client.collection_exists(store.collection_name):
                qdrant_ok = True
                tat_ca = _lay_toan_bo_payload_qdrant(store)
                total_points = len(tat_ca)
                for p in tat_ca:
                    st = str(p.get("status") or "active")
                    if st in status_counts:
                        status_counts[st] += 1
                    # Semantic Chunk có trường parent_chunk_id; Parent Chunk thì KHÔNG
                    if p.get("parent_chunk_id"):
                        semantic_count += 1
                    else:
                        parent_count += 1
                        ten = str(p.get("original_law_name") or "").strip()
                        if ten:
                            distinct_laws.add(ten)
            else:
                error_msg = f"Chưa có collection '{store.collection_name}' trong Qdrant."
            if store.client.collection_exists(store.form_collection_name):
                form_col_info = store.client.get_collection(store.form_collection_name)
                form_template_count = int(form_col_info.points_count or 0)
        except Exception as err:
            error_msg = str(err)

        logs_data = lay_danh_sach_log_co_rollback(ADMIN_EVENTS_PATH, AUDIT_LOG_PATH, limit=5)
        pending_reviews = liet_ke_phien_cho_duyet(PENDING_REVIEWS_DIR)
        pending_exp = [m for m in _doc_pending_effective() if m.get("status") == "pending"]
        pending_fb_count = 0
        try:
            fb_stats = _FEEDBACK_SERVICE.list_feedback(limit=1, offset=0).get("stats") or {}
            pending_fb_count = int(fb_stats.get("pending_reports_count") or 0)
        except Exception:
            pending_fb_count = 0

        self._send_json(
            200,
            {
                "qdrant_ok": qdrant_ok,
                "qdrant_url": store.qdrant_url,
                "collection_name": store.collection_name,
                "form_collection_name": store.form_collection_name,
                "error": error_msg,
                "total_points": total_points,
                "parent_count": parent_count,
                "semantic_count": semantic_count,
                "form_template_count": form_template_count,
                "distinct_laws_count": len(distinct_laws),
                "status_counts": status_counts,
                "pending_review_count": len(pending_reviews),
                "pending_expiry_count": len(pending_exp),
                "pending_feedback_count": pending_fb_count,
                "recent_events": logs_data["events"],
            },
        )

    def _handle_admin_chunks(self, query: dict[str, list[str]]) -> None:
        """Lọc, tìm kiếm và phân trang chunk thật trong Qdrant cho giao diện Admin."""
        store = _tao_qdrant_store_that()
        if not store.client.collection_exists(store.collection_name):
            self._send_json(200, {"items": [], "total": 0, "law_names": []})
            return

        law_filter = (query.get("law_name") or [""])[0].strip()
        status_filter = (query.get("status") or [""])[0].strip()
        type_filter = (query.get("type") or ["parent"])[0].strip()
        q_filter = (query.get("q") or [""])[0].strip().lower()
        # Parse limit/offset trong try/except để trả 400 JSON khi sai kiểu số nguyên
        try:
            raw_limit = int((query.get("limit") or ["30"])[0])
            raw_offset = int((query.get("offset") or ["0"])[0])
        except ValueError:
            self._send_json(400, {"status": "FAIL", "error": "Tham số limit/offset phải là số nguyên hợp lệ."})
            return
        limit = max(1, min(500, raw_limit))
        offset = max(0, raw_offset)
        refresh = (query.get("refresh") or ["0"])[0] == "1"

        tat_ca = _lay_toan_bo_payload_qdrant(store, force_refresh=refresh)

        # Tạo bản đồ Parent để gán tên luật tham khảo khi hiển thị Semantic Chunk (KHÔNG sửa payload trong Qdrant)
        parent_name_map: dict[str, str] = {}
        distinct_laws: set[str] = set()
        for p in tat_ca:
            if not p.get("parent_chunk_id"):
                parent_name_map[str(p.get("chunk_id") or "")] = str(p.get("original_law_name") or "")
                if p.get("original_law_name"):
                    distinct_laws.add(str(p["original_law_name"]))

        ket_qua_loc: list[dict[str, Any]] = []
        for p in tat_ca:
            la_semantic = bool(p.get("parent_chunk_id"))
            if type_filter == "parent" and la_semantic:
                continue
            if type_filter == "semantic" and not la_semantic:
                continue
            if status_filter and str(p.get("status") or "") != status_filter:
                continue

            ten_luat = str(
                p.get("original_law_name") or parent_name_map.get(str(p.get("parent_chunk_id") or ""), "")
            )
            if law_filter and ten_luat != law_filter:
                continue

            if q_filter:
                chuoi_tim = f"{p.get('chunk_id', '')} {p.get('law_clause_title', '')} {ten_luat} {p.get('text', '')}".lower()
                if q_filter not in chuoi_tim:
                    continue

            muc_xuat = dict(p)
            muc_xuat["_chunk_type"] = "semantic" if la_semantic else "parent"
            if la_semantic:
                muc_xuat["_parent_law_name"] = ten_luat
            ket_qua_loc.append(muc_xuat)

        # Sắp xếp ổn định theo chunk_id (lambda lấy khóa chunk_id)
        ket_qua_loc.sort(key=lambda item: str(item.get("chunk_id") or ""))
        tong_so = len(ket_qua_loc)
        # Cú pháp [offset : offset + limit] lấy đúng trang hiện tại
        trang_hien_tai = ket_qua_loc[offset : offset + limit]

        self._send_json(
            200,
            {
                "items": trang_hien_tai,
                "total": tong_so,
                "offset": offset,
                "limit": limit,
                "law_names": sorted(distinct_laws),
            },
        )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        # Hỗ trợ đồng thời đường dẫn trực tiếp và tiền tố /api
        if path.startswith("/api/"):
            path = path[4:]
        # Riêng endpoint tải file PDF gốc OCR cho phép body JSON tối đa 60 MB (chứa base64 PDF <= ~42 MB)
        max_body = 60 * 1024 * 1024 if path == "/admin/ingest/ocr-pdf" else 25 * 1024 * 1024
        body = self._doc_json_body(max_bytes=max_body)
        if body is None:
            return

        try:
            # --- 1. Nhóm endpoint Admin POST (tách biệt hoàn toàn với tài khoản user thường) ---
            if path == "/admin/auth/login":
                client_ip = self.client_address[0]
                # Toán tử if/else chọn ngưỡng chặt hơn giữa ADMIN_LOGIN_RATE_LIMIT_PER_MIN và CHAT_RATE_LIMIT_PER_MIN
                admin_limit = (
                    min(ADMIN_LOGIN_RATE_LIMIT_PER_MIN, CHAT_RATE_LIMIT_PER_MIN)
                    if CHAT_RATE_LIMIT_PER_MIN > 0
                    else ADMIN_LOGIN_RATE_LIMIT_PER_MIN
                )
                # Kiểm tra đồng thời giới hạn chung theo IP và giới hạn chặt riêng cho cổng đăng nhập Admin
                if not _kiem_tra_rate_limit(client_ip) or not _kiem_tra_rate_limit(
                    f"admin_login:{client_ip}", max_per_min=admin_limit
                ):
                    self._send_json(
                        429,
                        {"status": "FAIL", "error": "Quá nhiều yêu cầu đăng nhập Admin trong 1 phút, vui lòng thử lại sau."},
                    )
                    return
                try:
                    kq = _ADMIN_AUTH.login(
                        username=str(body.get("username") or ""),
                        password=str(body.get("password") or ""),
                        secret_key=str(body.get("secret_key") or ""),
                        client_ip=client_ip,
                    )
                    self._send_json(200, kq)
                except RuntimeError as rt_err:
                    self._send_json(503, {"status": "FAIL", "error": str(rt_err)})
                except PermissionError as lock_err:
                    self._send_json(429, {"status": "FAIL", "error": str(lock_err)})
                except ValueError as val_err:
                    self._send_json(401, {"status": "FAIL", "error": str(val_err)})
                return

            if path == "/admin/auth/logout":
                _ADMIN_AUTH.logout(_trich_bearer_token(self.headers))
                self._send_json(200, {"status": "OK"})
                return

            if path.startswith("/admin/"):
                if not _xac_dinh_admin(self.headers):
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập tài khoản Admin để thực hiện thao tác nạp/duyệt."})
                    return

            if path == "/admin/ingest/analyze":
                self._handle_admin_analyze(body)
                return

            if path == "/admin/ingest/ocr-pdf":
                self._handle_admin_ocr_pdf(body)
                return

            if path == "/admin/pending-reviews/chunk/update":
                self._handle_pending_chunk_update(body)
                return

            if path == "/admin/pending-reviews/chunk/add":
                self._handle_pending_chunk_add(body)
                return

            if path == "/admin/pending-reviews/chunk/delete":
                self._handle_pending_chunk_delete(body)
                return

            if path == "/admin/chunks/update":
                self._handle_qdrant_chunk_update(body)
                return

            if path == "/admin/chunks/add":
                self._handle_qdrant_chunk_add(body)
                return

            if path == "/admin/chunks/delete":
                self._handle_qdrant_chunk_delete(body)
                return

            if path == "/admin/ingest/decision":
                self._handle_admin_decision(body)
                return

            if path == "/admin/rollback":
                self._handle_admin_rollback(body)
                return

            if path == "/admin/feedback/review":
                admin_info = _xac_dinh_admin(self.headers) or {}
                try:
                    updated = _FEEDBACK_SERVICE.update_review(
                        feedback_id=str(body.get("feedback_id") or ""),
                        review_status=str(body.get("review_status") or "reviewed"),
                        admin_note=str(body.get("admin_note") or ""),
                        reviewed_by=str(admin_info.get("username") or "admin"),
                    )
                    self._send_json(200, {"status": "OK", "item": updated})
                except KeyError as nf_err:
                    self._send_json(404, {"status": "FAIL", "error": str(nf_err)})
                return

            if path == "/admin/scheduled-expiries/run":
                today_iso = str(body.get("today_iso") or datetime.now(_VN_TZ).strftime("%Y-%m-%d")).strip()
                store = _tao_qdrant_store_that()
                kq = chay_kich_hoat_het_hieu_luc_hen_ngay(
                    today_iso=today_iso,
                    store=store,
                    pending_file=PENDING_EFFECTIVE_PATH,
                )
                _xoa_cache_chunks()
                ghi_su_kien_admin(
                    admin_events_path=ADMIN_EVENTS_PATH,
                    event_type="SCHEDULED_EXPIRY_RUN",
                    title="Kích hoạt luật hết hiệu lực hẹn ngày",
                    summary=f"Ngày {today_iso}: kích hoạt {kq['activated_items']} mục ({kq['expired_parents']} Parent, {kq['expired_semantics']} Semantic).",
                    details=kq,
                )
                self._send_json(200, {"status": "OK", "result": kq})
                return

            # --- 1b. Auth API (Họ tên, username, email, scrypt + OTP 6 số SMTP, 100% Python) ---
            if path in ("/auth/register", "/auth/verify-otp", "/auth/resend-otp", "/auth/login"):
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu xác thực trong 1 phút, vui lòng thử lại sau."})
                    return
                try:
                    if path == "/auth/register":
                        kq = _AUTH_SERVICE.register(
                            full_name=str(body.get("full_name") or ""),
                            username=str(body.get("username") or ""),
                            email=str(body.get("email") or ""),
                            password=str(body.get("password") or ""),
                        )
                        self._send_json(200, kq)
                        return

                    if path == "/auth/verify-otp":
                        kq = _AUTH_SERVICE.verify_otp(
                            email=str(body.get("email") or ""),
                            otp_code=str(body.get("otp_code") or ""),
                        )
                        self._send_json(200, kq)
                        return

                    if path == "/auth/resend-otp":
                        kq = _AUTH_SERVICE.resend_otp(email=str(body.get("email") or ""))
                        self._send_json(200, kq)
                        return

                    # Hỗ trợ đăng nhập bằng identifier, username hoặc email
                    dinh_danh = str(body.get("identifier") or body.get("username") or body.get("email") or "").strip()
                    mat_khau = str(body.get("password") or "")
                    # Thiếu trường bắt buộc trả HTTP 400; sai thông tin đăng nhập trả HTTP 401
                    if not dinh_danh or not mat_khau:
                        self._send_json(400, {"status": "FAIL", "error": "Vui lòng nhập tên đăng nhập/email và mật khẩu."})
                        return
                    try:
                        kq = _AUTH_SERVICE.login(identifier=dinh_danh, password=mat_khau)
                    except ValueError as auth_err:
                        self._send_json(401, {"status": "FAIL", "error": str(auth_err)})
                        return
                    if kq.get("status") == "NEEDS_OTP":
                        self._send_json(
                            403,
                            {"status": "NEEDS_OTP", "email": kq.get("email"), "error": kq.get("message")},
                        )
                        return
                    self._send_json(200, kq)
                    return
                except RuntimeError as rt_err:
                    self._send_json(503, {"status": "FAIL", "error": str(rt_err)})
                    return

            if path == "/auth/logout":
                _AUTH_SERVICE.logout(_trich_bearer_token(self.headers))
                self._send_json(200, {"status": "OK"})
                return

            if path == "/sessions":
                # Áp giới hạn tần suất theo IP cho thao tác tạo/cập nhật phiên
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                user = _xac_dinh_nguoi_dung(self.headers)
                if not user:
                    self._send_json(401, {"status": "FAIL", "error": "Cần đăng nhập để tạo/lưu phiên trên Supabase."})
                    return
                raw_sid = str(body.get("id") or body.get("session_id") or "").strip()
                if not raw_sid:
                    raise ValueError("Thiếu session_id.")
                uid = str(user["id"])
                thread_id = make_user_thread_id(uid, raw_sid)
                saved = _SESSION_STORE.upsert_session(session_id=thread_id, user_id=uid, payload=body)
                self._send_json(
                    200,
                    {
                        "status": "OK",
                        "session": {
                            "session_id": raw_sid,
                            "thread_id": thread_id,
                            "title": saved["title"],
                            "retention_days": saved["retention_days"],
                        },
                    },
                )
                return

            # --- 2. Chat Pipeline API (nối toàn luồng 1 -> 2 -> 3 -> 6 -> 10c -> 10a) ---
            if path == "/chat/cancel" or path == "/test/1_nodeQueryRewrite/cancel":
                request_id = str(body.get("request_id") or "").strip()
                caller_user = _xac_dinh_nguoi_dung(self.headers)
                # Toán tử if/else trích user_id khi client gửi Bearer token hợp lệ
                caller_uid = str(caller_user["id"]) if caller_user else ""
                cancelled = _huy_request(request_id, caller_user_id=caller_uid, caller_ip=self.client_address[0])
                # Toán tử if/else rút gọn: báo đúng trạng thái hủy cho client
                self._send_json(200, {"status": "cancelled" if cancelled else "not_found", "request_id": request_id})
                return

            if path == "/chat/rewrite":
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                self._handle_chat_rewrite(body)
                return

            if path == "/chat/execute":
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                self._handle_chat_execute(body)
                return

            if path == "/chat/web-search":
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu tìm kiếm web trong 1 phút, vui lòng thử lại sau."})
                    return
                self._handle_chat_web_search(body)
                return

            if path == "/chat/feedback":
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu gửi đánh giá trong 1 phút, vui lòng thử lại sau."})
                    return
                caller_user = _xac_dinh_nguoi_dung(self.headers)
                if caller_user:
                    uid = str(caller_user.get("id") or "")
                    user_label = str(
                        caller_user.get("username")
                        or caller_user.get("full_name")
                        or caller_user.get("email")
                        or "Người dùng"
                    )
                else:
                    uid = None
                    user_label = "Khách"
                saved = _FEEDBACK_SERVICE.create_feedback(
                    feedback_type=str(body.get("feedback_type") or ""),
                    source_mode=str(body.get("source_mode") or "local"),
                    question=str(body.get("question") or ""),
                    answer_text=str(body.get("answer_text") or ""),
                    extracted_chunks=body.get("extracted_chunks") or [],
                    session_id=str(body.get("session_id") or ""),
                    turn_id=str(body.get("turn_id") or ""),
                    task_id=str(body.get("task_id") or ""),
                    user_id=uid,
                    user_label=user_label,
                    user_comment=str(body.get("user_comment") or ""),
                )
                self._send_json(200, {"status": "OK", "feedback": saved})
                return

            # --- 3. Giữ nguyên các endpoint Node 1 tương thích ngược ---
            if path == "/test/1_nodeQueryRewrite":
                # Áp giới hạn tần suất theo IP cho endpoint thử nghiệm Node 1 chống đốt token LLM
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                tester = _load_node1_tester()
                use_mock = bool(body.pop("_use_mock", True))
                request_id = str(body.pop("request_id", "") or "").strip()
                runner = _demo_mock_llm_runner if use_mock else None
                caller_user = _xac_dinh_nguoi_dung(self.headers)
                # Toán tử if/else gắn chủ sở hữu cho request_id để chống hủy trộm
                owner_uid = str(caller_user["id"]) if caller_user else ""
                cancel_event = _dang_ky_request(request_id, owner_user_id=owner_uid, owner_ip=self.client_address[0])
                try:
                    da_huy, result = _chay_co_the_huy(
                        lambda: tester.run_test(custom_input=body, llm_runner=runner),
                        cancel_event,
                    )
                finally:
                    _xoa_request(request_id, cancel_event)

                if da_huy:
                    self._send_json(200, {"status": "CANCELLED", "saved": False, "request_id": request_id})
                    return

                result["is_mock"] = use_mock
                self._send_json(200, result)
                return

            if path == "/test/1_nodeQueryRewrite/review":
                # Áp giới hạn tần suất theo IP cho endpoint review Node 1
                if not _kiem_tra_rate_limit(self.client_address[0]):
                    self._send_json(429, {"status": "FAIL", "error": "Quá nhiều yêu cầu trong 1 phút, vui lòng thử lại sau."})
                    return
                tester = _load_node1_tester()
                node_module = tester.load_target_node()
                ai_items = body.get("ai_items") or []
                result = node_module.ap_dung_chinh_sua_nguoi_dung(ai_items=ai_items, user_payload=body)
                self._send_json(200, {"status": "PASS", "review_result": result})
                return

            self._send_json(404, {"error": "Không tìm thấy endpoint"})
        except PermissionError as perm_err:
            self._send_json(403, {"status": "FAIL", "error": str(perm_err)})
        except Exception as err:
            self._send_json(400, {"status": "FAIL", "error": str(err)})

    def _handle_chat_rewrite(self, body: dict[str, Any]) -> None:
        """Gọi Node 1 kèm conversation_summary của đúng phiên (Khách ép stateless, User đọc DB)."""
        session_id = str(body.get("session_id") or "").strip()
        request_id = str(body.get("request_id") or "").strip()
        user_query = str(body.get("user_query") or "")
        use_mock = bool(body.get("_use_mock", False))
        auth_user = _xac_dinh_nguoi_dung(self.headers)
        # Bắt buộc ép chế độ Khách (không đọc/ghi DB) khi chưa đăng nhập, bất kể client gửi is_guest=false
        is_guest = auth_user is None
        if auth_user is not None:
            uid = str(auth_user["id"])
            ctx = _SESSION_STORE.get_context(make_user_thread_id(uid, session_id), user_id=uid)
        else:
            uid = ""
            raw_guest_hist = body.get("guest_conversation_history")
            # Toán tử if/else chỉ chấp nhận list hợp lệ cho lịch sử Khách
            guest_hist = list(raw_guest_hist) if isinstance(raw_guest_hist, list) else []
            ctx = {
                "conversation_summary": str(body.get("guest_conversation_summary") or ""),
                "conversation_history": guest_hist,
            }

        mod1 = rag_pipeline.load_pipeline_modules()["node1"]
        # Toán tử if/else rút gọn: chỉ dùng mock khi client chủ động bật _use_mock=true
        runner = _demo_mock_llm_runner if use_mock else None
        state_in = {
            "user_query": user_query,
            "conversation_summary": ctx["conversation_summary"],
        }

        cancel_event = _dang_ky_request(request_id, owner_user_id=uid, owner_ip=self.client_address[0])
        try:
            t0 = time.perf_counter()
            # Chạy Node 1 trong worker có thể hủy tức thì bằng cancel_event
            da_huy, output = _chay_co_the_huy(
                lambda: mod1.run_node(state_in, llm_runner=runner),  # lambda bọc lời gọi Node 1 không tham số
                cancel_event,
            )
            # Cú pháp :.1f làm tròn mili-giây còn đúng 1 chữ số thập phân
            elapsed_ms = float(f"{(time.perf_counter() - t0) * 1000:.1f}")
        finally:
            _xoa_request(request_id, cancel_event)

        if da_huy:
            self._send_json(200, {"status": "CANCELLED", "saved": False, "request_id": request_id})
            return

        meta = output.get("node1_meta") or {}
        # Toán tử if/else rút gọn: gắn nhãn PASS khi Node 1 tách được danh sách hợp lệ
        status = "PASS" if meta.get("status") == "ok" else "FAIL"
        self._send_json(
            200,
            {
                "status": status,
                "is_mock": use_mock,
                "is_guest": is_guest,
                "elapsed_ms": elapsed_ms,
                "session_id": session_id,
                "output": output,
            },
        )

    def _handle_chat_execute(self, body: dict[str, Any]) -> None:
        """Chạy 2 -> 3 -> 6 -> 10c -> 10a trên shared_graph (chỉ khác thread_id/context từng phiên)."""
        session_id = str(body.get("session_id") or "").strip()
        turn_id = str(body.get("turn_id") or f"turn-{int(time.time())}").strip()
        request_id = str(body.get("request_id") or "").strip()
        user_query = str(body.get("user_query") or "").strip()
        raw_ai_items = body.get("ai_items")
        # Toán tử if/else chỉ nhận kiểu list cho ai_items
        ai_items = list(raw_ai_items) if isinstance(raw_ai_items, list) else []
        use_mock = bool(body.get("_use_mock", False))
        auth_user = _xac_dinh_nguoi_dung(self.headers)
        # Bắt buộc ép chế độ Khách (không ghi DB/checkpoint) khi chưa đăng nhập, chặn bypass is_guest=false
        is_guest = auth_user is None

        # Bước 1: Kiểm tra lại danh sách người dùng xác nhận theo limits của Node 1 (chống prompt dài > 150 ký tự)
        mod1 = rag_pipeline.load_pipeline_modules()["node1"]
        # Toán tử if/else giữ nguyên items=[] nếu người dùng xóa hết mục thay vì hồi sinh ai_items
        reviewed_items = ai_items if body.get("items") is None else body.get("items")
        review_result = mod1.ap_dung_chinh_sua_nguoi_dung(
            ai_items=ai_items,
            user_payload={
                "action": str(body.get("action") or "confirm"),
                "items": reviewed_items,
                "user_note": body.get("user_note") or "",
            },
        )
        if review_result.get("review_action") == "cancel":
            self._send_json(200, {"status": "CANCELLED", "saved": False, "request_id": request_id})
            return

        # Bước 2: Cô lập context & thread_id theo người dùng đã xác thực (Khách bắt buộc stateless, 0 ghi DB)
        if auth_user is not None:
            owner_id = str(auth_user["id"])
            thread_id = make_user_thread_id(owner_id, session_id)
            ctx = _SESSION_STORE.get_context(thread_id, user_id=owner_id)
            persist_server = True
            graph_to_use = None if use_mock else _SHARED_DOWNSTREAM_GRAPH  # Tái dùng graph chung + PostgresSaver
        else:
            owner_id = ""
            thread_id = ""
            raw_guest_hist = body.get("guest_conversation_history")
            # Toán tử if/else chỉ chấp nhận list hợp lệ cho lịch sử Khách
            guest_hist = list(raw_guest_hist) if isinstance(raw_guest_hist, list) else []
            ctx = {
                "conversation_summary": str(body.get("guest_conversation_summary") or ""),
                "conversation_history": guest_hist,
            }
            persist_server = False
            graph_to_use = None if use_mock else _GUEST_STATELESS_GRAPH  # Không ghi checkpoint của Khách lên DB

        # Toán tử if/else rút gọn: dùng mock runner nếu _use_mock=true, ngược lại chạy Qdrant & OpenRouter thật
        runners = _demo_mock_pipeline_runners() if use_mock else {}

        cancel_event = _dang_ky_request(request_id, owner_user_id=owner_id, owner_ip=self.client_address[0])
        try:
            t0 = time.perf_counter()
            da_huy, out = _chay_co_the_huy(
                # lambda bọc lời gọi pipeline cho worker có thể hủy
                lambda: rag_pipeline.chay_sau_duyet_list(
                    user_query=user_query,
                    review_result=review_result,
                    session_id=session_id,
                    turn_id=turn_id,
                    conversation_summary=ctx["conversation_summary"],
                    conversation_history=ctx["conversation_history"],
                    shared_graph=graph_to_use,
                    thread_id=thread_id if not use_mock else "",  # Chỉ gắn thread_id khi dùng shared_graph thật
                    **runners,  # Unpacking runners mock khi bật _use_mock=true
                ),
                cancel_event,
            )
            # Cú pháp :.1f làm tròn mili-giây còn đúng 1 chữ số thập phân
            elapsed_ms = float(f"{(time.perf_counter() - t0) * 1000:.1f}")
        finally:
            _xoa_request(request_id, cancel_event)

        if da_huy:
            # Tuyệt đối không ghi đè conversation_summary khi người dùng chủ động bấm Tạm dừng
            self._send_json(200, {"status": "CANCELLED", "saved": False, "request_id": request_id})
            return

        # Bước 3: CHỈ lưu Supabase/SQLite khi KHÔNG phải chế độ Khách và 10a lưu thành công
        if persist_server and out.get("history_saved"):
            _SESSION_STORE.save_context(
                session_id=thread_id,
                user_id=owner_id,
                summary=str(out.get("conversation_summary") or ""),
                history=list(out.get("conversation_history") or []),
            )

        self._send_json(
            200,
            {
                "status": "OK",
                "is_mock": use_mock,
                "is_guest": is_guest,
                "storage_backend": "local_storage_guest" if is_guest else _SESSION_STORE.backend_name,
                "session_id": session_id,
                "thread_id": thread_id,
                "turn_id": turn_id,
                "elapsed_ms": elapsed_ms,
                "review_result": review_result,
                "answer_items": list(out.get("answer_items") or []),
                "summary": out.get("summary"),
                "checklist_items": list(out.get("checklist_items") or []),
                "completed_tasks": list(out.get("completed_tasks") or []),
                "all_list_done": bool(out.get("all_list_done", False)),
                "conversation_summary": str(out.get("conversation_summary") or ""),
                "conversation_history": list(out.get("conversation_history") or []),
                "history_saved": bool(out.get("history_saved", False)),
                "conversation_summary_meta": out.get("conversation_summary_meta") or {},
                "node2_meta": out.get("node2_meta") or {},
                "node3_meta": out.get("node3_meta") or {},
                "node3f_meta": out.get("node3f_meta") or {},
                "node6_meta": out.get("node6_meta") or {},
                "web_search_status": "ready" if bool((os.getenv("PERPLEXITY_API_KEY") or "").strip()) else "missing_api_key",
            },
        )

    def _handle_chat_web_search(self, body: dict[str, Any]) -> None:
        """Gọi Node 7 (Perplexity Search API 5 domain + [MỚI NHẤT] + LLM riêng) cho câu hỏi ĐÃ pass phân loại."""
        query = str(body.get("query") or "").strip()
        task_id = str(body.get("task_id") or "").strip()
        session_id = str(body.get("session_id") or "").strip()
        use_mock = bool(body.get("_use_mock", False))
        if not query:
            self._send_json(400, {"status": "FAIL", "error": "Thiếu câu hỏi đã phân loại để tra cứu web."})
            return

        mod7 = _load_node7_module()
        # Chỉ dùng runner giả lập khi test chủ động truyền _use_mock=true
        s_fn = _demo_mock_web_search_runner if use_mock else None
        l_fn = _demo_mock_web_llm_runner if use_mock else None
        try:
            kq = mod7.run_web_search(query=query, search_fn=s_fn, llm_runner=l_fn)
        except ValueError as val_err:
            self._send_json(400, {"status": "FAIL", "error": str(val_err)})
            return
        except RuntimeError as rt_err:
            self._send_json(503, {"status": "FAIL", "error": str(rt_err)})
            return

        kq["task_id"] = task_id
        kq["session_id"] = session_id
        kq["is_mock"] = use_mock
        self._send_json(200, kq)

    def _dong_goi_chi_tiet_pending_review(self, du_lieu: dict[str, Any]) -> dict[str, Any]:
        """Ẩn mảng raw lớn nhưng gắn full_text vào từng chunk để Admin sửa đầy đủ nội dung."""
        import copy

        parent_text_map = {
            str(p.get("chunk_id") or ""): str(p.get("text") or "")
            for p in (du_lieu.get("new_parent_chunks") or [])
        }
        tra_ve = {
            k: copy.deepcopy(v)
            for k, v in du_lieu.items()
            if k not in ("new_parent_chunks", "new_semantic_chunks", "new_form_chunks")
        }
        attn = tra_ve.get("attention_required") or {}
        for item in attn.get("OCR_REVIEW") or []:
            cid = str(item.get("new_chunk_id") or "")
            if cid in parent_text_map:
                item["full_text"] = parent_text_map[cid]
        for item in attn.get("UPDATE_REPLACE") or []:
            cid = str((item.get("new_chunk") or {}).get("chunk_id") or "")
            if cid in parent_text_map:
                item["full_text"] = parent_text_map[cid]
        for item in tra_ve.get("auto_pass") or []:
            cid = str(item.get("new_chunk_id") or "")
            if cid in parent_text_map:
                item["full_text"] = parent_text_map[cid]
        return tra_ve

    def _handle_admin_ocr_pdf(self, body: dict[str, Any]) -> None:
        """Nhận PDF gốc (base64) -> gọi DocExtract OCR -> trích Markdown -> tự động chạy Agentic DeepSeek nếu bật."""
        raw_b64 = str(body.get("pdf_base64") or "").strip()
        if not raw_b64:
            raise ValueError("Thiếu nội dung tệp PDF (pdf_base64).")
        # Cắt prefix data URL nếu client gửi dạng data:application/pdf;base64,...
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            pdf_bytes = base64.b64decode(raw_b64)
        except Exception as err:
            raise ValueError(f"Dữ liệu PDF base64 không hợp lệ: {err}") from err

        filename = str(body.get("filename") or "van-ban.pdf").strip()
        engine = str(body.get("engine") or "auto").strip().lower()
        mode = str(body.get("mode") or "balanced").strip().lower()
        lang = str(body.get("lang") or "vie+eng").strip().lower()
        auto_analyze = bool(body.get("auto_analyze", True))
        ack_sig = bool(body.get("acknowledge_signature", True))
        so_hieu = str(body.get("so_hieu") or "").strip()
        original_law_name = str(body.get("original_law_name") or "").strip()
        effective_date = str(body.get("effective_date") or "").strip()
        today_iso = str(body.get("today_iso") or datetime.now(_VN_TZ).strftime("%Y-%m-%d")).strip()

        # Lưu bản PDF gốc vào uploaded_docs/
        UPLOADED_DOCS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(_VN_TZ).strftime("%Y%m%d_%H%M%S")
        safe_pdf_name = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(filename).name).strip("-") or "van-ban.pdf"
        if not safe_pdf_name.lower().endswith(".pdf"):
            safe_pdf_name += ".pdf"
        (UPLOADED_DOCS_DIR / f"{stamp}_{safe_pdf_name}").write_bytes(pdf_bytes)

        ocr_res = run_pdf_ocr_to_markdown(
            pdf_bytes=pdf_bytes,
            filename=safe_pdf_name,
            engine=engine,
            mode=mode,
            lang=lang,
            acknowledge_signature=ack_sig,
        )

        # Lưu luôn bản PDF có lớp chữ sau OCR để đối chiếu
        searchable_bytes = ocr_res.pop("searchable_pdf_bytes", None)
        if searchable_bytes:
            (UPLOADED_DOCS_DIR / f"{stamp}_ocr_{safe_pdf_name}").write_bytes(searchable_bytes)

        md_filename = safe_pdf_name[:-4] + ".md"
        if not auto_analyze:
            self._send_json(
                200,
                {
                    "status": "OCR_DONE",
                    "filename": md_filename,
                    "ocr": ocr_res,
                },
            )
            return

        # Tự động nạp file Markdown vừa trích xuất vào pipeline Agentic DeepSeek (agent_update_chunk)
        analyze_payload = {
            "filename": md_filename,
            "so_hieu": so_hieu,
            "original_law_name": original_law_name,
            "effective_date": effective_date,
            "today_iso": today_iso,
            "markdown_text": ocr_res["markdown_text"],
            "_ocr_meta": {
                "page_count": ocr_res["page_count"],
                "ocr_status": ocr_res["ocr_status"],
                "engine_used": ocr_res["engine_used"],
                "mode_used": ocr_res["mode_used"],
                "warnings": ocr_res["warnings"],
                "elapsed_ms": ocr_res["elapsed_ms"],
            },
        }
        self._handle_admin_analyze(analyze_payload)

    def _handle_pending_chunk_update(self, body: dict[str, Any]) -> None:
        """Sửa nội dung / tiêu đề 1 chunk ngay trong lô chờ duyệt."""
        session_id = str(body.get("session_id") or "").strip()
        ban_luu = doc_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id)
        if ban_luu is None:
            raise ValueError(f"Không tìm thấy lô chờ duyệt '{session_id}'.")
        res = update_chunk_in_pending_review(
            ban_luu,
            chunk_id=str(body.get("chunk_id") or ""),
            text=str(body.get("text") or ""),
            law_clause_title=body.get("law_clause_title"),
            mark_ocr_fixed=bool(body.get("mark_ocr_fixed", True)),
        )
        luu_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id, ban_luu)
        self._send_json(200, {"status": "OK", "updated": res, "review": self._dong_goi_chi_tiet_pending_review(ban_luu)})

    def _handle_pending_chunk_add(self, body: dict[str, Any]) -> None:
        """Thêm 1 Parent Chunk mới trực tiếp vào lô chờ duyệt."""
        session_id = str(body.get("session_id") or "").strip()
        ban_luu = doc_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id)
        if ban_luu is None:
            raise ValueError(f"Không tìm thấy lô chờ duyệt '{session_id}'.")
        res = add_chunk_to_pending_review(
            ban_luu,
            law_clause_title=str(body.get("law_clause_title") or ""),
            text=str(body.get("text") or ""),
            chunk_id=str(body.get("chunk_id") or ""),
            status=str(body.get("status") or "active"),
            so_hieu=str(body.get("so_hieu") or ""),
            original_law_name=str(body.get("original_law_name") or ""),
            issue_date=str(body.get("issue_date") or ""),
            source_url=str(body.get("source_url") or ""),
        )
        luu_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id, ban_luu)
        self._send_json(
            200,
            {
                "status": "OK",
                "added": res["review_item"],
                "review": self._dong_goi_chi_tiet_pending_review(ban_luu),
            },
        )

    def _handle_pending_chunk_delete(self, body: dict[str, Any]) -> None:
        """Xóa 1 chunk (và semantic con của nó) khỏi lô chờ duyệt."""
        session_id = str(body.get("session_id") or "").strip()
        ban_luu = doc_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id)
        if ban_luu is None:
            raise ValueError(f"Không tìm thấy lô chờ duyệt '{session_id}'.")
        res = delete_chunk_from_pending_review(ban_luu, chunk_id=str(body.get("chunk_id") or ""))
        luu_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id, ban_luu)
        self._send_json(200, {"status": "OK", "deleted": res, "review": self._dong_goi_chi_tiet_pending_review(ban_luu)})

    def _handle_qdrant_chunk_update(self, body: dict[str, Any]) -> None:
        """Sửa nội dung / tiêu đề / trạng thái của 1 chunk đang nằm trực tiếp trong Qdrant."""
        chunk_id = str(body.get("chunk_id") or "").strip()
        if not chunk_id:
            raise ValueError("Thiếu chunk_id cần sửa.")
        is_semantic = bool(body.get("is_semantic", False))
        new_text = str(body.get("text") or "").strip()
        if not new_text:
            raise ValueError("Nội dung chunk không được để trống.")
        new_status = str(body.get("status") or "").strip().lower()
        new_title = body.get("law_clause_title")

        store = _tao_qdrant_store_that()
        current = fetch_raw_chunk_payload(store, chunk_id)
        if current is None:
            raise ValueError(f"Không tìm thấy chunk '{chunk_id}' trên Qdrant.")
        is_semantic = bool(current.get("parent_chunk_id")) or is_semantic

        import hashlib
        import unicodedata

        norm_text = unicodedata.normalize("NFC", new_text).strip()
        text_changed = norm_text != str(current.get("text") or "")
        updated_payload = dict(current)
        updated_payload["text"] = norm_text
        if new_status:
            if new_status not in ("active", "amended", "expired"):
                raise ValueError("Trạng thái chỉ nhận active, amended hoặc expired.")
            updated_payload["status"] = new_status
        if not is_semantic:
            if new_title is not None and str(new_title).strip():
                updated_payload["law_clause_title"] = unicodedata.normalize("NFC", str(new_title)).strip()
            updated_payload["updated_at"] = lay_thoi_gian_hien_tai_vn()
        updated_payload["content_sha256"] = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()

        clean = validate_chunk_for_upsert(updated_payload, is_semantic=is_semantic)
        if text_changed:
            if is_semantic:
                store.upsert_chunks([], [clean])
            else:
                store.upsert_chunks([clean], [])
        else:
            patch = {k: v for k, v in clean.items() if k != "chunk_id"}
            store.update_payload(chunk_id, patch, is_semantic=is_semantic)

        _xoa_cache_chunks()
        admin_info = _xac_dinh_admin(self.headers) or {}
        ghi_su_kien_admin(
            admin_events_path=ADMIN_EVENTS_PATH,
            event_type="CHUNK_UPDATED",
            title=f"Sửa chunk: {chunk_id}",
            summary=f"{'Có nhúng lại vector' if text_changed else 'Chỉ cập nhật metadata ($0 re-embed)'} · Trạng thái: {clean.get('status')}",
            actor=str(admin_info.get("username") or "admin"),
            details={"chunk_id": chunk_id, "is_semantic": is_semantic, "re_embedded": text_changed},
        )
        self._send_json(200, {"status": "OK", "chunk": clean, "re_embedded": text_changed})

    def _handle_qdrant_chunk_add(self, body: dict[str, Any]) -> None:
        """Thêm mới 1 Parent Chunk (13 field chuẩn) trực tiếp vào Qdrant."""
        parent = build_parent_chunk_13(
            chunk_id=str(body.get("chunk_id") or ""),
            text=str(body.get("text") or ""),
            law_clause_title=str(body.get("law_clause_title") or ""),
            original_law_name=str(body.get("original_law_name") or ""),
            so_hieu=str(body.get("so_hieu") or ""),
            status=str(body.get("status") or "active"),
            issue_date=str(body.get("issue_date") or ""),
            source_url=str(body.get("source_url") or ""),
            public_source_path=str(body.get("public_source_path") or ""),
        )
        store = _tao_qdrant_store_that()
        if store.point_exists(parent["chunk_id"]):
            raise ValueError(f"chunk_id '{parent['chunk_id']}' đã tồn tại trên Qdrant.")
        store.upsert_chunks([parent], [])
        _xoa_cache_chunks()

        admin_info = _xac_dinh_admin(self.headers) or {}
        ghi_su_kien_admin(
            admin_events_path=ADMIN_EVENTS_PATH,
            event_type="CHUNK_ADDED",
            title=f"Thêm chunk thủ công: {parent['chunk_id']}",
            summary=f"{parent['original_law_name']} · {parent['law_clause_title']}",
            actor=str(admin_info.get("username") or "admin"),
            details={"chunk_id": parent["chunk_id"]},
        )
        self._send_json(200, {"status": "OK", "chunk": parent})

    def _handle_qdrant_chunk_delete(self, body: dict[str, Any]) -> None:
        """Xóa 1 chunk (và toàn bộ semantic con nếu xóa Parent) trực tiếp khỏi Qdrant."""
        chunk_id = str(body.get("chunk_id") or "").strip()
        if not chunk_id:
            raise ValueError("Thiếu chunk_id cần xóa.")
        delete_children = bool(body.get("delete_children", True))

        store = _tao_qdrant_store_that()
        current = fetch_raw_chunk_payload(store, chunk_id)
        if current is None:
            raise ValueError(f"Không tìm thấy chunk '{chunk_id}' trên Qdrant.")
        is_semantic = bool(current.get("parent_chunk_id"))

        ids_to_delete = [chunk_id]
        child_count = 0
        if not is_semantic and delete_children:
            children = store.list_children_semantics(chunk_id)
            child_ids = [str(c.get("chunk_id") or "") for c in children if c.get("chunk_id")]
            child_count = len(child_ids)
            ids_to_delete.extend(child_ids)

        deleted_count = store.delete_chunks(ids_to_delete)
        _xoa_cache_chunks()

        admin_info = _xac_dinh_admin(self.headers) or {}
        ghi_su_kien_admin(
            admin_events_path=ADMIN_EVENTS_PATH,
            event_type="CHUNK_DELETED",
            title=f"Xóa chunk: {chunk_id}",
            summary=f"Đã xóa {deleted_count} điểm ({'gồm ' + str(child_count) + ' semantic con' if child_count else '1 điểm'}).",
            actor=str(admin_info.get("username") or "admin"),
            details={"chunk_id": chunk_id, "deleted_ids": ids_to_delete},
        )
        self._send_json(200, {"status": "OK", "deleted_count": deleted_count, "deleted_children": child_count})

    def _handle_admin_analyze(self, body: dict[str, Any]) -> None:
        """Nhận văn bản .md mới -> tách chunk + chạy DeepSeek tool-calling trên Qdrant thật -> DỪNG chờ duyệt."""
        markdown_text = str(body.get("markdown_text") or "").strip()
        if not markdown_text:
            raise ValueError("Vui lòng chọn tệp .md hoặc dán nội dung văn bản luật cần nạp.")

        so_hieu = str(body.get("so_hieu") or "").strip()
        original_law_name = str(body.get("original_law_name") or "").strip()
        effective_date = str(body.get("effective_date") or "").strip()
        today_iso = str(body.get("today_iso") or datetime.now(_VN_TZ).strftime("%Y-%m-%d")).strip()
        filename = _chuan_hoa_ten_file_md(str(body.get("filename") or ""), so_hieu)

        # Lưu bản Markdown nguồn vào uploaded_docs/ (volume bền vững)
        UPLOADED_DOCS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(_VN_TZ).strftime("%Y%m%d_%H%M%S")
        md_path = UPLOADED_DOCS_DIR / f"{stamp}_{filename}"
        noi_dung_chuan = _dam_bao_frontmatter_markdown(
            markdown_text,
            so_hieu,
            original_law_name,
            effective_date,
            filename=filename,
            today_iso=today_iso,
        )
        md_path.write_text(noi_dung_chuan, encoding="utf-8")

        store = _tao_qdrant_store_that()
        if not store.client.collection_exists(store.collection_name):
            raise RuntimeError(f"Collection '{store.collection_name}' chưa được khởi tạo trong Qdrant.")

        # Chạy graph LangGraph thật với enable_ocr_check=True để DeepSeek chặn chunk lỗi chính tả/xót chữ OCR
        # (Đảm bảo 0 lệnh ghi nào xuống Qdrant trước khi Admin bấm Duyệt / Duyệt hàng loạt!)
        app = build_update_chunk_graph(store=store, enable_interrupt=False, enable_ocr_check=True)
        input_state: dict[str, Any] = {
            "new_markdown_path": str(md_path),
            "today_iso": today_iso,
        }
        if effective_date:
            input_state["document_effective_date"] = effective_date
        if so_hieu:
            input_state["new_so_hieu"] = so_hieu
        if original_law_name:
            input_state["new_original_law_name"] = original_law_name

        t0 = time.perf_counter()
        ket_qua = app.invoke(input_state)
        elapsed_ms = float(f"{(time.perf_counter() - t0) * 1000:.1f}")

        review_batch = dict(ket_qua.get("review_batch") or {})
        validation_errors = list(ket_qua.get("validation_errors") or [])
        attention_required, auto_pass = _tach_nhom_duyet_admin(review_batch, validation_errors)

        # Lấy 8 ký tự hex đầu làm session_id ngắn gọn
        session_id = f"rev-{uuid.uuid4().hex[:8]}"
        ban_luu = {
            "session_id": session_id,
            "created_at": lay_thoi_gian_hien_tai_vn(),
            "filename": filename,
            "md_path": str(md_path),
            "elapsed_ms": elapsed_ms,
            "review_batch": review_batch,
            "attention_required": attention_required,
            "auto_pass": auto_pass,
            "validation_errors": validation_errors,
            "tool_call_history": list(store.call_history),
            "audit_logs": list(ket_qua.get("audit_logs") or []),
            "new_parent_chunks": list(ket_qua.get("new_parent_chunks") or []),
            "new_semantic_chunks": list(ket_qua.get("new_semantic_chunks") or []),
            "new_form_chunks": list(ket_qua.get("new_form_chunks") or []),
        }
        luu_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id, ban_luu)

        doc_info = review_batch.get("new_document") or {}
        so_bieu_mau = len(ban_luu["new_form_chunks"])
        ghi_su_kien_admin(
            admin_events_path=ADMIN_EVENTS_PATH,
            event_type="REVIEW_CREATED",
            title=f"Tạo lô chờ duyệt: {doc_info.get('so_hieu') or filename}",
            summary=(
                f"Cần lưu ý: {attention_required['total_attention']} mục "
                f"(Lỗi OCR chặn DB: {len(attention_required['OCR_REVIEW'])}, "
                f"Thay thế/Bổ sung: {len(attention_required['UPDATE_REPLACE'])}, "
                f"Hết hạn: {len(attention_required['EXPIRE'])}, "
                f"Trùng: {len(attention_required['SKIPPED'])}) | "
                f"Tự động hợp lệ: {len(auto_pass)} mục (gồm {so_bieu_mau} biểu mẫu tách riêng)."
            ),
            batch_id=str(review_batch.get("batch_id") or ""),
            details={
                "session_id": session_id,
                "filename": filename,
                "elapsed_ms": elapsed_ms,
                "attention_count": attention_required["total_attention"],
                "auto_pass_count": len(auto_pass),
                "form_template_count": so_bieu_mau,
            },
        )

        # Trả về response không kèm mảng raw lớn nhưng có full_text cho từng mục để Admin sửa đầy đủ
        tra_ve = self._dong_goi_chi_tiet_pending_review(ban_luu)
        if isinstance(body.get("_ocr_meta"), dict):
            tra_ve["ocr_meta"] = body["_ocr_meta"]
        tra_ve["status"] = "PAUSED_FOR_REVIEW"
        self._send_json(200, tra_ve)

    def _handle_admin_decision(self, body: dict[str, Any]) -> None:
        """Thực thi duyệt chọn lọc / duyệt hàng loạt hoặc hủy bỏ 1 lô đang chờ."""
        session_id = str(body.get("session_id") or "").strip()
        ban_luu = doc_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id)
        if ban_luu is None:
            raise ValueError(f"Không tìm thấy lô chờ duyệt '{session_id}' (có thể đã được xử lý).")

        review_batch = dict(ban_luu.get("review_batch") or {})
        batch_id = str(review_batch.get("batch_id") or "")
        doc_info = review_batch.get("new_document") or {}
        decision_type = str(body.get("decision") or "cancel").strip().lower()
        admin_note = str(body.get("admin_note") or "").strip()

        store = _tao_qdrant_store_that()
        applied_summary = apply_human_batch_decision(
            review_batch=review_batch,
            human_decision=body,
            new_parent_chunks=list(ban_luu.get("new_parent_chunks") or []),
            new_semantic_chunks=list(ban_luu.get("new_semantic_chunks") or []),
            store=store,
            audit_log_path=AUDIT_LOG_PATH,
            pending_file=PENDING_EFFECTIVE_PATH,
            lifecycle_file=LIFECYCLE_PATH,
            new_form_chunks=list(ban_luu.get("new_form_chunks") or []),
        )

        xoa_phien_cho_duyet(PENDING_REVIEWS_DIR, session_id)
        _xoa_cache_chunks()

        if decision_type == "apply_batch":
            ghi_su_kien_admin(
                admin_events_path=ADMIN_EVENTS_PATH,
                event_type="BATCH_APPLIED",
                title=f"Đã duyệt nạp: {doc_info.get('so_hieu') or ban_luu.get('filename')}",
                summary=(
                    f"Thêm {applied_summary['inserted_parents']} Parent + {applied_summary['inserted_semantics']} Semantic + "
                    f"{applied_summary.get('inserted_forms', 0)} Biểu mẫu | "
                    f"Thay thế: {applied_summary['replaced_full_articles']} | "
                    f"Bổ sung ref: {applied_summary['partial_attached_refs']} | "
                    f"Hết hạn ngay: {applied_summary['expired_immediate_parents']} | "
                    f"Hẹn ngày: {applied_summary['expired_scheduled_items']} | "
                    f"Bỏ qua: {applied_summary['skipped_by_human']}."
                ),
                batch_id=batch_id,
                details={"admin_note": admin_note, "applied_summary": applied_summary},
            )
        else:
            ghi_su_kien_admin(
                admin_events_path=ADMIN_EVENTS_PATH,
                event_type="BATCH_CANCELLED",
                title=f"Đã hủy lô nạp: {doc_info.get('so_hieu') or ban_luu.get('filename')}",
                summary="Admin đã từ chối lô nạp — 0 thay đổi lên Qdrant.",
                batch_id=batch_id,
                details={"admin_note": admin_note},
            )

        self._send_json(
            200,
            {
                "status": "DONE",
                "approval_status": "approved" if decision_type == "apply_batch" else "rejected",
                "applied_summary": applied_summary,
            },
        )

    def _handle_admin_rollback(self, body: dict[str, Any]) -> None:
        """Hoàn tác nguyên lô theo batch_id trực tiếp trên Qdrant thật."""
        batch_id = str(body.get("batch_id") or "").strip()
        if not batch_id:
            raise ValueError("Thiếu batch_id cần hoàn tác.")

        store = _tao_qdrant_store_that()
        rb_report = rollback_batch(batch_id=batch_id, store=store, audit_log_path=AUDIT_LOG_PATH)
        _xoa_cache_chunks()

        ghi_su_kien_admin(
            admin_events_path=ADMIN_EVENTS_PATH,
            event_type="BATCH_ROLLBACK",
            title=f"Hoàn tác lô cập nhật: {batch_id}",
            summary=(
                f"Đã xóa {rb_report['deleted_new_chunks']} chunk mới và khôi phục "
                f"{rb_report['restored_parents']} Parent + {rb_report['restored_semantics']} Semantic cũ."
            ),
            batch_id=batch_id,
            details={"admin_note": str(body.get("admin_note") or "").strip(), "rollback_report": rb_report},
        )
        self._send_json(200, {"status": "ROLLED_BACK", "rollback_report": rb_report})


if __name__ == "__main__":
    host = os.getenv("TEST_SERVER_HOST", "0.0.0.0")
    port = int(os.getenv("TEST_SERVER_PORT", "8010"))
    server = ThreadingHTTPServer((host, port), EduRagRequestHandler)
    print(f"Edu_Agent_Rag Backend & Admin API đang chạy tại http://{host}:{port}/")
    server.serve_forever()
