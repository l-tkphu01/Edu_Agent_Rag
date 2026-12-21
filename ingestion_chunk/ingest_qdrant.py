"""Kịch bản tổng điều phối Chunking -> Embedding (OpenRouter baai/bge-m3 + BM25) -> Nạp Qdrant.

Các chế độ chạy hỗ trợ:
1. `--dry-run`              : Đồng bộ public/laws/ + tách 77 văn bản + kiểm định 100% schema 13/5 field (không cần Docker/API).
2. `--verify-pdf-sample N`  : Kiểm thử định vị trang & tọa độ highlight trực tiếp trên N đoạn luật thật trong PDF gốc.
3. `--test-embedding-live`  : Gọi thử 1 batch nhỏ (2 chunk thật) lên OpenRouter `baai/bge-m3` xác nhận đúng 1024 chiều.
4. `--embed-and-upsert`     : Tạo collection `edu_law_bge_m3` (Dense 1024d COSINE + Sparse BM25 IDF + đủ Payload Index),
                              nhúng toàn bộ (có cache theo SHA-256 chống tốn lại token) và nạp vào Qdrant.
                              Hỗ trợ `--limit N` để nạp thử N điểm đầu tiên và `--recreate` để tạo mới từ đầu.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

import requests
import yaml

# Thêm thư mục hiện tại vào sys.path để chạy trực tiếp bằng `python ingestion_chunk/ingest_qdrant.py`
_CURRENT_DIR = Path(__file__).resolve().parent
if str(_CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(_CURRENT_DIR))

from bm25_vietnamese import ma_hoa_bm25_sparse, tao_chuoi_dau_vao_vector
from legal_chunker import (
    chay_chunking_toan_bo_kho,
    kiem_tra_hop_dong_metadata,
    tao_uuid5_tu_chunk_id,
)
from sync_public_sources import dong_bo_thu_muc_public


def nap_bien_moi_truong_tu_env(tep_env: Path) -> None:
    """Đọc tệp .env ở gốc dự án vào os.environ nếu khóa chưa có sẵn (KHÔNG bao giờ in giá trị key)."""
    if not tep_env.exists():
        return

    for dong in tep_env.read_text(encoding="utf-8", errors="replace").splitlines():
        dong_sach = dong.strip()
        # Bỏ qua dòng trống và dòng chú thích bắt đầu bằng dấu #
        if not dong_sach or dong_sach.startswith("#") or "=" not in dong_sach:
            continue
        khoa, gia_tri = dong_sach.split("=", 1)
        khoa = khoa.strip()
        gia_tri = gia_tri.strip().strip('"').strip("'")
        if khoa and khoa not in os.environ:
            os.environ[khoa] = gia_tri


def doc_cache_embedding(tep_cache: Path) -> dict[str, list[float]]:
    """Đọc bộ nhớ đệm vector đã nhúng theo khóa sha256(vector_input_text) để tránh gọi lại tốn token."""
    cache: dict[str, list[float]] = {}
    if not tep_cache.exists():
        return cache

    # Đọc chế độ nhị phân "rb" để tránh lỗi Errno 22 trên Windows khi tệp cache JSONL vượt quá vài trăm MB
    with tep_cache.open("rb", buffering=1024 * 1024) as f:
        for dong_byte in f:
            if not dong_byte.strip():
                continue
            try:
                ban_ghi = json.loads(dong_byte.decode("utf-8"))
                cache[ban_ghi["key"]] = ban_ghi["vector"]
            except Exception:
                # Nếu gặp dòng hỏng do lần chạy trước bị ngắt đột ngột thì bỏ qua dòng đó
                continue
    return cache


def ghi_bo_sung_cache_embedding(tep_cache: Path, cac_muc_moi: list[tuple[str, list[float]]]) -> None:
    """Ghi nối tiếp các vector vừa nhúng xuống tệp JSONL cache để có thể resume ngay lập tức."""
    if not cac_muc_moi:
        return
    tep_cache.parent.mkdir(parents=True, exist_ok=True)
    with tep_cache.open("a", encoding="utf-8") as f:
        for khoa, vector in cac_muc_moi:
            f.write(json.dumps({"key": khoa, "vector": vector}) + "\n")


def goi_openrouter_embedding_batch(
    danh_sach_van_ban: list[str],
    cau_hinh_emb: dict[str, Any],
    api_key: str,
) -> list[list[float]]:
    """Gọi OpenRouter Embeddings API (`baai/bge-m3`) cho 1 batch văn bản và kiểm tra đủ 1024 chiều hữu hạn."""
    url = str(cau_hinh_emb["api_address"])
    model_name = str(cau_hinh_emb["model_name"])
    so_chieu_ky_vong = int(cau_hinh_emb["dimensions"])
    # Giữ kiểu float cho timeout để không làm tròn <1s (VD: 0.5s) thành 0
    timeout_sec = float(cau_hinh_emb["timeout_sec"])
    # Chặn timeout <= 0 trước khi gọi requests.post
    if timeout_sec <= 0.0:
        raise ValueError(f"timeout_sec phải lớn hơn 0, nhận được: {timeout_sec}")
    max_retries = int(cau_hinh_emb["max_retries"])
    backoff_sec = float(cau_hinh_emb["retry_backoff_sec"])

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://edu-agent-rag.local",
        "X-Title": "Edu_Agent_Rag Chunk Ingestion",
    }
    payload = {
        "model": model_name,
        "input": danh_sach_van_ban,
    }

    loi_cuoi: Exception | None = None
    # Lặp tối đa (max_retries + 1) lần đối với lỗi tạm thời (mạng, timeout, HTTP 429, HTTP >= 500)
    for lan_thu in range(1, max_retries + 2):
        # Thực thi gọi HTTP và phân loại rõ lỗi client vĩnh viễn với lỗi mạng/server tạm thời
        try:
            phan_hoi = requests.post(url, headers=headers, json=payload, timeout=timeout_sec)
            ma_http = int(phan_hoi.status_code)
            # Kiểm tra mã trạng thái HTTP khác 200
            if ma_http != 200:
                # Cú pháp [:300] cắt gọn nội dung phản hồi lỗi tránh log quá dài
                thong_bao = f"OpenRouter Embeddings lỗi HTTP {ma_http}: {phan_hoi.text[:300]}"
                # Không retry trên lỗi client vĩnh viễn (400/401/403/404...); chỉ retry 429 và >= 500
                if ma_http != 429 and ma_http < 500:
                    raise RuntimeError(thong_bao)
                raise ConnectionError(thong_bao)

            du_lieu = phan_hoi.json()
            # Toán tử 'or []' phòng trường hợp trường data bị thiếu hoặc None
            danh_sach_data = du_lieu.get("data") or []
            # Đối chiếu số lượng vector trả về với số văn bản gửi lên
            if len(danh_sach_data) != len(danh_sach_van_ban):
                raise ValueError(
                    f"Số vector trả về ({len(danh_sach_data)}) không khớp số văn bản gửi lên ({len(danh_sach_van_ban)})."
                )

            # Sắp xếp đúng theo trường index mà API trả về (lambda x: int(x.get("index", 0)) lấy thứ tự gốc)
            danh_sach_data.sort(key=lambda x: int(x.get("index", 0)))
            cac_vector: list[list[float]] = []
            # Kiểm tra từng vector đạt đủ kích thước chiều và toàn bộ phần tử là số thực hữu hạn
            for muc in danh_sach_data:
                # Toán tử 'or []' phòng trường hợp trường embedding rỗng/None
                vec = muc.get("embedding") or []
                if len(vec) != so_chieu_ky_vong:
                    raise ValueError(
                        f"Số chiều vector thực tế ({len(vec)}) khác chuẩn {so_chieu_ky_vong} của {model_name}!"
                    )
                vec_sach: list[float] = []
                # Duyệt từng tọa độ để chặn bool, kiểu lạ hoặc NaN/inf
                for phan_tu in vec:
                    if isinstance(phan_tu, bool) or not isinstance(phan_tu, (int, float)) or not math.isfinite(phan_tu):
                        raise ValueError(f"Vector trả về từ {model_name} chứa giá trị không hữu hạn: {phan_tu!r}.")
                    vec_sach.append(float(phan_tu))
                cac_vector.append(vec_sach)
            return cac_vector

        except RuntimeError:
            # Lỗi client vĩnh viễn (400/401/403/404...): ném thẳng ra ngoài, tuyệt đối không retry
            raise
        except (requests.RequestException, TimeoutError, ConnectionError, OSError, ValueError) as err:
            loi_cuoi = err
            # Chỉ chờ và thử lại khi vẫn còn lượt retry
            if lan_thu <= max_retries:
                thoi_gian_cho = backoff_sec * lan_thu
                # Cú pháp :.1f làm tròn thời gian chờ backoff đến 1 chữ số thập phân
                print(f"[Cảnh báo] Lần gọi embedding {lan_thu} lỗi ({err}). Thử lại sau {thoi_gian_cho:.1f}s...")
                time.sleep(thoi_gian_cho)

    raise RuntimeError(f"Gọi OpenRouter Embeddings thất bại sau {max_retries + 1} lần thử: {loi_cuoi}")


def khoi_tao_collection_qdrant(
    qdrant_client: Any,
    cau_hinh: dict[str, Any],
    recreate: bool = False,
) -> None:
    """Tạo hoặc kiểm tra collection `edu_law_bge_m3` với Dense COSINE 1024d, BM25 IDF và đủ Payload Index."""
    from qdrant_client import models

    cfg_qdrant = cau_hinh["qdrant"]
    cfg_emb = cau_hinh["embedding"]
    ten_collection = str(cfg_qdrant["collection_name"])
    ten_dense = str(cfg_qdrant["dense_vector_name"])
    ten_sparse = str(cfg_qdrant["sparse_vector_name"])
    so_chieu = int(cfg_emb["dimensions"])

    da_ton_tai = qdrant_client.collection_exists(ten_collection)
    if da_ton_tai and recreate:
        print(f"[Qdrant] Xóa collection cũ `{ten_collection}` do bật cờ --recreate...")
        qdrant_client.delete_collection(ten_collection)
        da_ton_tai = False

    if not da_ton_tai:
        print(f"[Qdrant] Tạo mới collection `{ten_collection}` (dense={so_chieu}d COSINE, sparse={ten_sparse} IDF)...")
        qdrant_client.create_collection(
            collection_name=ten_collection,
            vectors_config={
                ten_dense: models.VectorParams(
                    size=so_chieu,
                    distance=models.Distance.COSINE,
                )
            },
            sparse_vectors_config={
                ten_sparse: models.SparseVectorParams(
                    modifier=models.Modifier.IDF,
                )
            },
        )
    else:
        print(f"[Qdrant] Collection `{ten_collection}` đã tồn tại — tiến hành cập nhật / upsert an toàn.")

    # Tạo đủ Payload Index đúng bảng mục 5.2 của đặc tả 2_3_taskOrchestrator_hybridRetrieve.spec.md
    cac_index_can_tao = [
        ("chunk_id", models.PayloadSchemaType.KEYWORD),
        ("parent_chunk_id", models.PayloadSchemaType.KEYWORD),
        ("public_source_path", models.PayloadSchemaType.KEYWORD),
        ("law_clause_title", models.PayloadSchemaType.KEYWORD),
        ("original_law_name", models.PayloadSchemaType.KEYWORD),
        ("status", models.PayloadSchemaType.KEYWORD),
        ("law_references", models.PayloadSchemaType.KEYWORD),
        ("replaced_by_chunk_id", models.PayloadSchemaType.KEYWORD),
        ("content_sha256", models.PayloadSchemaType.KEYWORD),
        ("issue_date", models.PayloadSchemaType.DATETIME),
        ("updated_at", models.PayloadSchemaType.DATETIME),
        ("char_start", models.PayloadSchemaType.INTEGER),
    ]
    for ten_truong, kieu_index in cac_index_can_tao:
        qdrant_client.create_payload_index(
            collection_name=ten_collection,
            field_name=ten_truong,
            field_schema=kieu_index,
        )


def khoi_tao_collection_bieu_mau(
    qdrant_client: Any,
    cau_hinh: dict[str, Any],
    recreate: bool = False,
) -> str:
    """Tạo hoặc kiểm tra collection biểu mẫu riêng `edu_form_templates_bge_m3` (tách biệt hoàn toàn kho luật)."""
    from qdrant_client import models

    cfg_qdrant = cau_hinh["qdrant"]
    cfg_emb = cau_hinh["embedding"]
    # Toán tử 'or' dùng tên collection biểu mẫu mặc định nếu config chưa khai báo
    ten_collection = str(cfg_qdrant.get("form_collection_name") or "edu_form_templates_bge_m3")
    ten_dense = str(cfg_qdrant["dense_vector_name"])
    ten_sparse = str(cfg_qdrant["sparse_vector_name"])
    so_chieu = int(cfg_emb["dimensions"])

    da_ton_tai = qdrant_client.collection_exists(ten_collection)
    if da_ton_tai and recreate:
        print(f"[Qdrant] Xóa collection biểu mẫu cũ `{ten_collection}` do bật cờ --recreate...")
        qdrant_client.delete_collection(ten_collection)
        da_ton_tai = False

    if not da_ton_tai:
        print(f"[Qdrant] Tạo mới collection biểu mẫu `{ten_collection}` (dense={so_chieu}d COSINE, sparse={ten_sparse} IDF)...")
        qdrant_client.create_collection(
            collection_name=ten_collection,
            vectors_config={
                ten_dense: models.VectorParams(
                    size=so_chieu,
                    distance=models.Distance.COSINE,
                )
            },
            sparse_vectors_config={
                ten_sparse: models.SparseVectorParams(
                    modifier=models.Modifier.IDF,
                )
            },
        )
    else:
        print(f"[Qdrant] Collection biểu mẫu `{ten_collection}` đã tồn tại — tiến hành cập nhật / upsert an toàn.")

    cac_index_form = [
        ("chunk_id", models.PayloadSchemaType.KEYWORD),
        ("chunk_kind", models.PayloadSchemaType.KEYWORD),
        ("form_code", models.PayloadSchemaType.KEYWORD),
        ("form_title", models.PayloadSchemaType.KEYWORD),
        ("original_law_name", models.PayloadSchemaType.KEYWORD),
        ("status", models.PayloadSchemaType.KEYWORD),
        ("content_sha256", models.PayloadSchemaType.KEYWORD),
        ("issue_date", models.PayloadSchemaType.DATETIME),
    ]
    for ten_truong, kieu_index in cac_index_form:
        qdrant_client.create_payload_index(
            collection_name=ten_collection,
            field_name=ten_truong,
            field_schema=kieu_index,
        )
    return ten_collection


def chuan_bi_danh_sach_diem_bieu_mau(form_chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chuẩn bị danh sách điểm biểu mẫu kèm chuỗi vector_input sạch (bỏ dấu chấm dài) để nạp collection riêng."""
    from form_extractor import tao_chuoi_dau_vao_vector_form

    danh_sach: list[dict[str, Any]] = []
    for form in form_chunks:
        chuoi_vector = tao_chuoi_dau_vao_vector_form(form)
        danh_sach.append(
            {
                "point_id": tao_uuid5_tu_chunk_id(form["chunk_id"]),
                "chunk_id": form["chunk_id"],
                "vector_input": chuoi_vector,
                "cache_key": hashlib.sha256(chuoi_vector.encode("utf-8")).hexdigest(),
                "payload": form,
            }
        )
    return danh_sach


