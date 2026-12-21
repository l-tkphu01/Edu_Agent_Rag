"""Node 3: 3_nodeHybridRetrieve — truy xuất lai Qdrant RRF + lớp đệm Cosine BGE-M3 riêng cho từng Qi.

Nguyên tắc thiết kế chốt:
- MỖI câu trong Task List (task_package từ Node 2) chạy truy xuất HOÀN TOÀN ĐỘC LẬP, số lượng bằng nhau
  (KHÔNG gộp chung tổng 5 Parent cho cả List):
  1. Gọi OpenRouter baai/bge-m3 (qua lớp đệm RAM theo sha256) nhúng [q_main, q_policy] -> 2 vector 1024d.
  2. Mã hóa BM25 Sparse cho [q_main, q_policy] đồng bộ tokenizer nhánh chunk (bm25_vietnamese.py).
  3. Truy vấn Qdrant RRF (4 nhánh prefetch, bắt buộc status != "expired") và tự mở rộng prefetch nếu cần
     để đảm bảo đầu ra RRF luôn có tối thiểu 5 Parent Chunk khác nhau duy nhất (O(1) UUIDv5 + nhảy
     replaced_by_chunk_id tối đa 3 hops + khử trùng content_sha256 + chốt BM25 rank 1 khi gọi đích danh số hiệu).
  4. Chạy lớp BGE-M3 tính lại Cosine chính xác giữa vec(q_main) và vector dense của từng Parent Chunk,
     lấy THÊM tối thiểu 2 Parent Chunk NGOÀI tập 5 RRF có mức Cosine cao nhất so với q_main.
  -> Mỗi câu Qi trả về đủ 7 Parent Chunk khác nhau duy nhất (5 từ RRF + 2 bổ sung Cosine).
"""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any, Callable, TypedDict
import math
import os
import re
import sys
import threading
import time
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo tên thư mục: "3_nodeHybridRetrieve"
# Đi lên 2 cấp từ agent_node/3_nodeHybridRetrieve về gốc dự án
PROJECT_ROOT = NODE_DIR.parent.parent
INGESTION_DIR = PROJECT_ROOT / "ingestion_chunk"

# Bổ sung thư mục gốc dự án vào sys.path để import helper dùng chung agent_node.backend_utils khi nạp qua importlib
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
# Bổ sung thư mục ingestion_chunk vào sys.path để tái sử dụng nguyên bản tokenizer BM25, UUIDv5 và Cosine
if str(INGESTION_DIR) not in sys.path:
    sys.path.insert(0, str(INGESTION_DIR))

from agent_node.backend_utils import LEGAL_DOC_CODE_RE, normalize_vn_text, parse_int_safe, validate_safe_url
from bm25_vietnamese import _LEGAL_CODE_TOKEN_RE, ma_hoa_bm25_sparse
from ingest_qdrant import goi_openrouter_embedding_batch, tao_chuoi_dau_vao_vector
from legal_chunker import tao_uuid5_tu_chunk_id, tinh_cosine, tinh_sha256_van_ban

# Bộ đệm RAM thread-safe (LRU có giới hạn) cho vector BGE-M3 theo khóa (model_name, expected_dim, sha256)
# OrderedDict giữ thứ tự dùng gần nhất để loại bỏ mục cũ nhất khi vượt trần, tránh rò rỉ RAM khi server chạy lâu
_EMBEDDING_BUFFER_LOCK = threading.Lock()
_EMBEDDING_BUFFER: "OrderedDict[tuple[str, int, str], list[float]]" = OrderedDict()

# Biểu thức chính quy phát hiện câu hỏi nhắc đích danh số hiệu văn bản (khớp 100% QH14/QH15, VBHN, NĐ-CP, TT...)
_MA_VAN_BAN_RE = LEGAL_DOC_CODE_RE
# Biểu thức nhận diện trích dẫn Điều/Khoản/Điểm/Mục/Chương (hỗ trợ cả không dấu, chữ đ và số La Mã)
_DIEU_KHOAN_RE = re.compile(
    r"\b(?:"
    r"(?:điều|dieu|khoản|khoan|mục|muc|chương|chuong)\s+\d+[a-zđĐ]?"
    r"|(?:điểm|diem)\s+(?:\d+[a-zđĐ]?|[a-zđĐ])"
    r"|(?:chương|chuong|mục|muc)\s+[ivxlcdm]{1,6}"
    r")\b",
    flags=re.IGNORECASE,
)


