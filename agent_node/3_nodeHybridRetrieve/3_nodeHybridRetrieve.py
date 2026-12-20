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

# Bổ sung thư mục ingestion_chunk vào sys.path để tái sử dụng nguyên bản tokenizer BM25, UUIDv5 và Cosine
if str(INGESTION_DIR) not in sys.path:
    sys.path.insert(0, str(INGESTION_DIR))

from bm25_vietnamese import ma_hoa_bm25_sparse
from ingest_qdrant import goi_openrouter_embedding_batch, tao_chuoi_dau_vao_vector
from legal_chunker import tao_uuid5_tu_chunk_id, tinh_cosine, tinh_sha256_van_ban

# Bộ đệm RAM thread-safe (LRU có giới hạn) cho vector BGE-M3 theo khóa sha256(van_ban)
# OrderedDict giữ thứ tự dùng gần nhất để loại bỏ mục cũ nhất khi vượt trần, tránh rò rỉ RAM khi server chạy lâu
_EMBEDDING_BUFFER_LOCK = threading.Lock()
_EMBEDDING_BUFFER: "OrderedDict[str, list[float]]" = OrderedDict()

# Biểu thức chính quy phát hiện câu hỏi nhắc đích danh số hiệu văn bản hoặc Điều/Khoản
_MA_VAN_BAN_RE = re.compile(r"\b\d+/\d{4}/[A-Za-zÀ-ỹĐđ\-]+\b")
_DIEU_KHOAN_RE = re.compile(r"\b(?:điều|khoản|điểm|mục|chương)\s+\d+[a-zA-Z]?\b", flags=re.IGNORECASE)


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
    task_package: dict[str, Any]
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


def _kiem_tra_url_an_toan(url: str, ten_truong: str) -> str:
    """Chặn URL không an toàn theo RULES.md (chỉ nhận https://, http://localhost, http://127.0.0.1, http://qdrant)."""
    chuoi_url = str(url or "").strip()
    tien_to_hop_le = ("https://", "http://localhost", "http://127.0.0.1", "http://qdrant:")
    if not chuoi_url.startswith(tien_to_hop_le):
        raise ValueError(f"{ten_truong} không hợp lệ hoặc không an toàn: {chuoi_url}")
    return chuoi_url


def _tao_qdrant_client(qdrant_cfg: dict[str, Any]):
    """Khởi tạo QdrantClient trỏ tới Docker Qdrant theo biến môi trường QDRANT_URL hoặc default_url."""
    from qdrant_client import QdrantClient

    url_env = str(qdrant_cfg.get("url_env") or "QDRANT_URL")
    # Toán tử 'or' ưu tiên biến môi trường QDRANT_URL, nếu rỗng thì lấy default_url trong YAML
    raw_url = (os.getenv(url_env) or qdrant_cfg.get("default_url") or "http://127.0.0.1:6333").strip()
    qdrant_url = _kiem_tra_url_an_toan(raw_url, "qdrant_url")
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