def chuan_bi_danh_sach_diem_nap(
    parent_chunks: list[dict[str, Any]],
    semantic_chunks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Kết hợp Parent Chunk (13 field) và Semantic Chunk (5 field) kèm chuỗi vector_input chuẩn hóa."""
    ban_do_parent = {p["chunk_id"]: p for p in parent_chunks}  # Dict tra nhanh Parent để lấy ngữ cảnh cho Semantic
    danh_sach_diem: list[dict[str, Any]] = []

    for p in parent_chunks:
        chuoi_vector = tao_chuoi_dau_vao_vector(
            original_law_name=p["original_law_name"],
            law_clause_title=p["law_clause_title"],
            text=p["text"],
        )
        danh_sach_diem.append(
            {
                "point_id": tao_uuid5_tu_chunk_id(p["chunk_id"]),
                "chunk_id": p["chunk_id"],
                "vector_input": chuoi_vector,
                "cache_key": hashlib.sha256(chuoi_vector.encode("utf-8")).hexdigest(),
                "payload": p,
            }
        )

    for s in semantic_chunks:
        parent_goc = ban_do_parent[s["parent_chunk_id"]]
        chuoi_vector = tao_chuoi_dau_vao_vector(
            original_law_name=parent_goc["original_law_name"],
            law_clause_title=parent_goc["law_clause_title"],
            text=s["text"],
        )
        danh_sach_diem.append(
            {
                "point_id": tao_uuid5_tu_chunk_id(s["chunk_id"]),
                "chunk_id": s["chunk_id"],
                "vector_input": chuoi_vector,
                "cache_key": hashlib.sha256(chuoi_vector.encode("utf-8")).hexdigest(),
                "payload": s,
            }
        )

    return danh_sach_diem


def chay_test_embedding_that(
    thu_muc_goc_du_an: Path,
    cau_hinh: dict[str, Any],
    parent_chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Gọi thật OpenRouter `baai/bge-m3` với 2 Parent Chunk mẫu để xác minh API và số chiều 1024."""
    cfg_emb = cau_hinh["embedding"]
    ten_bien_key = str(cfg_emb["api_key_env"])
    api_key = os.getenv(ten_bien_key, "").strip()
    if not api_key:
        raise EnvironmentError(f"Thiếu biến môi trường `{ten_bien_key}` trong .env!")

    # Cú pháp [:2] chỉ lấy 2 chunk đầu tiên để test thật cực nhanh & gần như $0
    hai_mau = parent_chunks[:2]
    cac_chuoi = [
        tao_chuoi_dau_vao_vector(p["original_law_name"], p["law_clause_title"], p["text"])
        for p in hai_mau
    ]

    bat_dau = time.perf_counter()
    cac_vector = goi_openrouter_embedding_batch(cac_chuoi, cfg_emb, api_key)
    thoi_gian_ms = (time.perf_counter() - bat_dau) * 1000.0

    # Tính độ lớn chuẩn Euclid (L2 norm) của vector đầu tiên để kiểm tra vector khác 0
    l2_norm_0 = sum(x * x for x in cac_vector[0]) ** 0.5

    return {
        "status": "PASS",
        "model": cfg_emb["model_name"],
        "tested_chunks": [p["chunk_id"] for p in hai_mau],
        "vector_dimensions": [len(v) for v in cac_vector],
        "first_vector_l2_norm": round(l2_norm_0, 6),
        # Format :.1f làm tròn thời gian phản hồi đến 1 chữ số thập phân
        "elapsed_ms": f"{thoi_gian_ms:.1f}",
    }


def chay_nhung_va_nap_qdrant(
    thu_muc_goc_du_an: Path,
    cau_hinh: dict[str, Any],
    parent_chunks: list[dict[str, Any]],
    semantic_chunks: list[dict[str, Any]],
    form_chunks: list[dict[str, Any]] | None = None,
    limit: int | None = None,
    recreate: bool = False,
) -> dict[str, Any]:
    """Nhúng Dense (`baai/bge-m3`) + Sparse (`bm25`) và upsert tách biệt Luật -> `edu_law_bge_m3` & Biểu mẫu -> `edu_form_templates_bge_m3`."""
    from qdrant_client import QdrantClient, models

    cfg_emb = cau_hinh["embedding"]
    cfg_bm25 = cau_hinh["bm25"]
    cfg_qdrant = cau_hinh["qdrant"]
    duong_dan = cau_hinh["paths"]

    ten_bien_key = str(cfg_emb["api_key_env"])
    api_key = os.getenv(ten_bien_key, "").strip()
    if not api_key:
        raise EnvironmentError(f"Thiếu biến môi trường `{ten_bien_key}` trong .env!")

    qdrant_url = os.getenv(str(cfg_qdrant["url_env"]), str(cfg_qdrant["default_url"])).strip()
    client = QdrantClient(url=qdrant_url, timeout=int(cfg_qdrant["timeout_sec"]))

    # Kiểm tra Qdrant đang bật trước khi tiêu tốn token embedding
    try:
        client.get_collections()
    except Exception as err:
        raise ConnectionError(
            f"Không kết nối được Qdrant tại {qdrant_url}. Hãy bật Docker Desktop và chạy `docker compose up -d qdrant`! Chi tiết: {err}"
        )

    khoi_tao_collection_qdrant(client, cau_hinh, recreate=recreate)

    tat_ca_diem = chuan_bi_danh_sach_diem_nap(parent_chunks, semantic_chunks)
    if limit is not None and limit > 0:
        # Cú pháp [:limit] cắt đúng số lượng điểm cần nạp thử
        tat_ca_diem = tat_ca_diem[:limit]

    tep_cache = thu_muc_goc_du_an / duong_dan["embedding_cache_file"]
    cache_emb = doc_cache_embedding(tep_cache)
    batch_emb = int(cfg_emb["batch_size"])
    batch_upsert = int(cfg_qdrant["upsert_batch_size"])

    # Bước 1: Nhúng các điểm chưa có trong cache local
    cac_diem_can_nhung = [d for d in tat_ca_diem if d["cache_key"] not in cache_emb]
    so_diem_tu_cache = len(tat_ca_diem) - len(cac_diem_can_nhung)
    print(
        f"[Embedding] Tổng điểm: {len(tat_ca_diem)} | Tái dùng cache: {so_diem_tu_cache} | Cần gọi OpenRouter: {len(cac_diem_can_nhung)}"
    )

    for chi_so in range(0, len(cac_diem_can_nhung), batch_emb):
        # Cú pháp [chi_so : chi_so + batch_emb] lấy 1 lô điểm liên tiếp
        lo_diem = cac_diem_can_nhung[chi_so : chi_so + batch_emb]
        lo_van_ban = [d["vector_input"] for d in lo_diem]
        cac_vector = goi_openrouter_embedding_batch(lo_van_ban, cfg_emb, api_key)

        cac_muc_cache_moi: list[tuple[str, list[float]]] = []
        for diem, vec in zip(lo_diem, cac_vector):
            cache_emb[diem["cache_key"]] = vec
            cac_muc_cache_moi.append((diem["cache_key"], vec))

        # Lưu cache ngay sau mỗi batch để nếu bị gián đoạn giữa chừng không bị mất công nhúng
        ghi_bo_sung_cache_embedding(tep_cache, cac_muc_cache_moi)
        da_xong = min(chi_so + len(lo_diem), len(cac_diem_can_nhung))
        print(f"  -> Đã nhúng {da_xong}/{len(cac_diem_can_nhung)} điểm...")

    # Bước 2: Mã hóa BM25 Sparse & upsert theo lô lên Qdrant
    ten_collection = str(cfg_qdrant["collection_name"])
    ten_dense = str(cfg_qdrant["dense_vector_name"])
    ten_sparse = str(cfg_qdrant["sparse_vector_name"])
    k1 = float(cfg_bm25["k1"])
    b_val = float(cfg_bm25["b"])
    avg_dl = float(cfg_bm25["avg_doc_tokens"])
    hash_space = int(cfg_bm25["hash_space"])

    tong_da_upsert = 0
    for chi_so in range(0, len(tat_ca_diem), batch_upsert):
        lo_diem = tat_ca_diem[chi_so : chi_so + batch_upsert]
        cac_point_qdrant: list[Any] = []

        for diem in lo_diem:
            sparse_dict = ma_hoa_bm25_sparse(
                diem["vector_input"],
                is_query=False,
                k1=k1,
                b=b_val,
                avg_doc_tokens=avg_dl,
                hash_space=hash_space,
            )
            cac_point_qdrant.append(
                models.PointStruct(
                    id=diem["point_id"],
                    vector={
                        ten_dense: cache_emb[diem["cache_key"]],
                        ten_sparse: models.SparseVector(
                            indices=sparse_dict["indices"],
                            values=sparse_dict["values"],
                        ),
                    },
                    payload=diem["payload"],
                )
            )

        client.upsert(collection_name=ten_collection, points=cac_point_qdrant, wait=True)
        tong_da_upsert += len(cac_point_qdrant)
        print(f"[Qdrant] Đã upsert {tong_da_upsert}/{len(tat_ca_diem)} điểm vào `{ten_collection}`...")

    thong_tin_col = client.get_collection(ten_collection)

    # Bước 3: Nạp tách biệt toàn bộ Biểu mẫu / Mẫu đơn vào collection riêng `edu_form_templates_bge_m3`
    ten_col_form = khoi_tao_collection_bieu_mau(client, cau_hinh, recreate=recreate)
    tong_form_upsert = 0
    form_newly_embedded = 0
    form_reused_cache = 0
    cac_form = list(form_chunks or [])
    if cac_form:
        tat_ca_diem_form = chuan_bi_danh_sach_diem_bieu_mau(cac_form)
        if limit is not None and limit > 0:
            tat_ca_diem_form = tat_ca_diem_form[:limit]  # Cắt giới hạn khi chạy thử --limit

        cac_form_can_nhung = [d for d in tat_ca_diem_form if d["cache_key"] not in cache_emb]
        form_reused_cache = len(tat_ca_diem_form) - len(cac_form_can_nhung)
        form_newly_embedded = len(cac_form_can_nhung)
        print(
            f"[Form Embedding] Tổng biểu mẫu: {len(tat_ca_diem_form)} | Tái dùng cache: {form_reused_cache} | Cần gọi OpenRouter: {form_newly_embedded}"
        )

        for chi_so in range(0, len(cac_form_can_nhung), batch_emb):
            lo_diem = cac_form_can_nhung[chi_so : chi_so + batch_emb]
            lo_van_ban = [d["vector_input"] for d in lo_diem]
            cac_vector = goi_openrouter_embedding_batch(lo_van_ban, cfg_emb, api_key)
            cac_muc_cache_moi = []
            for diem, vec in zip(lo_diem, cac_vector):
                cache_emb[diem["cache_key"]] = vec
                cac_muc_cache_moi.append((diem["cache_key"], vec))
            ghi_bo_sung_cache_embedding(tep_cache, cac_muc_cache_moi)

        for chi_so in range(0, len(tat_ca_diem_form), batch_upsert):
            lo_diem = tat_ca_diem_form[chi_so : chi_so + batch_upsert]
            cac_point_form: list[Any] = []
            for diem in lo_diem:
                sparse_dict = ma_hoa_bm25_sparse(
                    diem["vector_input"],
                    is_query=False,
                    k1=k1,
                    b=b_val,
                    avg_doc_tokens=avg_dl,
                    hash_space=hash_space,
                )
                cac_point_form.append(
                    models.PointStruct(
                        id=diem["point_id"],
                        vector={
                            ten_dense: cache_emb[diem["cache_key"]],
                            ten_sparse: models.SparseVector(
                                indices=sparse_dict["indices"],
                                values=sparse_dict["values"],
                            ),
                        },
                        payload=diem["payload"],
                    )
                )
            client.upsert(collection_name=ten_col_form, points=cac_point_form, wait=True)
            tong_form_upsert += len(cac_point_form)
            print(f"[Qdrant Form] Đã upsert {tong_form_upsert}/{len(tat_ca_diem_form)} biểu mẫu vào `{ten_col_form}`...")

    thong_tin_col_form = client.get_collection(ten_col_form)
    return {
        "status": "OK",
        "qdrant_url": qdrant_url,
        "collection_name": ten_collection,
        "upserted_points": tong_da_upsert,
        "reused_cached_embeddings": so_diem_tu_cache,
        "newly_embedded": len(cac_diem_can_nhung),
        "collection_points_count": thong_tin_col.points_count,
        "form_collection_name": ten_col_form,
        "upserted_form_points": tong_form_upsert,
        "form_reused_cached_embeddings": form_reused_cache,
        "form_newly_embedded": form_newly_embedded,
        "form_collection_points_count": thong_tin_col_form.points_count,
    }


def main() -> None:
    """Điểm vào CLI của kịch bản chunking và nạp Qdrant."""
    bo_phan_tich = argparse.ArgumentParser(
        description="Pipeline Chunking (Hierarchical Parent + Semantic) & Nạp Qdrant Edu_Agent_Rag"
    )
    bo_phan_tich.add_argument("--sync-only", action="store_true", help="Chỉ đồng bộ file gốc sang public/laws/")
    bo_phan_tich.add_argument("--dry-run", action="store_true", help="Chạy sync + tách chunk + kiểm định schema 13/5 field")
    bo_phan_tich.add_argument("--verify-pdf-sample", type=int, default=0, help="Kiểm thử định vị PDF gốc trên N chunk thật")
    bo_phan_tich.add_argument("--test-embedding-live", action="store_true", help="Test thật 2 chunk lên OpenRouter baai/bge-m3")
    bo_phan_tich.add_argument("--embed-and-upsert", action="store_true", help="Nhúng bge-m3 + BM25 và nạp vào Qdrant")
    bo_phan_tich.add_argument("--offline-semantic", action="store_true", help="Dùng chế độ cắt Semantic offline không gọi API bge-m3")
    bo_phan_tich.add_argument("--limit", type=int, default=None, help="Giới hạn số điểm nạp thử khi dùng --embed-and-upsert")
    bo_phan_tich.add_argument("--recreate", action="store_true", help="Xóa và tạo lại collection Qdrant trước khi nạp")
    tham_so = bo_phan_tich.parse_args()

    goc_du_an = Path(__file__).resolve().parent.parent
    tep_config = goc_du_an / "ingestion_chunk" / "config.yaml"
    nap_bien_moi_truong_tu_env(goc_du_an / ".env")
    cau_hinh = yaml.safe_load(tep_config.read_text(encoding="utf-8"))

    # Mặc định nếu không truyền cờ nào thì chạy --dry-run cho an toàn (tránh vô tình gọi API tốn tiền)
    chua_chon_co = not any(
        [
            tham_so.sync_only,
            tham_so.dry_run,
            tham_so.verify_pdf_sample > 0,
            tham_so.test_embedding_live,
            tham_so.embed_and_upsert,
        ]
    )
    if chua_chon_co:
        tham_so.dry_run = True

    # Bước 1: Luôn đảm bảo public/laws/ đã đồng bộ đầy đủ
    manifest = dong_bo_thu_muc_public(goc_du_an, tep_config)
    if tham_so.sync_only:
        print(json.dumps({"step": "sync_public_sources", "total_documents": manifest["total_documents"]}, ensure_ascii=False, indent=2))
        return

    # Bước 2: Chạy tách chunk toàn bộ 77 văn bản và kiểm định 100% schema
    ket_qua_chunk = chay_chunking_toan_bo_kho(
        goc_du_an,
        tep_config,
        xuat_jsonl=True,
        offline_semantic=tham_so.offline_semantic,
    )
    parent_chunks = ket_qua_chunk["parent_chunks"]
    semantic_chunks = ket_qua_chunk["semantic_chunks"]
    form_chunks = ket_qua_chunk.get("form_chunks") or []
    kiem_tra_hop_dong_metadata(parent_chunks, semantic_chunks)

    tom_tat: dict[str, Any] = {
        "public_sync": {
            "total_documents": manifest["total_documents"],
            "source_ext_counts": manifest["source_ext_counts"],
        },
        "chunking": ket_qua_chunk["report"],
    }

    # Bước 3: Kiểm thử định vị PDF gốc nếu được yêu cầu (import trễ để nhẹ RAM trong Docker server)
    if tham_so.verify_pdf_sample > 0:
        from pdf_locator import chay_kiem_thu_mau

        tom_tat["pdf_locator_verification"] = chay_kiem_thu_mau(goc_du_an, so_luong_mau=tham_so.verify_pdf_sample)

    # Bước 4: Kiểm thử gọi thật OpenRouter baai/bge-m3 (2 chunk mẫu)
    if tham_so.test_embedding_live:
        tom_tat["live_embedding_test"] = chay_test_embedding_that(goc_du_an, cau_hinh, parent_chunks)

    # Bước 5: Nhúng toàn bộ (có cache) và nạp tách biệt Luật + Biểu mẫu vào Qdrant
    if tham_so.embed_and_upsert:
        tom_tat["qdrant_ingestion"] = chay_nhung_va_nap_qdrant(
            thu_muc_goc_du_an=goc_du_an,
            cau_hinh=cau_hinh,
            parent_chunks=parent_chunks,
            semantic_chunks=semantic_chunks,
            form_chunks=form_chunks,
            limit=tham_so.limit,
            recreate=tham_so.recreate,
        )

    print(json.dumps(tom_tat, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