def gop_ket_qua_co_reset(
    ket_qua_cu: list[dict[str, Any]] | None,
    ket_qua_moi: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Reducer LangGraph: nối kết quả từ các nhánh Send(); nhận None để xóa sạch kết quả của lượt hỏi trước.

    Tránh lỗi tích lũy chéo giữa các lượt hỏi khi graph chạy với checkpointer cùng 1 thread_id.
    """
    # Nếu bước chuẩn bị gửi None thì đây là lượt hỏi mới: xóa toàn bộ kết quả cũ
    if ket_qua_moi is None:
        return []
    # Toán tử 'or []' coi giá trị cũ None (lần đầu khởi tạo) là danh sách rỗng
    return list(ket_qua_cu or []) + list(ket_qua_moi)


class Node3State(TypedDict, total=False):
    """Schema State chuẩn LangGraph cho Node 3 (mỗi task Qi gom kết quả độc lập qua reducer có reset)."""

    task_packages: list[dict[str, Any]]
    task_package: dict[str, Any] | None
    # Reducer gom kết quả các nhánh Send() song song và tự reset ở đầu mỗi lượt hỏi mới
    raw_retrieval_results: Annotated[list[dict[str, Any]], gop_ket_qua_co_reset]
    # Danh sách cuối cùng đã sắp xếp chuẩn theo order t1..tN cho Main LLM (Node 6)
    task_retrieval_results: list[dict[str, Any]]
    node3_meta: dict[str, Any]


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của Node 3 từ file 3_nodeHybridRetrieve.config.yaml."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def xoa_dem_embedding() -> None:
    """Xóa sạch bộ đệm embedding trong RAM (tiện ích dùng cho kiểm thử độc lập)."""
    with _EMBEDDING_BUFFER_LOCK:
        _EMBEDDING_BUFFER.clear()


def _kiem_tra_url_an_toan(
    url: str,
    ten_truong: str,
    allow_qdrant_docker: bool | None = None,
) -> str:
    """Kiểm tra URL đích an toàn bằng validate_safe_url (chống SSRF; chỉ cho host Docker 'qdrant' khi dùng cho Qdrant)."""
    # Nếu caller không truyền rõ cờ allow_qdrant_docker thì tự suy luận theo tên trường
    if allow_qdrant_docker is None:
        # Toán tử 'or ""' tránh None trước khi chuyển chữ thường
        ten_thuong = str(ten_truong or "").lower()
        # Cấm host nội bộ 'qdrant' với embedding/api_address để tuân thủ nghiêm RULES.md
        la_qdrant = "api_address" not in ten_thuong and "embedding" not in ten_thuong
    else:
        la_qdrant = bool(allow_qdrant_docker)
    return validate_safe_url(url, allow_qdrant_docker=la_qdrant, field_name=ten_truong)


def _tao_qdrant_client(qdrant_cfg: dict[str, Any]):
    """Khởi tạo QdrantClient trỏ tới Docker Qdrant theo biến môi trường QDRANT_URL hoặc default_url."""
    from qdrant_client import QdrantClient

    # Toán tử 'or' lấy tên biến môi trường mặc định QDRANT_URL nếu config bỏ trống
    url_env = str(qdrant_cfg.get("url_env") or "QDRANT_URL")
    # Toán tử 'or' ưu tiên biến môi trường QDRANT_URL, nếu rỗng thì lấy default_url trong YAML
    raw_url = (os.getenv(url_env) or qdrant_cfg.get("default_url") or "http://127.0.0.1:6333").strip()
    qdrant_url = _kiem_tra_url_an_toan(raw_url, "qdrant_url", allow_qdrant_docker=True)
    return QdrantClient(url=qdrant_url, timeout=float(qdrant_cfg.get("timeout_sec", 10)))


def _tao_bo_loc_con_hieu_luc(exclude_status: str = "expired"):
    """Tạo bộ lọc Qdrant bắt buộc loại bỏ hoàn toàn các chunk có status == 'expired'."""
    from qdrant_client import models

    return models.Filter(
        must_not=[
            models.FieldCondition(
                key="status",
                match=models.MatchValue(value=exclude_status),
            )
        ]
    )


def _kiem_tra_vector_huu_han(vec: Any, expected_dim: int | None = None) -> list[float] | None:
    """Xác thực vector số thực hữu hạn (chặn rỗng, lệch chiều, bool, NaN/inf) và trả về bản sao độc lập."""
    # Chỉ chấp nhận danh sách hoặc tuple khác rỗng
    if not isinstance(vec, (list, tuple)) or not vec:
        return None
    # Nếu caller chỉ định kích thước kỳ vọng thì bắt buộc khớp chính xác số chiều
    if expected_dim is not None and len(vec) != expected_dim:
        return None
    vec_sach: list[float] = []
    # Duyệt từng phần tử: chặn bool (subclass của int), kiểu không phải số và NaN/inf
    for phan_tu in vec:
        if isinstance(phan_tu, bool) or not isinstance(phan_tu, (int, float)):
            return None
        gia_tri = float(phan_tu)
        if not math.isfinite(gia_tri):
            return None
        vec_sach.append(gia_tri)
    return vec_sach


def lay_vector_bge_m3_co_dem(
    danh_sach_van_ban: list[str],
    emb_cfg: dict[str, Any],
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> tuple[list[list[float]], dict[str, int]]:
    """Lớp đệm BGE-M3: tái dùng bản sao vector theo (model, dim, sha256), xác thực nguyên tử cả lô trước khi ghi cache."""
    # Trả rỗng ngay nếu danh sách đầu vào không có văn bản nào
    if not danh_sach_van_ban:
        return ([], {"cache_hits": 0, "api_embedded": 0})

    use_cache = bool(emb_cfg.get("enable_buffer_cache", True))
    max_items = max(1, int(emb_cfg.get("buffer_cache_max_items", 2048)))
    # Toán tử 'or' dùng tên model chuẩn baai/bge-m3 nếu cấu hình không ghi rõ
    model_name = str(emb_cfg.get("model_name") or "baai/bge-m3").strip()
    expected_dim = int(emb_cfg.get("dimensions", 1024))
    ket_qua: list[list[float] | None] = [None] * len(danh_sach_van_ban)
    can_nhung_text: list[str] = []
    can_nhung_keys: list[tuple[str, int, str]] = []
    key_to_positions: dict[tuple[str, int, str], list[int]] = {}
    cache_hits = 0

    with _EMBEDDING_BUFFER_LOCK:
        # Duyệt từng văn bản để kiểm tra cache theo khóa kết hợp (model_name, expected_dim, sha)
        for idx, van_ban in enumerate(danh_sach_van_ban):
            sha = tinh_sha256_van_ban(van_ban)
            cache_key = (model_name, expected_dim, sha)
            if use_cache and cache_key in _EMBEDDING_BUFFER:
                # Đánh dấu mục vừa dùng lên cuối hàng đợi LRU để không bị loại bỏ sớm
                _EMBEDDING_BUFFER.move_to_end(cache_key)
                # Trả bản sao list() để caller sửa danh sách không làm biến chất cache dùng chung
                ket_qua[idx] = list(_EMBEDDING_BUFFER[cache_key])
                cache_hits += 1
                continue
            # Gom các vị trí trùng văn bản trong cùng 1 batch để chỉ nhúng đúng 1 lần
            if cache_key in key_to_positions:
                key_to_positions[cache_key].append(idx)
                continue
            key_to_positions[cache_key] = [idx]
            can_nhung_text.append(van_ban)
            can_nhung_keys.append(cache_key)

    api_embedded = len(can_nhung_text)
    if can_nhung_text:
        if embed_fn is not None:
            cac_vec_moi = embed_fn(can_nhung_text, emb_cfg)
        else:
            # Cấm tuyệt đối host Docker 'qdrant' cho endpoint embedding (theo RULES.md)
            _kiem_tra_url_an_toan(
                str(emb_cfg.get("api_address") or ""),
                "embedding.api_address",
                allow_qdrant_docker=False,
            )
            # Toán tử 'or ""' tránh lỗi khi biến môi trường API key chưa được set
            api_key = (os.getenv(str(emb_cfg.get("api_key_env") or "OPENROUTER_API_KEY")) or "").strip()
            if not api_key:
                raise RuntimeError(f"Thiếu biến môi trường {emb_cfg.get('api_key_env')}.")
            cac_vec_moi = goi_openrouter_embedding_batch(can_nhung_text, emb_cfg, api_key=api_key)

        # Kiểm tra kiểu danh sách và số lượng vector trả về khớp chính xác số văn bản cần nhúng
        if not isinstance(cac_vec_moi, (list, tuple)) or len(cac_vec_moi) != len(can_nhung_text):
            raise ValueError("Số vector embedding trả về không khớp số văn bản cần nhúng.")

        # Bước xác thực nguyên tử TOÀN BỘ lô trước khi ghi bất kỳ mục nào vào _EMBEDDING_BUFFER
        cac_vec_hop_le: list[list[float]] = []
        for vec in cac_vec_moi:
            if not isinstance(vec, (list, tuple)):
                raise ValueError("Vector embedding trả về không phải danh sách số hợp lệ.")
            if len(vec) != expected_dim:
                raise ValueError(f"Vector trả về có {len(vec)} chiều, khác chuẩn {expected_dim} của {model_name}.")
            vec_sach = _kiem_tra_vector_huu_han(vec, expected_dim=expected_dim)
            if vec_sach is None:
                raise ValueError(f"Vector embedding trả về từ {model_name} chứa giá trị không hữu hạn (NaN/inf) hoặc sai kiểu.")
            cac_vec_hop_le.append(vec_sach)

        # Chỉ khi 100% vector trong lô đều đạt chuẩn mới ghi đồng loạt vào bộ đệm LRU
        with _EMBEDDING_BUFFER_LOCK:
            for cache_key, vec_sach in zip(can_nhung_keys, cac_vec_hop_le):
                if use_cache:
                    # Lưu bản sao độc lập vào cache chống mutable aliasing
                    _EMBEDDING_BUFFER[cache_key] = list(vec_sach)
                    _EMBEDDING_BUFFER.move_to_end(cache_key)
                    # Loại bỏ mục ít dùng nhất (đầu hàng đợi) khi vượt trần buffer_cache_max_items
                    while len(_EMBEDDING_BUFFER) > max_items:
                        _EMBEDDING_BUFFER.popitem(last=False)
                # Gán bản sao riêng cho từng vị trí đầu ra để các tham chiếu trùng text không chia sẻ cùng list
                for pos in key_to_positions[cache_key]:
                    ket_qua[pos] = list(vec_sach)

    # Kiểm tra an toàn toàn bộ vị trí đều đã có vector hợp lệ
    vec_day_du: list[list[float]] = []
    for vec in ket_qua:
        if vec is None:
            raise RuntimeError("Lỗi nội bộ: thiếu vector sau khi truy xuất lớp đệm BGE-M3.")
        vec_day_du.append(vec)
    return (vec_day_du, {"cache_hits": cache_hits, "api_embedded": api_embedded})


def _trich_vector_dense(
    point: Any,
    dense_name: str,
    expected_dim: int | None = None,
) -> list[float] | None:
    """Lấy và xác thực vector dense từ Record/ScoredPoint của Qdrant; trả None nếu rỗng, lệch chiều hoặc chứa NaN/inf."""
    raw_vec = getattr(point, "vector", None)
    # Chỉ xử lý khi Qdrant trả cấu trúc vector dạng dict có khóa dense_name
    if isinstance(raw_vec, dict):
        vec = raw_vec.get(dense_name)
        return _kiem_tra_vector_huu_han(vec, expected_dim=expected_dim)
    return None


def _chuyen_payload_ve_chunk_parent(
    client: Any,
    collection_name: str,
    dense_name: str,
    hit_payload: dict[str, Any],
    hit_vector: list[float] | None,
    exclude_status: str = "expired",
    max_ref_hops: int = 3,
    cache_points: dict[str, tuple[dict[str, Any], list[float] | None] | None] | None = None,
    expected_dim: int | None = None,
) -> tuple[dict[str, Any], list[float] | None, str, str | None] | None:
    """Ánh xạ ứng viên (Semantic hoặc Parent) về Parent hiệu lực mới nhất theo O(1) UUIDv5.

    Trả về `(parent_payload, parent_dense_vec, matched_from_id, replaced_from_id)` hoặc `None` nếu hết hiệu lực.
    """
    matched_id = str(hit_payload.get("chunk_id") or "")
    if not matched_id or str(hit_payload.get("status") or "") == exclude_status:
        return None

    if cache_points is None:
        cache_points = {}

    def _lay_diem_theo_chunk_id(cid: str) -> tuple[dict[str, Any], list[float] | None] | None:
        """Tra cứu O(1) điểm Qdrant theo UUIDv5(chunk_id) và lưu đệm cục bộ trong phạm vi 1 task."""
        if cid in cache_points:
            return cache_points[cid]
        point_uuid = tao_uuid5_tu_chunk_id(cid)
        ban_ghi = client.retrieve(
            collection_name=collection_name,
            ids=[point_uuid],
            with_payload=True,
            with_vectors=[dense_name],
        )
        if not ban_ghi:
            cache_points[cid] = None
            return None
        diem = ban_ghi[0]
        # Toán tử 'or {}' tránh lỗi khi điểm không có payload; lọc vector rỗng/lệch chiều/NaN thành None
        ket = (dict(diem.payload or {}), _trich_vector_dense(diem, dense_name, expected_dim=expected_dim))
        cache_points[cid] = ket
        return ket

    # Bước 1: Nếu ứng viên trúng là Semantic Chunk (có parent_chunk_id) -> lấy thẳng Parent Chunk gốc
    parent_id = hit_payload.get("parent_chunk_id")
    if parent_id:
        res_parent = _lay_diem_theo_chunk_id(str(parent_id))
        if res_parent is None:
            return None
        curr_payload, curr_vec = res_parent
    else:
        curr_payload = dict(hit_payload)
        # Xác thực lại hit_vector nếu có (rỗng/lệch chiều/NaN -> None để nạp lại hoặc re-embed)
        curr_vec = _kiem_tra_vector_huu_han(hit_vector, expected_dim=expected_dim) if hit_vector is not None else None
        # Nếu ứng viên Parent chưa kèm vector dense hợp lệ thì nạp O(1) từ Qdrant
        if curr_vec is None:
            res_self = _lay_diem_theo_chunk_id(matched_id)
            if res_self is not None:
                curr_payload, curr_vec = res_self

    if str(curr_payload.get("status") or "") == exclude_status:
        return None

    # Bước 2: Nếu Parent đã bị sửa đổi (amended) và có replaced_by_chunk_id -> nhảy tối đa max_ref_hops
    replaced_from: str | None = None
    visited: set[str] = {str(curr_payload.get("chunk_id") or "")}
    for _ in range(max_ref_hops):
        if str(curr_payload.get("status") or "") != "amended":
            break
        target_id = curr_payload.get("replaced_by_chunk_id")
        if not target_id:
            break
        target_str = str(target_id)
        if target_str in visited:
            break
        visited.add(target_str)
        res_moi = _lay_diem_theo_chunk_id(target_str)
        if res_moi is None:
            break
        payload_moi, vec_moi = res_moi
        # Không chuyển sang văn bản đã hết hiệu lực
        if str(payload_moi.get("status") or "") == exclude_status:
            break
        if replaced_from is None:
            replaced_from = str(curr_payload.get("chunk_id") or "")
        curr_payload = payload_moi
        curr_vec = vec_moi

    return (curr_payload, curr_vec, matched_id, replaced_from)


def _co_so_hieu_dich_danh(van_ban: str) -> bool:
    """Kiểm tra câu hỏi gốc có gọi đích danh số hiệu văn bản (QH14/15, VBHN, NĐ-CP...) hoặc Điều/Khoản hay không."""
    # Chuẩn hóa Unicode NFC và loại ký tự điều khiển/zero-width trước khi so khớp regex
    chuoi_nfc = normalize_vn_text(van_ban)
    # Nếu chuỗi rỗng thì không có trích dẫn đích danh
    if not chuoi_nfc:
        return False
    return bool(
        _MA_VAN_BAN_RE.search(chuoi_nfc)
        or _LEGAL_CODE_TOKEN_RE.search(chuoi_nfc)
        or _DIEU_KHOAN_RE.search(chuoi_nfc)
    )


def _chuyen_bm25_sang_sparse_vector(van_ban: str):
    """Tạo đối tượng SparseVector của Qdrant từ hàm mã hóa BM25 nhánh chunk (is_query=True)."""
    from qdrant_client import models

    sparse_dict = ma_hoa_bm25_sparse(van_ban, is_query=True)
    return models.SparseVector(
        indices=sparse_dict["indices"],
        values=sparse_dict["values"],
    )


def _tinh_cosine_parent(
    vec_q_main: list[float],
    parent_payload: dict[str, Any],
    parent_vec: list[float] | None,
    emb_cfg: dict[str, Any],
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> tuple[float, dict[str, int]]:
    """Tính lại Cosine BGE-M3 chính xác giữa vec(q_main) và vector dense của Parent Chunk (chặn lệch chiều/NaN)."""
    dem_stats = {"cache_hits": 0, "api_embedded": 0}
    # Dự phòng nếu bản ghi trên Qdrant thiếu dense vector (None hoặc rỗng []): nhúng lại đúng định dạng lúc ingest
    if parent_vec is None or len(parent_vec) == 0:
        noi_dung = tao_chuoi_dau_vao_vector(
            str(parent_payload.get("original_law_name") or ""),
            str(parent_payload.get("law_clause_title") or ""),
            str(parent_payload.get("text") or ""),
        )
        vecs, dem_stats = lay_vector_bge_m3_co_dem([noi_dung], emb_cfg, embed_fn=embed_fn)
        parent_vec = vecs[0]

    # Chặn tính Cosine sai khi vector bị lệch chiều so với vec_q_main
    if len(vec_q_main) != len(parent_vec):
        return (0.0, dem_stats)
    diem = tinh_cosine(vec_q_main, parent_vec)
    # Bảo đảm điểm Cosine luôn hữu hạn (không bao giờ trả NaN/inf làm lọt cổng low_relevance hoặc lỗi JSON)
    if not math.isfinite(diem):
        diem = 0.0
    # Cú pháp :.6f giữ độ chính xác 6 chữ số thập phân cho điểm tương đồng Cosine
    return (float(f"{diem:.6f}"), dem_stats)


def _tao_ban_ghi_dau_ra(
    parent_payload: dict[str, Any],
    source_stage: str,
    rank: int,
    rrf_score: float | None,
    cosine_score: float,
    matched_from_id: str,
    replaced_from_id: str | None,
    bm25_score: float | None = None,
) -> dict[str, Any]:
    """Đóng gói chuẩn 1 Parent Chunk trả ra (giữ nguyên vẹn payload 13 field gốc và tách riêng rrf_score/bm25_score)."""
    return {
        "chunk_id": str(parent_payload.get("chunk_id") or ""),
        "source_stage": source_stage,
        "rank": rank,
        # Toán tử if/else rút gọn: làm tròn rrf_score nếu có, ngược lại giữ None
        "rrf_score": float(f"{rrf_score:.6f}") if rrf_score is not None else None,
        # Toán tử if/else rút gọn: lưu điểm BM25 gốc ở trường riêng cho chunk được ghim đích danh, tránh méo thang RRF
        "bm25_score": float(f"{bm25_score:.6f}") if bm25_score is not None else None,
        "cosine_score_q_main": cosine_score,
        "matched_from_chunk_id": matched_from_id,
        "replaced_from_chunk_id": replaced_from_id,
        "payload": parent_payload,
    }


def _tim_top_rrf_parent(
    client: Any,
    q_main: str,
    q_policy: str,
    vec_q_main: list[float],
    vec_q_policy: list[float],
    sparse_q_main: Any,
    sparse_q_policy: Any,
    bo_loc: Any,
    cfg: dict[str, Any],
    cache_points: dict[str, Any],
    embed_fn: Callable[..., Any] | None = None,
) -> tuple[list[dict[str, Any]], int, bool, dict[str, int]]:
    """Bước 1: Truy vấn 4 nhánh RRF trên Qdrant và tự mở rộng prefetch để đủ tối thiểu 5 Parent duy nhất."""
    from qdrant_client import models

    q_cfg = cfg["qdrant"]
    emb_cfg = cfg["embedding"]
    f_cfg = cfg["fusion"]
    collection = str(q_cfg["collection_name"])
    dense_name = str(q_cfg.get("dense_vector_name") or "dense")
    sparse_name = str(q_cfg.get("sparse_vector_name") or "bm25")
    exclude_status = str(q_cfg.get("exclude_status") or "expired")
    expected_dim = int(emb_cfg.get("dimensions", 1024))
    max_ref_hops = int(f_cfg.get("max_ref_hops", 3))
    # Bảo đảm target_rrf không âm; nếu bằng 0 thì trả rỗng ngay (tránh truy vấn thừa và tránh IndexError khi ghim BM25)
    target_rrf = max(0, int(f_cfg.get("rrf_output_parent_chunks", 5)))
    if target_rrf == 0:
        return ([], 0, False, {"cache_hits": 0, "api_embedded": 0})
    widths = list(f_cfg.get("rrf_prefetch_widths") or [5, 12, 25])

    # Giữ độ rộng đầu tiên tối thiểu theo cấu hình dense_limit_per_query / bm25_limit_per_query
    if not widths:
        widths = [max(int(f_cfg.get("dense_limit_per_query", 5)), int(f_cfg.get("bm25_limit_per_query", 5)))]

    best_map: dict[str, tuple[float | None, dict[str, Any], list[float] | None, str, str | None, float | None]] = {}
    used_width = int(widths[0])
    for width in widths:
        used_width = int(width)
        prefetch_list = [
            models.Prefetch(query=vec_q_main, using=dense_name, filter=bo_loc, limit=used_width),
            models.Prefetch(query=vec_q_policy, using=dense_name, filter=bo_loc, limit=used_width),
        ]
        # Chỉ thêm nhánh BM25 khi chuỗi có token hợp lệ (mảng indices không rỗng)
        if sparse_q_main.indices:
            prefetch_list.append(models.Prefetch(query=sparse_q_main, using=sparse_name, filter=bo_loc, limit=used_width))
        if sparse_q_policy.indices:
            prefetch_list.append(models.Prefetch(query=sparse_q_policy, using=sparse_name, filter=bo_loc, limit=used_width))

        res_rrf = client.query_points(
            collection_name=collection,
            prefetch=prefetch_list,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=used_width * len(prefetch_list),
            with_payload=True,
            with_vectors=[dense_name],
        )

        # Ánh xạ ứng viên RRF về Parent hiệu lực và khử trùng bằng content_sha256 (giữ điểm RRF cao nhất)
        temp_map: dict[str, tuple[float | None, dict[str, Any], list[float] | None, str, str | None, float | None]] = {}
        seen_cids: set[str] = set()
        for pt in res_rrf.points:
            resolved = _chuyen_payload_ve_chunk_parent(
                client=client,
                collection_name=collection,
                dense_name=dense_name,
                hit_payload=dict(pt.payload or {}),
                hit_vector=_trich_vector_dense(pt, dense_name, expected_dim=expected_dim),
                exclude_status=exclude_status,
                max_ref_hops=max_ref_hops,
                cache_points=cache_points,
                expected_dim=expected_dim,
            )
            if resolved is None:
                continue
            p_payload, p_vec, matched_id, replaced_from = resolved
            p_cid = str(p_payload.get("chunk_id") or "")
            p_sha = str(p_payload.get("content_sha256") or tinh_sha256_van_ban(str(p_payload.get("text") or "")))
            score_raw = float(getattr(pt, "score", 0.0) or 0.0)
            # Toán tử if/else rút gọn: thay điểm không hữu hạn bằng 0.0
            score = score_raw if math.isfinite(score_raw) else 0.0
            # Bỏ qua nếu Parent đã tồn tại với điểm RRF cao hơn
            if p_sha in temp_map:
                diem_cu = temp_map[p_sha][0]
                if diem_cu is None or score > diem_cu:
                    temp_map[p_sha] = (score, p_payload, p_vec, matched_id, replaced_from, None)
                continue
            if p_cid in seen_cids:
                continue
            seen_cids.add(p_cid)
            temp_map[p_sha] = (score, p_payload, p_vec, matched_id, replaced_from, None)

        best_map = temp_map
        if len(best_map) >= target_rrf:
            break

    # Sắp xếp giảm dần theo điểm RRF (lambda lấy phần tử điểm ở vị trí 0 của tuple, mặc định 0.0 nếu None)
    da_sap_xep = sorted(best_map.values(), key=lambda x: float(x[0] or 0.0), reverse=True)
    # Cú pháp [:target_rrf] giữ đúng top target_rrf (5) Parent duy nhất có điểm RRF cao nhất
    chon_rrf = da_sap_xep[:target_rrf]

    # Chốt an toàn số hiệu: nếu q_main gọi đích danh Điều/số hiệu thì bảo đảm BM25 rank 1 nằm trong top 5
    citation_pinned = False
    if target_rrf > 0 and int(f_cfg.get("keep_exact_citation_bm25_top", 1)) > 0 and _co_so_hieu_dich_danh(q_main) and sparse_q_main.indices:
        bm25_top = client.query_points(
            collection_name=collection,
            query=sparse_q_main,
            using=sparse_name,
            query_filter=bo_loc,
            limit=1,
            with_payload=True,
            with_vectors=[dense_name],
        )
        if bm25_top.points:
            pt1 = bm25_top.points[0]
            resolved_1 = _chuyen_payload_ve_chunk_parent(
                client=client,
                collection_name=collection,
                dense_name=dense_name,
                hit_payload=dict(pt1.payload or {}),
                hit_vector=_trich_vector_dense(pt1, dense_name, expected_dim=expected_dim),
                exclude_status=exclude_status,
                max_ref_hops=max_ref_hops,
                cache_points=cache_points,
                expected_dim=expected_dim,
            )
            if resolved_1 is not None:
                p1_payload, p1_vec, m1_id, r1_from = resolved_1
                p1_cid = str(p1_payload.get("chunk_id") or "")
                p1_sha = str(p1_payload.get("content_sha256") or tinh_sha256_van_ban(str(p1_payload.get("text") or "")))
                # Set comprehension gom các chunk_id và content_sha256 hiện có trong Top 5 RRF
                rrf_ids = {str(item[1].get("chunk_id") or "") for item in chon_rrf}
                # Set comprehension chống chèn trùng nội dung gốc dù khác chunk_id
                rrf_shas = {
                    str(item[1].get("content_sha256") or tinh_sha256_van_ban(str(item[1].get("text") or "")))
                    for item in chon_rrf
                }
                if p1_cid not in rrf_ids and p1_sha not in rrf_shas:
                    bm_score_raw = float(getattr(pt1, "score", 0.0) or 0.0)
                    # Toán tử if/else rút gọn: thay điểm BM25 không hữu hạn bằng 0.0
                    bm_score = bm_score_raw if math.isfinite(bm_score_raw) else 0.0
                    # Giữ rrf_score=None và lưu riêng điểm IDF vào bm25_score để không làm nhiễu thang điểm RRF
                    muc_moi = (None, p1_payload, p1_vec, m1_id, r1_from, bm_score)
                    if target_rrf > 0 and len(chon_rrf) >= target_rrf:
                        # Thay thế phần tử thứ 5 (vị trí cuối) bằng chunk khớp chính xác số hiệu BM25 rank 1
                        chon_rrf[-1] = muc_moi
                    elif target_rrf > 0:
                        chon_rrf.append(muc_moi)
                    citation_pinned = True

    # Tính lại Cosine BGE-M3 so với q_main cho cả 5 Parent RRF để minh bạch điểm so sánh
    ket_qua_rrf: list[dict[str, Any]] = []
    tong_dem = {"cache_hits": 0, "api_embedded": 0}
    for idx, (rrf_sc, p_payload, p_vec, m_id, r_from, bm_sc) in enumerate(chon_rrf, start=1):
        cos_sc, dem_item = _tinh_cosine_parent(vec_q_main, p_payload, p_vec, emb_cfg, embed_fn=embed_fn)
        tong_dem["cache_hits"] += dem_item["cache_hits"]
        tong_dem["api_embedded"] += dem_item["api_embedded"]
        ket_qua_rrf.append(
            _tao_ban_ghi_dau_ra(
                parent_payload=p_payload,
                source_stage="rrf_top5",
                rank=idx,
                rrf_score=rrf_sc,
                cosine_score=cos_sc,
                matched_from_id=m_id,
                replaced_from_id=r_from,
                bm25_score=bm_sc,
            )
        )

    return (ket_qua_rrf, used_width, citation_pinned, tong_dem)


def _lay_them_parent_cosine_ngoai_rrf(
    client: Any,
    vec_q_main: list[float],
    bo_loc: Any,
    rrf_chunks: list[dict[str, Any]],
    cfg: dict[str, Any],
    cache_points: dict[str, Any],
    embed_fn: Callable[..., Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Bước 2: Lớp BGE-M3 tính lại Cosine với q_main, chọn thêm tối thiểu 2 Parent NGOÀI tập 5 RRF."""
    q_cfg = cfg["qdrant"]
    emb_cfg = cfg["embedding"]
    f_cfg = cfg["fusion"]
    collection = str(q_cfg["collection_name"])
    dense_name = str(q_cfg.get("dense_vector_name") or "dense")
    exclude_status = str(q_cfg.get("exclude_status") or "expired")
    expected_dim = int(emb_cfg.get("dimensions", 1024))
    max_ref_hops = int(f_cfg.get("max_ref_hops", 3))
    extra_target = int(f_cfg.get("cosine_extra_parent_chunks", 2))
    cand_limits = list(f_cfg.get("cosine_candidate_limits") or [30, 80])

    if extra_target <= 0:
        return ([], {"cache_hits": 0, "api_embedded": 0})

    # Set comprehension khóa toàn bộ chunk_id và content_sha256 đã nằm trong Top 5 RRF
    excluded_ids = {str(muc["chunk_id"]) for muc in rrf_chunks}
    excluded_shas = {
        str(muc["payload"].get("content_sha256") or tinh_sha256_van_ban(str(muc["payload"].get("text") or "")))
        for muc in rrf_chunks
    }

    tong_dem = {"cache_hits": 0, "api_embedded": 0}
    ung_vien_ngoai: dict[str, tuple[float, dict[str, Any], str, str | None]] = {}

    for lim in cand_limits:
        res_dense = client.query_points(
            collection_name=collection,
            query=vec_q_main,
            using=dense_name,
            query_filter=bo_loc,
            limit=int(lim),
            with_payload=True,
            with_vectors=[dense_name],
        )
        seen_cids_ngoai: set[str] = set()
        temp_ngoai: dict[str, tuple[float, dict[str, Any], str, str | None]] = {}

        for pt in res_dense.points:
            resolved = _chuyen_payload_ve_chunk_parent(
                client=client,
                collection_name=collection,
                dense_name=dense_name,
                hit_payload=dict(pt.payload or {}),
                hit_vector=_trich_vector_dense(pt, dense_name, expected_dim=expected_dim),
                exclude_status=exclude_status,
                max_ref_hops=max_ref_hops,
                cache_points=cache_points,
                expected_dim=expected_dim,
            )
            if resolved is None:
                continue
            p_payload, p_vec, m_id, r_from = resolved
            p_cid = str(p_payload.get("chunk_id") or "")
            p_sha = str(p_payload.get("content_sha256") or tinh_sha256_van_ban(str(p_payload.get("text") or "")))
            # Tuyệt đối loại trừ mọi Parent đã thuộc tập 5 RRF hoặc trùng nội dung gốc
            if p_cid in excluded_ids or p_sha in excluded_shas:
                continue
            if p_cid in seen_cids_ngoai or p_sha in temp_ngoai:
                continue
            seen_cids_ngoai.add(p_cid)

            cos_sc, dem_item = _tinh_cosine_parent(vec_q_main, p_payload, p_vec, emb_cfg, embed_fn=embed_fn)
            tong_dem["cache_hits"] += dem_item["cache_hits"]
            tong_dem["api_embedded"] += dem_item["api_embedded"]
            temp_ngoai[p_sha] = (cos_sc, p_payload, m_id, r_from)

        ung_vien_ngoai = temp_ngoai
        if len(ung_vien_ngoai) >= extra_target:
            break

    # Sắp xếp giảm dần theo điểm Cosine BGE-M3 tính lại với q_main (lambda lấy phần tử điểm ở vị trí 0)
    da_sap_xep = sorted(ung_vien_ngoai.values(), key=lambda x: x[0], reverse=True)
    # Cú pháp [:extra_target] lấy đúng 2 Parent Chunk ngoài RRF có điểm Cosine cao nhất
    chon_them = da_sap_xep[:extra_target]

    ket_qua_them: list[dict[str, Any]] = []
    start_rank = len(rrf_chunks) + 1
    for buoc, (cos_sc, p_payload, m_id, r_from) in enumerate(chon_them):
        ket_qua_them.append(
            _tao_ban_ghi_dau_ra(
                parent_payload=p_payload,
                source_stage="cosine_extra_top2",
                rank=start_rank + buoc,
                rrf_score=None,
                cosine_score=cos_sc,
                matched_from_id=m_id,
                replaced_from_id=r_from,
            )
        )

    return (ket_qua_them, tong_dem)


def _task_can_truy_xuat(task_package: Any, skip_statuses: set[str]) -> bool:
    """Kiểm tra nhanh 1 task có thật sự cần mở QdrantClient hay sẽ bị bỏ qua / cô lập lỗi cấu trúc."""
    # Phần tử không phải dict sẽ bị cô lập thành lỗi cấu trúc, không cần kết nối Qdrant
    if not isinstance(task_package, dict):
        return False
    q_main = normalize_vn_text(task_package.get("q_main")).strip()
    # Toán tử 'or' mặc định status='ok' khi trường status thiếu hoặc rỗng
    task_status = str(task_package.get("status") or "ok").strip()
    # Bỏ qua khi task bị chặn bởi Node 2 hoặc câu hỏi gốc rỗng
    if task_status in skip_statuses or not q_main:
        return False
    return True


def truy_van_mot_task(
    task_package: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    qdrant_client: Any = None,
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> dict[str, Any]:
    """Chạy truy xuất lai + lớp đệm Cosine BGE-M3 ĐỘC LẬP cho đúng 1 câu hỏi từ List (Node 2)."""
    start = time.perf_counter()
    # Khởi tạo giá trị dự phòng an toàn trước try/except để luôn cô lập tốt mọi lỗi cấu trúc task_package
    task_id = "t1"
    order = 1
    q_main = ""
    q_policy = ""
    tu_tao_client = False
    client = None

    try:
        # Đọc cấu hình riêng của Node 3 nếu caller chưa truyền sẵn
        if cfg is None:
            cfg = load_config()
        # Kiểm tra kiểu dict của task_package để phần tử None/sai kiểu không làm sập cả batch
        if not isinstance(task_package, dict):
            raise TypeError(f"task_package phải là dict hợp lệ, nhận được {type(task_package).__name__}.")

        # Toán tử 'or' mặc định task_id='t1' khi thiếu hoặc rỗng
        task_id = str(task_package.get("task_id") or "t1")
        # Dùng parse_int_safe để bảo toàn chính xác order=0 và tránh crash khi order='abc' hoặc None
        order = parse_int_safe(task_package.get("order"), default=1)
        q_main = normalize_vn_text(task_package.get("q_main")).strip()
        q_policy_goc = normalize_vn_text(task_package.get("q_policy")).strip()
        # Toán tử 'or' mặc định status='ok' khi trường status bị bỏ trống
        task_status = str(task_package.get("status") or "ok").strip()
        # Toán tử 'or' dùng lại q_main làm truy vấn phụ khi Node 2 không tạo được q_policy
        q_policy = q_policy_goc or q_main
        skip_statuses = set(cfg["fusion"].get("skip_task_statuses") or ["invalid_query"])

        # Chỉ bỏ qua khi task bị Node 2 chặn bảo mật (invalid_query) hoặc không có câu hỏi gốc (0 tài nguyên).
        # Task status='error' (LLM viết lại lỗi/timeout) vẫn là câu hỏi hợp lệ -> vẫn truy xuất bằng q_main.
        if task_status in skip_statuses or not q_main:
            # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
            elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
            return {
                "task_id": task_id,
                "order": order,
                "q_main": q_main,
                "q_policy": q_policy,
                "status": "skipped",
                "rrf_parent_chunks": [],
                "cosine_extra_chunks": [],
                "parent_chunks": [],
                "meta": {
                    "reason": f"Bỏ qua do task từ Node 2 có status='{task_status}'.",
                    "rrf_count": 0,
                    "cosine_extra_count": 0,
                    "total_parent_count": 0,
                    "elapsed_ms": elapsed_ms,
                    "error": "",
                },
            }

        emb_cfg = cfg["embedding"]
        q_cfg = cfg["qdrant"]
        tu_tao_client = qdrant_client is None
        # Toán tử if/else rút gọn: ưu tiên client truyền vào, ngược lại tự tạo (và tự đóng ở finally)
        client = qdrant_client if qdrant_client is not None else _tao_qdrant_client(q_cfg)
        bo_loc = _tao_bo_loc_con_hieu_luc(str(q_cfg.get("exclude_status") or "expired"))

        # Bước 1: Nhúng batch [q_main, q_policy] trong 1 request qua lớp đệm BGE-M3
        vectors, dem_q = lay_vector_bge_m3_co_dem([q_main, q_policy], emb_cfg, embed_fn=embed_fn)
        vec_q_main, vec_q_policy = vectors[0], vectors[1]

        # Bước 2: Mã hóa BM25 Sparse tiếng Việt đồng bộ nhánh chunk
        sparse_q_main = _chuyen_bm25_sang_sparse_vector(q_main)
        sparse_q_policy = _chuyen_bm25_sang_sparse_vector(q_policy)

        cache_points: dict[str, Any] = {}
        # Bước 3: RRF -> tối thiểu 5 Parent Chunk khác nhau duy nhất cho riêng task này
        rrf_chunks, used_width, citation_pinned, dem_rrf = _tim_top_rrf_parent(
            client=client,
            q_main=q_main,
            q_policy=q_policy,
            vec_q_main=vec_q_main,
            vec_q_policy=vec_q_policy,
            sparse_q_main=sparse_q_main,
            sparse_q_policy=sparse_q_policy,
            bo_loc=bo_loc,
            cfg=cfg,
            cache_points=cache_points,
            embed_fn=embed_fn,
        )

        # Bước 4: Lớp đệm BGE-M3 tính lại Cosine với q_main -> thêm tối thiểu 2 Parent ngoài RRF
        extra_chunks, dem_extra = _lay_them_parent_cosine_ngoai_rrf(
            client=client,
            vec_q_main=vec_q_main,
            bo_loc=bo_loc,
            rrf_chunks=rrf_chunks,
            cfg=cfg,
            cache_points=cache_points,
            embed_fn=embed_fn,
        )

        tat_ca_parent = rrf_chunks + extra_chunks
        target_rrf = max(0, int(cfg["fusion"].get("rrf_output_parent_chunks", 5)))
        target_extra = max(0, int(cfg["fusion"].get("cosine_extra_parent_chunks", 2)))
        status_cuoi = "ok"
        if len(rrf_chunks) < target_rrf or len(extra_chunks) < target_extra:
            status_cuoi = "partial_ok"

        # Đánh dấu độ liên quan thấp (câu hỏi ngoài phạm vi kho luật) để Node 6 không trả lời bừa
        nguong_lien_quan = float(cfg["fusion"].get("low_relevance_cosine_threshold", 0.55))
        # List comprehension lấy điểm Cosine với q_main của toàn bộ Parent trả về
        cac_diem_cos = [float(c["cosine_score_q_main"]) for c in tat_ca_parent]
        # Toán tử if/else rút gọn: không có chunk nào thì coi điểm cao nhất bằng 0.0
        max_cos = max(cac_diem_cos) if cac_diem_cos else 0.0

        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_policy,
            "status": status_cuoi,
            "rrf_parent_chunks": rrf_chunks,
            "cosine_extra_chunks": extra_chunks,
            "parent_chunks": tat_ca_parent,
            "meta": {
                "rrf_count": len(rrf_chunks),
                "cosine_extra_count": len(extra_chunks),
                "total_parent_count": len(tat_ca_parent),
                "rrf_prefetch_width_used": used_width,
                "citation_bm25_pinned": citation_pinned,
                "policy_degraded": not q_policy_goc or task_status != "ok",
                "max_cosine_q_main": max_cos,
                "low_relevance": max_cos < nguong_lien_quan,
                "embedding_cache_hits": dem_q["cache_hits"] + dem_rrf["cache_hits"] + dem_extra["cache_hits"],
                "embedding_api_calls": dem_q["api_embedded"] + dem_rrf["api_embedded"] + dem_extra["api_embedded"],
                "elapsed_ms": elapsed_ms,
                "error": "",
            },
        }
    except Exception as err:
        # Cô lập lỗi riêng cho từng câu hỏi Qi: không làm sập các câu hỏi khác trong List
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_policy,
            "status": "error",
            "rrf_parent_chunks": [],
            "cosine_extra_chunks": [],
            "parent_chunks": [],
            "meta": {
                "rrf_count": 0,
                "cosine_extra_count": 0,
                "total_parent_count": 0,
                "elapsed_ms": elapsed_ms,
                "error": str(err),
            },
        }
    finally:
        # Chỉ đóng kết nối do chính hàm này tự tạo (tránh rò rỉ socket khi server chạy lâu)
        if tu_tao_client and client is not None:
            client.close()