def lay_vector_bge_m3_co_dem(
    danh_sach_van_ban: list[str],
    emb_cfg: dict[str, Any],
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> tuple[list[list[float]], dict[str, int]]:
    """Lớp đệm BGE-M3: tái dùng vector đã nhúng theo sha256(text), chỉ gọi API cho văn bản chưa có."""
    if not danh_sach_van_ban:
        return ([], {"cache_hits": 0, "api_embedded": 0})

    use_cache = bool(emb_cfg.get("enable_buffer_cache", True))
    max_items = max(1, int(emb_cfg.get("buffer_cache_max_items", 2048)))
    expected_dim = int(emb_cfg.get("dimensions", 1024))
    ket_qua: list[list[float] | None] = [None] * len(danh_sach_van_ban)
    can_nhung_text: list[str] = []
    can_nhung_sha: list[str] = []
    sha_to_positions: dict[str, list[int]] = {}
    cache_hits = 0

    with _EMBEDDING_BUFFER_LOCK:
        for idx, van_ban in enumerate(danh_sach_van_ban):
            sha = tinh_sha256_van_ban(van_ban)
            if use_cache and sha in _EMBEDDING_BUFFER:
                # Đánh dấu mục vừa dùng lên cuối hàng đợi LRU để không bị loại bỏ sớm
                _EMBEDDING_BUFFER.move_to_end(sha)
                ket_qua[idx] = _EMBEDDING_BUFFER[sha]
                cache_hits += 1
                continue
            if sha in sha_to_positions:
                sha_to_positions[sha].append(idx)
                continue
            sha_to_positions[sha] = [idx]
            can_nhung_text.append(van_ban)
            can_nhung_sha.append(sha)

    api_embedded = len(can_nhung_text)
    if can_nhung_text:
        if embed_fn is not None:
            cac_vec_moi = embed_fn(can_nhung_text, emb_cfg)
        else:
            _kiem_tra_url_an_toan(str(emb_cfg.get("api_address") or ""), "embedding.api_address")
            # Toán tử 'or ""' tránh lỗi khi biến môi trường API key chưa được set
            api_key = (os.getenv(str(emb_cfg.get("api_key_env") or "OPENROUTER_API_KEY")) or "").strip()
            if not api_key:
                raise RuntimeError(f"Thiếu biến môi trường {emb_cfg.get('api_key_env')}.")
            cac_vec_moi = goi_openrouter_embedding_batch(can_nhung_text, emb_cfg, api_key=api_key)

        if len(cac_vec_moi) != len(can_nhung_text):
            raise ValueError("Số vector embedding trả về không khớp số văn bản cần nhúng.")

        with _EMBEDDING_BUFFER_LOCK:
            for sha, vec in zip(can_nhung_sha, cac_vec_moi):
                if len(vec) != expected_dim:
                    raise ValueError(f"Vector trả về có {len(vec)} chiều, khác chuẩn {expected_dim} của BGE-M3.")
                if use_cache:
                    _EMBEDDING_BUFFER[sha] = vec
                    _EMBEDDING_BUFFER.move_to_end(sha)
                    # Loại bỏ mục ít dùng nhất (đầu hàng đợi) khi vượt trần buffer_cache_max_items
                    while len(_EMBEDDING_BUFFER) > max_items:
                        _EMBEDDING_BUFFER.popitem(last=False)
                for pos in sha_to_positions[sha]:
                    ket_qua[pos] = vec

    # Kiểm tra an toàn toàn bộ vị trí đều đã có vector hợp lệ
    vec_day_du: list[list[float]] = []
    for vec in ket_qua:
        if vec is None:
            raise RuntimeError("Lỗi nội bộ: thiếu vector sau khi truy xuất lớp đệm BGE-M3.")
        vec_day_du.append(vec)
    return (vec_day_du, {"cache_hits": cache_hits, "api_embedded": api_embedded})


def _trich_vector_dense(point: Any, dense_name: str) -> list[float] | None:
    """Lấy vector dense 1024d từ Record/ScoredPoint của Qdrant (nếu đã yêu cầu with_vectors)."""
    raw_vec = getattr(point, "vector", None)
    if isinstance(raw_vec, dict):
        vec = raw_vec.get(dense_name)
        if isinstance(vec, list):
            return vec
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
        ket = (dict(diem.payload or {}), _trich_vector_dense(diem, dense_name))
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
        curr_vec = hit_vector
        # Nếu ứng viên Parent chưa kèm vector dense (khi query_points không trả vector) thì nạp O(1)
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
    """Kiểm tra câu hỏi gốc có gọi đích danh số hiệu văn bản hoặc Điều/Khoản hay không."""
    return bool(_MA_VAN_BAN_RE.search(van_ban) or _DIEU_KHOAN_RE.search(van_ban))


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
    """Tính lại Cosine BGE-M3 chính xác giữa vec(q_main) và vector dense của Parent Chunk."""
    dem_stats = {"cache_hits": 0, "api_embedded": 0}
    if parent_vec is None:
        # Dự phòng nếu bản ghi trên Qdrant thiếu dense vector: nhúng lại đúng định dạng đầu vào lúc ingest
        noi_dung = tao_chuoi_dau_vao_vector(
            str(parent_payload.get("original_law_name") or ""),
            str(parent_payload.get("law_clause_title") or ""),
            str(parent_payload.get("text") or ""),
        )
        vecs, dem_stats = lay_vector_bge_m3_co_dem([noi_dung], emb_cfg, embed_fn=embed_fn)
        parent_vec = vecs[0]
    diem = tinh_cosine(vec_q_main, parent_vec)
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
) -> dict[str, Any]:
    """Đóng gói chuẩn 1 Parent Chunk trả ra (giữ nguyên vẹn payload 13 field gốc)."""
    return {
        "chunk_id": str(parent_payload.get("chunk_id") or ""),
        "source_stage": source_stage,
        "rank": rank,
        # Toán tử if/else rút gọn: làm tròn rrf_score nếu có, ngược lại giữ None
        "rrf_score": float(f"{rrf_score:.6f}") if rrf_score is not None else None,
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
    max_ref_hops = int(f_cfg.get("max_ref_hops", 3))
    target_rrf = int(f_cfg.get("rrf_output_parent_chunks", 5))
    widths = list(f_cfg.get("rrf_prefetch_widths") or [5, 12, 25])

    # Giữ độ rộng đầu tiên tối thiểu theo cấu hình dense_limit_per_query / bm25_limit_per_query
    if not widths:
        widths = [max(int(f_cfg.get("dense_limit_per_query", 5)), int(f_cfg.get("bm25_limit_per_query", 5)))]

    best_map: dict[str, tuple[float, dict[str, Any], list[float] | None, str, str | None]] = {}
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
        temp_map: dict[str, tuple[float, dict[str, Any], list[float] | None, str, str | None]] = {}
        seen_cids: set[str] = set()
        for pt in res_rrf.points:
            resolved = _chuyen_payload_ve_chunk_parent(
                client=client,
                collection_name=collection,
                dense_name=dense_name,
                hit_payload=dict(pt.payload or {}),
                hit_vector=_trich_vector_dense(pt, dense_name),
                exclude_status=exclude_status,
                max_ref_hops=max_ref_hops,
                cache_points=cache_points,
            )
            if resolved is None:
                continue
            p_payload, p_vec, matched_id, replaced_from = resolved
            p_cid = str(p_payload.get("chunk_id") or "")
            p_sha = str(p_payload.get("content_sha256") or tinh_sha256_van_ban(str(p_payload.get("text") or "")))
            score = float(getattr(pt, "score", 0.0) or 0.0)
            # Bỏ qua nếu Parent đã tồn tại với điểm RRF cao hơn
            if p_sha in temp_map:
                if score > temp_map[p_sha][0]:
                    temp_map[p_sha] = (score, p_payload, p_vec, matched_id, replaced_from)
                continue
            if p_cid in seen_cids:
                continue
            seen_cids.add(p_cid)
            temp_map[p_sha] = (score, p_payload, p_vec, matched_id, replaced_from)

        best_map = temp_map
        if len(best_map) >= target_rrf:
            break

    # Sắp xếp giảm dần theo điểm RRF (lambda lấy phần tử điểm ở vị trí 0 của tuple)
    da_sap_xep = sorted(best_map.values(), key=lambda x: x[0], reverse=True)
    # Cú pháp [:target_rrf] giữ đúng top target_rrf (5) Parent duy nhất có điểm RRF cao nhất
    chon_rrf = da_sap_xep[:target_rrf]

    # Chốt an toàn số hiệu: nếu q_main gọi đích danh Điều/số hiệu thì bảo đảm BM25 rank 1 nằm trong top 5
    citation_pinned = False
    if int(f_cfg.get("keep_exact_citation_bm25_top", 1)) > 0 and _co_so_hieu_dich_danh(q_main) and sparse_q_main.indices:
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
                hit_vector=_trich_vector_dense(pt1, dense_name),
                exclude_status=exclude_status,
                max_ref_hops=max_ref_hops,
                cache_points=cache_points,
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
                    bm_score = float(getattr(pt1, "score", 0.0) or 0.0)
                    muc_moi = (bm_score, p1_payload, p1_vec, m1_id, r1_from)
                    if len(chon_rrf) >= target_rrf:
                        # Thay thế phần tử thứ 5 (vị trí cuối) bằng chunk khớp chính xác số hiệu BM25 rank 1
                        chon_rrf[-1] = muc_moi
                    else:
                        chon_rrf.append(muc_moi)
                    citation_pinned = True

    # Tính lại Cosine BGE-M3 so với q_main cho cả 5 Parent RRF để minh bạch điểm so sánh
    ket_qua_rrf: list[dict[str, Any]] = []
    tong_dem = {"cache_hits": 0, "api_embedded": 0}
    for idx, (rrf_sc, p_payload, p_vec, m_id, r_from) in enumerate(chon_rrf, start=1):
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
                hit_vector=_trich_vector_dense(pt, dense_name),
                exclude_status=exclude_status,
                max_ref_hops=max_ref_hops,
                cache_points=cache_points,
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


def truy_van_mot_task(
    task_package: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    qdrant_client: Any = None,
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> dict[str, Any]:
    """Chạy truy xuất lai + lớp đệm Cosine BGE-M3 ĐỘC LẬP cho đúng 1 câu hỏi từ List (Node 2)."""
    start = time.perf_counter()
    if cfg is None:
        cfg = load_config()

    task_id = str(task_package.get("task_id") or "t1")
    order = int(task_package.get("order") or 1)
    q_main = str(task_package.get("q_main") or "").strip()
    q_policy_goc = str(task_package.get("q_policy") or "").strip()
    task_status = str(task_package.get("status") or "ok")
    # Toán tử 'or' dùng lại q_main làm truy vấn phụ khi Node 2 không tạo được q_policy
    q_policy = q_policy_goc or q_main
    skip_statuses = set(cfg["fusion"].get("skip_task_statuses") or ["invalid_query"])

    # Chỉ bỏ qua khi task bị Node 2 chặn bảo mật (invalid_query) hoặc không có câu hỏi gốc.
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

    tu_tao_client = qdrant_client is None
    client = None
    try:
        emb_cfg = cfg["embedding"]
        q_cfg = cfg["qdrant"]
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
        target_rrf = int(cfg["fusion"].get("rrf_output_parent_chunks", 5))
        target_extra = int(cfg["fusion"].get("cosine_extra_parent_chunks", 2))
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
    """Tổng hợp thống kê toàn bộ các nhánh truy xuất của Node 3."""
    ok_count = 0
    partial_count = 0
    skipped_count = 0
    error_count = 0
    low_relevance_count = 0
    total_parents = 0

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
        if (item.get("meta") or {}).get("low_relevance"):
            low_relevance_count += 1
        total_parents += len(item.get("parent_chunks") or [])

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
    danh_sach_task: list[dict[str, Any]] = []
    if isinstance(state.get("task_packages"), list):
        danh_sach_task = list(state["task_packages"])
    elif isinstance(state.get("task_package"), dict):
        danh_sach_task = [state["task_package"]]

    if not danh_sach_task:
        return {
            "task_retrieval_results": [],
            "node3_meta": _tong_hop_meta_node3([], cfg, start),
        }

    # Toán tử if/else rút gọn: ưu tiên mock client truyền vào, ngược lại tạo 1 QdrantClient dùng chung
    client = qdrant_client if qdrant_client is not None else _tao_qdrant_client(cfg["qdrant"])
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
        if qdrant_client is None:
            client.close()

    # Sắp xếp đúng thứ tự t1..tN (lambda lấy khóa "order")
    ket_qua.sort(key=lambda muc: int(muc.get("order", 0)))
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
        """Bước 3a: Ghi nhận thời điểm bắt đầu và chuẩn hóa danh sách task_packages."""
        started_at = time.perf_counter()
        tasks: list[dict[str, Any]] = []
        if isinstance(state.get("task_packages"), list):
            tasks = list(state["task_packages"])
        elif isinstance(state.get("task_package"), dict):
            tasks = [state["task_package"]]
        # raw_retrieval_results = None kích hoạt reducer xóa sạch kết quả của lượt hỏi trước (cùng thread_id)
        return {"task_packages": tasks, "raw_retrieval_results": None, "node3_meta": {"started_at": started_at}}

    def _fan_out_tasks(state: Node3State):
        """Rẽ nhánh Send(): mỗi câu Qi chạy 1 nhánh 3b_retrieveSingleTask hoàn toàn riêng."""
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
        """Bước 3c: Sắp xếp lại t1..tN và tổng hợp node3_meta sau khi mọi nhánh Send() xong."""
        cfg = load_config()
        prev_meta = dict(state.get("node3_meta") or {})
        started_at = float(prev_meta.get("started_at") or time.perf_counter())
        sorted_results = list(state.get("raw_retrieval_results") or [])
        # lambda sắp xếp danh sách kết quả theo đúng thứ tự order ban đầu
        sorted_results.sort(key=lambda muc: int(muc.get("order", 0)))
        return {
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
