"""Node 3f: 3f_nodeFormRetrieve — truy xuất riêng Biểu mẫu / Mẫu đơn trên collection `edu_form_templates_bge_m3`.

Nguyên tắc kiến trúc:
- HOÀN TOÀN TÁCH BIỆT khỏi collection luật `edu_law_bge_m3`.
- Chỉ xử lý các câu hỏi con có `intent == "form_template"` (tìm/xin/tải/xem mẫu đơn, biểu mẫu).
- Dùng tìm kiếm lai Dense BGE-M3 (tái sử dụng bộ đệm RAM của Node 3 để tránh gọi lặp OpenRouter)
  + Sparse BM25 RRF trên `edu_form_templates_bge_m3` với bộ lọc `status != "expired"`.
- Đọc toàn văn mẫu đơn đã trích xuất (từ payload `text` và dự phòng từ tệp `extracted_form_path`)
  để Node 6 chọn đúng mẫu đơn và trả trọn vẹn nguyên văn mẫu đơn vào khung trích dẫn (`ReferenceDrawer`).
- Nếu collection trống hoặc điểm tương đồng dưới ngưỡng tối thiểu -> gắn `low_relevance = True`
  để Node 6 trả lời trung thực rằng hiện tại chưa tìm được mẫu đơn này.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
import math
import os
import sys
import time
import yaml

NODE_DIR = Path(__file__).resolve().parent
NODE_STEM = NODE_DIR.name  # "3f_nodeFormRetrieve"
PROJECT_ROOT = NODE_DIR.parent.parent
INGESTION_DIR = PROJECT_ROOT / "ingestion_chunk"

for _p in (str(PROJECT_ROOT), str(INGESTION_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent_node.backend_utils import (
    INTENT_FORM_TEMPLATE,
    normalize_vn_text,
    parse_int_safe,
    validate_safe_url,
)
from bm25_vietnamese import ma_hoa_bm25_sparse
from form_extractor import tao_chuoi_dau_vao_vector_form
from legal_chunker import tinh_cosine, tinh_sha256_van_ban


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của Node 3f từ tệp 3f_nodeFormRetrieve.config.yaml."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def _lay_ham_embedding_dung_chung():
    """Tái sử dụng lớp đệm BGE-M3 chung của Node 3 để chia sẻ RAM cache giữa tra cứu luật và tra cứu mẫu đơn."""
    mod3 = sys.modules.get("edu_rag_3_nodeHybridRetrieve")
    if mod3 is not None and hasattr(mod3, "lay_vector_bge_m3_co_dem"):
        return mod3.lay_vector_bge_m3_co_dem
    # Nếu Node 3 chưa nạp trong phiên (VD: chạy độc lập unit test 3f) thì nạp trực tiếp qua pipeline loader
    from agent_node.edu_rag_pipeline import load_node_module

    return load_node_module("3_nodeHybridRetrieve").lay_vector_bge_m3_co_dem


def _tao_qdrant_client(q_cfg: dict[str, Any]):
    """Khởi tạo QdrantClient trỏ tới Docker Qdrant sau khi xác thực URL an toàn."""
    from qdrant_client import QdrantClient

    url_env = str(q_cfg.get("url_env") or "QDRANT_URL")
    raw_url = (os.getenv(url_env) or q_cfg.get("default_url") or "http://127.0.0.1:6333").strip()
    qdrant_url = validate_safe_url(raw_url, allow_qdrant_docker=True, field_name="qdrant_url")
    return QdrantClient(url=qdrant_url, timeout=float(q_cfg.get("timeout_sec", 10)))


def _tao_bo_loc_bieu_mau_con_hieu_luc(exclude_status: str = "expired"):
    """Tạo bộ lọc Qdrant loại bỏ biểu mẫu đã hết hiệu lực (`status == 'expired'`)."""
    from qdrant_client import models

    return models.Filter(
        must_not=[
            models.FieldCondition(
                key="status",
                match=models.MatchValue(value=exclude_status),
            )
        ]
    )


def _trich_vector_dense(point: Any, dense_name: str, expected_dim: int | None = None) -> list[float] | None:
    """Lấy vector dense hợp lệ từ ScoredPoint của Qdrant."""
    raw_vec = getattr(point, "vector", None)
    if not isinstance(raw_vec, dict):
        return None
    vec = raw_vec.get(dense_name)
    if not isinstance(vec, (list, tuple)) or not vec:
        return None
    if expected_dim is not None and len(vec) != expected_dim:
        return None
    out: list[float] = []
    for x in vec:
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)):
            return None
        out.append(float(x))
    return out


def _dam_bao_toan_van_bieu_mau(payload: dict[str, Any]) -> dict[str, Any]:
    """Đảm bảo payload biểu mẫu chứa đầy đủ toàn văn mẫu đơn (dự phòng đọc từ tệp extracted_form_path nếu text trống)."""
    ban_sao = dict(payload)
    if not str(ban_sao.get("text") or "").strip():
        rel_path = str(ban_sao.get("extracted_form_path") or "").strip()
        if rel_path:
            tep_don = (PROJECT_ROOT / rel_path).resolve()
            # Bảo vệ chống path traversal: chỉ đọc tệp nằm bên trong thư mục dự án
            if str(tep_don).startswith(str(PROJECT_ROOT.resolve())) and tep_don.exists():
                noi_dung = tep_don.read_text(encoding="utf-8", errors="replace")
                # Bỏ các dòng comment metadata <!-- ... --> ở đầu tệp trích xuất
                cac_dong = [d for d in noi_dung.splitlines() if not d.strip().startswith("<!--")]
                ban_sao["text"] = "\n".join(cac_dong).strip()
    ban_sao["chunk_kind"] = "form_template"
    return ban_sao


def truy_van_mau_don_mot_task(
    task_package: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    qdrant_client: Any = None,
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> dict[str, Any]:
    """Truy xuất tối đa `top_k_candidates` biểu mẫu từ `edu_form_templates_bge_m3` cho đúng 1 task mẫu đơn."""
    start = time.perf_counter()
    task_id = "t1"
    order = 1
    q_main = ""
    q_policy = ""
    tu_tao_client = False
    client = None

    try:
        if cfg is None:
            cfg = load_config()
        if not isinstance(task_package, dict):
            raise TypeError(f"task_package phải là dict, nhận {type(task_package).__name__}.")

        task_id = str(task_package.get("task_id") or "t1")
        order = parse_int_safe(task_package.get("order"), default=1)
        q_main = normalize_vn_text(task_package.get("q_main")).strip()
        q_policy = normalize_vn_text(task_package.get("q_policy")).strip() or q_main
        task_status = str(task_package.get("status") or "ok").strip()

        r_cfg = cfg.get("retrieval") or {}
        q_cfg = cfg["qdrant"]
        emb_cfg = cfg["embedding"]
        skip_statuses = set(r_cfg.get("skip_task_statuses") or ["invalid_query"])

        if task_status in skip_statuses or not q_main:
            elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
            return {
                "task_id": task_id,
                "order": order,
                "q_main": q_main,
                "q_policy": q_policy,
                "intent": INTENT_FORM_TEMPLATE,
                "route": "form_template",
                "status": "skipped",
                "rrf_parent_chunks": [],
                "cosine_extra_chunks": [],
                "parent_chunks": [],
                "meta": {
                    "route": "form_template",
                    "reason": f"Bỏ qua task mẫu đơn với status='{task_status}'.",
                    "form_candidate_count": 0,
                    "total_parent_count": 0,
                    "max_cosine_q_main": 0.0,
                    "low_relevance": True,
                    "elapsed_ms": elapsed_ms,
                    "error": "",
                },
            }

        collection = str(q_cfg.get("collection_name") or "edu_form_templates_bge_m3")
        dense_name = str(q_cfg.get("dense_vector_name") or "dense")
        sparse_name = str(q_cfg.get("sparse_vector_name") or "bm25")
        exclude_status = str(q_cfg.get("exclude_status") or "expired")
        expected_dim = int(emb_cfg.get("dimensions", 1024))
        top_k = max(1, int(r_cfg.get("top_k_candidates", 5)))
        prefetch_limit = max(top_k * 2, int(r_cfg.get("prefetch_limit", 12)))
        min_cos = float(r_cfg.get("min_cosine_threshold", 0.48))

        tu_tao_client = qdrant_client is None
        client = qdrant_client if qdrant_client is not None else _tao_qdrant_client(q_cfg)

        # Kiểm tra collection biểu mẫu tồn tại trước khi truy vấn (tránh lỗi 404 khi chưa nạp biểu mẫu nào)
        if hasattr(client, "collection_exists") and not client.collection_exists(collection):
            elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
            return {
                "task_id": task_id,
                "order": order,
                "q_main": q_main,
                "q_policy": q_policy,
                "intent": INTENT_FORM_TEMPLATE,
                "route": "form_template",
                "status": "ok",
                "rrf_parent_chunks": [],
                "cosine_extra_chunks": [],
                "parent_chunks": [],
                "meta": {
                    "route": "form_template",
                    "collection_name": collection,
                    "form_candidate_count": 0,
                    "total_parent_count": 0,
                    "max_cosine_q_main": 0.0,
                    "low_relevance": True,
                    "embedding_cache_hits": 0,
                    "embedding_api_calls": 0,
                    "elapsed_ms": elapsed_ms,
                    "error": "",
                },
            }

        from qdrant_client import models

        lay_vec_fn = _lay_ham_embedding_dung_chung()
        vectors, dem_q = lay_vec_fn([q_main, q_policy], emb_cfg, embed_fn=embed_fn)
        vec_q_main, vec_q_policy = vectors[0], vectors[1]

        sparse_main_dict = ma_hoa_bm25_sparse(q_main, is_query=True)
        sparse_q_main = models.SparseVector(indices=sparse_main_dict["indices"], values=sparse_main_dict["values"])
        bo_loc = _tao_bo_loc_bieu_mau_con_hieu_luc(exclude_status)

        prefetch_list = [
            models.Prefetch(query=vec_q_main, using=dense_name, filter=bo_loc, limit=prefetch_limit),
            models.Prefetch(query=vec_q_policy, using=dense_name, filter=bo_loc, limit=prefetch_limit),
        ]
        if sparse_q_main.indices:
            prefetch_list.append(
                models.Prefetch(query=sparse_q_main, using=sparse_name, filter=bo_loc, limit=prefetch_limit)
            )

        res_rrf = client.query_points(
            collection_name=collection,
            prefetch=prefetch_list,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=prefetch_limit * 2,
            with_payload=True,
            with_vectors=[dense_name],
        )

        # Khử trùng lặp theo chunk_id và content_sha256, tính lại Cosine chính xác so với q_main
        seen_cids: set[str] = set()
        seen_shas: set[str] = set()
        ung_vien: list[dict[str, Any]] = []
        dem_extra = {"cache_hits": 0, "api_embedded": 0}

        for pt in res_rrf.points:
            raw_payload = dict(pt.payload or {})
            cid = str(raw_payload.get("chunk_id") or "")
            if not cid or str(raw_payload.get("status") or "") == exclude_status:
                continue
            payload = _dam_bao_toan_van_bieu_mau(raw_payload)
            sha = str(payload.get("content_sha256") or tinh_sha256_van_ban(str(payload.get("text") or "")))
            if cid in seen_cids or sha in seen_shas:
                continue
            seen_cids.add(cid)
            seen_shas.add(sha)

            vec_form = _trich_vector_dense(pt, dense_name, expected_dim=expected_dim)
            if vec_form is None:
                vecs_f, d_f = lay_vec_fn([tao_chuoi_dau_vao_vector_form(payload)], emb_cfg, embed_fn=embed_fn)
                vec_form = vecs_f[0]
                dem_extra["cache_hits"] += d_f["cache_hits"]
                dem_extra["api_embedded"] += d_f["api_embedded"]

            cos_raw = tinh_cosine(vec_q_main, vec_form)
            cos_sc = float(f"{(cos_raw if math.isfinite(cos_raw) else 0.0):.6f}")
            rrf_raw = float(getattr(pt, "score", 0.0) or 0.0)
            rrf_sc = float(f"{(rrf_raw if math.isfinite(rrf_raw) else 0.0):.6f}")

            ung_vien.append(
                {
                    "chunk_id": cid,
                    "source_stage": "form_template",
                    "rank": len(ung_vien) + 1,
                    "rrf_score": rrf_sc,
                    "bm25_score": None,
                    "cosine_score_q_main": cos_sc,
                    "matched_from_chunk_id": cid,
                    "replaced_from_chunk_id": None,
                    "payload": payload,
                }
            )
            if len(ung_vien) >= top_k:
                break

        cac_diem_cos = [float(item["cosine_score_q_main"]) for item in ung_vien]  # Lấy danh sách điểm Cosine
        max_cos = max(cac_diem_cos) if cac_diem_cos else 0.0  # Nếu không có ứng viên thì điểm tối đa = 0.0
        low_rel = (len(ung_vien) == 0) or (max_cos < min_cos)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")

        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_policy,
            "intent": INTENT_FORM_TEMPLATE,
            "route": "form_template",
            "status": "ok",
            "rrf_parent_chunks": ung_vien,
            "cosine_extra_chunks": [],
            "parent_chunks": ung_vien,
            "meta": {
                "route": "form_template",
                "collection_name": collection,
                "form_candidate_count": len(ung_vien),
                "total_parent_count": len(ung_vien),
                "max_cosine_q_main": max_cos,
                "low_relevance": low_rel,
                "embedding_cache_hits": dem_q["cache_hits"] + dem_extra["cache_hits"],
                "embedding_api_calls": dem_q["api_embedded"] + dem_extra["api_embedded"],
                "elapsed_ms": elapsed_ms,
                "error": "",
            },
        }
    except Exception as err:
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_policy,
            "intent": INTENT_FORM_TEMPLATE,
            "route": "form_template",
            "status": "error",
            "rrf_parent_chunks": [],
            "cosine_extra_chunks": [],
            "parent_chunks": [],
            "meta": {
                "route": "form_template",
                "form_candidate_count": 0,
                "total_parent_count": 0,
                "max_cosine_q_main": 0.0,
                "low_relevance": True,
                "elapsed_ms": elapsed_ms,
                "error": str(err),
            },
        }
    finally:
        if tu_tao_client and client is not None:
            client.close()


def run_node(
    state: dict[str, Any],
    qdrant_client: Any = None,
    embed_fn: Callable[[list[str], dict[str, Any]], list[list[float]]] | None = None,
) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph cho Node 3f — chỉ xử lý các task có intent == 'form_template'."""
    start = time.perf_counter()
    cfg = load_config()
    all_tasks = list(state.get("task_packages") or [])
    # List comprehension chỉ chọn các task thuộc nhánh biểu mẫu (tuyệt đối không đụng task luật)
    form_tasks = [pkg for pkg in all_tasks if isinstance(pkg, dict) and pkg.get("intent") == INTENT_FORM_TEMPLATE]

    if not form_tasks:
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "node3f_meta": {
                "status": "skipped_no_form_tasks",
                "task_count": 0,
                "matched_candidate_tasks": 0,
                "not_found_tasks": 0,
                "elapsed_ms": elapsed_ms,
            },
        }

    r_cfg = cfg.get("retrieval") or {}
    skip_statuses = set(r_cfg.get("skip_task_statuses") or ["invalid_query"])
    co_can_truy = any(
        str(pkg.get("status") or "ok") not in skip_statuses and bool(normalize_vn_text(pkg.get("q_main")).strip())
        for pkg in form_tasks
    )
    tu_tao_client = qdrant_client is None and co_can_truy
    client = _tao_qdrant_client(cfg["qdrant"]) if tu_tao_client else qdrant_client
    max_workers = max(1, int(r_cfg.get("max_workers", 5)))
    ket_qua_form: list[dict[str, Any]] = []

    try:
        if len(form_tasks) == 1:
            ket_qua_form.append(truy_van_mau_don_mot_task(form_tasks[0], cfg=cfg, qdrant_client=client, embed_fn=embed_fn))
        else:
            with ThreadPoolExecutor(max_workers=min(max_workers, len(form_tasks))) as pool:
                futures = [
                    pool.submit(truy_van_mau_don_mot_task, pkg, cfg, client, embed_fn)
                    for pkg in form_tasks
                ]
                for fut in futures:
                    ket_qua_form.append(fut.result())
    finally:
        if tu_tao_client and client is not None:
            client.close()

    # Gộp sạch kết quả biểu mẫu với các kết quả luật đã có trong cùng lượt (nếu là câu hỏi hỗn hợp)
    ket_qua_luat_cung_luot = [
        item
        for item in (state.get("task_retrieval_results") or [])
        if isinstance(item, dict) and item.get("intent") != INTENT_FORM_TEMPLATE
    ]
    tong_ket_qua = ket_qua_luat_cung_luot + ket_qua_form
    tong_ket_qua.sort(key=lambda muc: (parse_int_safe(muc.get("order"), default=0), str(muc.get("task_id") or "")))

    matched_tasks = sum(1 for item in ket_qua_form if not (item.get("meta") or {}).get("low_relevance", True))
    not_found_tasks = len(ket_qua_form) - matched_tasks
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")

    return {
        "task_retrieval_results": tong_ket_qua,
        "node3f_meta": {
            "status": "ok",
            "collection_name": str(cfg["qdrant"].get("collection_name") or "edu_form_templates_bge_m3"),
            "task_count": len(ket_qua_form),
            "matched_candidate_tasks": matched_tasks,
            "not_found_tasks": not_found_tasks,
            "elapsed_ms": elapsed_ms,
        },
    }