def _tong_hop_meta_node3(
    results: list[dict[str, Any]],
    cfg: dict[str, Any],
    start: float,
) -> dict[str, Any]:
    """Tổng hợp thống kê toàn bộ các nhánh truy xuất của Node 3 (kèm số liệu cache embedding)."""
    ok_count = 0
    partial_count = 0
    skipped_count = 0
    error_count = 0
    low_relevance_count = 0
    total_parents = 0
    total_embedding_cache_hits = 0
    total_embedding_api_calls = 0

    # Duyệt từng kết quả task để cộng dồn trạng thái, số Parent và hiệu quả bộ đệm embedding
    for item in results:
        st = item.get("status")
        if st == "ok":
            ok_count += 1
        elif st == "partial_ok":
            partial_count += 1
        elif st == "skipped":
            skipped_count += 1
        else:
            error_count += 1
        # Toán tử 'or {}' phòng trường hợp bản ghi không có trường meta
        meta_item = item.get("meta") or {}
        if meta_item.get("low_relevance"):
            low_relevance_count += 1
        # Toán tử 'or []' phòng trường hợp thiếu danh sách parent_chunks
        total_parents += len(item.get("parent_chunks") or [])
        total_embedding_cache_hits += parse_int_safe(meta_item.get("embedding_cache_hits"), default=0)
        total_embedding_api_calls += parse_int_safe(meta_item.get("embedding_api_calls"), default=0)

    if not results:
        status = "empty_input"
    elif skipped_count == len(results):
        # Toàn bộ task đều bị Node 2 chặn -> không có dữ liệu nào cho Node 6, không được báo "ok"
        status = "all_skipped"
    elif error_count == 0 and partial_count == 0:
        status = "ok"
    elif ok_count > 0 or partial_count > 0:
        status = "partial_ok"
    else:
        status = "all_failed"

    f_cfg = cfg["fusion"]
    # Cú pháp :.1f làm tròn tổng thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "status": status,
        "task_count": len(results),
        "ok_count": ok_count,
        "partial_count": partial_count,
        "skipped_count": skipped_count,
        "error_count": error_count,
        "low_relevance_count": low_relevance_count,
        "total_parent_chunks_returned": total_parents,
        "total_embedding_cache_hits": total_embedding_cache_hits,
        "total_embedding_api_calls": total_embedding_api_calls,
        "per_task_rrf_target": int(f_cfg.get("rrf_output_parent_chunks", 5)),
        "per_task_cosine_extra_target": int(f_cfg.get("cosine_extra_parent_chunks", 2)),
        "per_task_total_target": int(f_cfg.get("rrf_output_parent_chunks", 5)) + int(f_cfg.get("cosine_extra_parent_chunks", 2)),
        "elapsed_ms": elapsed_ms,
    }


def run_node(
    state: dict[str, Any],
    qdrant_client: Any = None,
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph cho Node 3 — chạy độc lập từng task_package trong List."""
    start = time.perf_counter()
    cfg = load_config()

    # Hỗ trợ cả truyền danh sách task_packages lẫn truyền đơn lẻ 1 task_package
    danh_sach_task: list[Any] = []
    if isinstance(state.get("task_packages"), list) and state["task_packages"]:
        danh_sach_task = list(state["task_packages"])
    elif state.get("task_package") is not None:
        danh_sach_task = [state["task_package"]]
    elif isinstance(state.get("task_packages"), list):
        danh_sach_task = list(state["task_packages"])

    if not danh_sach_task:
        return {
            "task_retrieval_results": [],
            "node3_meta": _tong_hop_meta_node3([], cfg, start),
        }

    # Chỉ khởi tạo QdrantClient khi có ít nhất 1 task cần truy xuất (100% skipped -> 0 tài nguyên)
    skip_statuses = set(cfg["fusion"].get("skip_task_statuses") or ["invalid_query"])
    # Biểu thức generator trong any() kiểm tra xem batch có ít nhất 1 task cần truy xuất Qdrant hay không
    co_task_can_truy_xuat = any(_task_can_truy_xuat(pkg, skip_statuses) for pkg in danh_sach_task)
    tu_tao_client = qdrant_client is None and co_task_can_truy_xuat
    # Toán tử if/else rút gọn: chỉ tạo QdrantClient dùng chung khi thật sự có task cần truy xuất
    client = _tao_qdrant_client(cfg["qdrant"]) if tu_tao_client else qdrant_client
    max_workers = max(1, int(cfg["fusion"].get("max_workers", 5)))
    ket_qua: list[dict[str, Any]] = []

    try:
        if len(danh_sach_task) == 1:
            ket_qua.append(truy_van_mot_task(danh_sach_task[0], cfg=cfg, qdrant_client=client, embed_fn=embed_fn))
        else:
            so_luong = min(max_workers, len(danh_sach_task))
            with ThreadPoolExecutor(max_workers=so_luong) as pool:
                # List comprehension gửi song song từng câu Qi thành 1 luồng truy xuất hoàn toàn riêng biệt
                futures = [
                    pool.submit(truy_van_mot_task, pkg, cfg, client, embed_fn)
                    for pkg in danh_sach_task
                ]
                for fut in futures:
                    ket_qua.append(fut.result())
    finally:
        # Đóng kết nối Qdrant nếu chính run_node tự tạo (client mock/truyền vào do caller quản lý)
        if tu_tao_client and client is not None:
            client.close()

    # Sắp xếp tất định theo cặp (order, task_id) (lambda lấy khóa order an toàn và task_id)
    ket_qua.sort(key=lambda muc: (parse_int_safe(muc.get("order"), default=0), str(muc.get("task_id") or "")))
    return {
        "task_retrieval_results": ket_qua,
        "node3_meta": _tong_hop_meta_node3(ket_qua, cfg, start),
    }


def build_node3_graph(
    checkpointer: Any = None,
    qdrant_client: Any = None,
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
):
    """Dựng StateGraph Node 3 dùng LangGraph Send() fan-out song song cho từng câu hỏi trong List."""
    from langgraph.graph import StateGraph, START, END
    from langgraph.types import Send

    def _prepare_node(state: Node3State) -> dict[str, Any]:
        """Bước 3a: Ghi nhận thời điểm bắt đầu và chuẩn hóa danh sách task_packages (ưu tiên task_package mới)."""
        started_at = time.perf_counter()
        tasks: list[Any] = []
        # Nếu đầu vào lượt này có task_package đơn lẻ mới (khác None) thì ưu tiên xử lý và không dùng lại lượt cũ
        if state.get("task_package") is not None:
            tasks = [state["task_package"]]
        elif isinstance(state.get("task_packages"), list):
            tasks = list(state["task_packages"])
        # raw_retrieval_results = None kích hoạt reducer xóa sạch kết quả của lượt hỏi trước (cùng thread_id)
        return {
            "task_packages": tasks,
            "task_package": None,
            "raw_retrieval_results": None,
            "node3_meta": {"started_at": started_at},
        }

    def _fan_out_tasks(state: Node3State):
        """Rẽ nhánh Send(): mỗi câu Qi chạy 1 nhánh 3b_retrieveSingleTask hoàn toàn riêng."""
        # Toán tử 'or []' coi None là danh sách rỗng
        tasks = state.get("task_packages") or []
        if not tasks:
            return "3c_finalizeRetrievals"
        # List comprehension tạo đúng 1 Send() cho mỗi câu hỏi độc lập trong List
        return [Send("3b_retrieveSingleTask", {"task_package": pkg}) for pkg in tasks]

    def _retrieve_single_node(payload: dict[str, Any]) -> dict[str, Any]:
        """Bước 3b: Truy xuất RRF (5 Parent) + Cosine BGE-M3 (+2 Parent) cho đúng 1 câu Qi."""
        # Truyền thẳng qdrant_client (None -> truy_van_mot_task tự tạo và tự đóng kết nối sau khi xong)
        kq = truy_van_mot_task(payload["task_package"], cfg=load_config(), qdrant_client=qdrant_client, embed_fn=embed_fn)
        return {"raw_retrieval_results": [kq]}

    def _finalize_node(state: Node3State) -> dict[str, Any]:
        """Bước 3c: Sắp xếp tất định theo (order, task_id), tổng hợp node3_meta và xóa sạch task lượt cũ."""
        cfg = load_config()
        # Toán tử 'or {}' phòng trường hợp node3_meta chưa khởi tạo
        prev_meta = dict(state.get("node3_meta") or {})
        started_at = float(prev_meta.get("started_at") or time.perf_counter())
        # Toán tử 'or []' phòng trường hợp raw_retrieval_results là None
        sorted_results = list(state.get("raw_retrieval_results") or [])
        # lambda sắp xếp danh sách kết quả tất định theo cặp (order, task_id)
        sorted_results.sort(
            key=lambda muc: (parse_int_safe(muc.get("order"), default=0), str(muc.get("task_id") or ""))
        )
        # Reset task_packages=[] và task_package=None để tuyệt đối không dính dữ liệu lượt cũ trên Checkpointer
        return {
            "task_packages": [],
            "task_package": None,
            "task_retrieval_results": sorted_results,
            "node3_meta": _tong_hop_meta_node3(sorted_results, cfg, started_at),
        }

    workflow = StateGraph(Node3State)
    workflow.add_node("3a_prepareTasks", _prepare_node)
    workflow.add_node("3b_retrieveSingleTask", _retrieve_single_node)
    workflow.add_node("3c_finalizeRetrievals", _finalize_node)

    workflow.add_edge(START, "3a_prepareTasks")
    workflow.add_conditional_edges(
        "3a_prepareTasks",
        _fan_out_tasks,
        ["3b_retrieveSingleTask", "3c_finalizeRetrievals"],
    )
    workflow.add_edge("3b_retrieveSingleTask", "3c_finalizeRetrievals")
    workflow.add_edge("3c_finalizeRetrievals", END)

    # Toán tử if/else rút gọn: gắn checkpointer nếu caller truyền vào
    return workflow.compile(checkpointer=checkpointer) if checkpointer is not None else workflow.compile()
