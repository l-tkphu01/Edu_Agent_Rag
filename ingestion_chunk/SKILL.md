---
name: edu-law-chunking
description: Bản sao tham chiếu trong dự án của skill toàn cục edu-law-chunking — quy chuẩn tách Hierarchical Parent + Semantic Chunk, trích xuất đúng 13/5 field metadata Qdrant, đồng bộ thư mục public/laws/, định vị trang/tọa độ PDF gốc khi Main LLM trích dẫn và nạp dữ liệu vào Qdrant (baai/bge-m3 + BM25).
---

> **Bản chuẩn toàn cục (Global Skill):** `C:\Users\ASUS\.gemini\config\skills\edu-law-chunking\SKILL.md`
> **Lưu ý Git:** File `.md` này tồn tại trên nhánh làm việc `tqg/chunking` để nhóm đọc/đối chiếu và tự động bị loại khi merge lên `main` theo `.gitignore`.

# Quy chuẩn Pipeline Chunking & Nạp Qdrant (`ingestion_chunk/`)

## 1. Hợp đồng Metadata Qdrant chốt (tuyệt đối KHÔNG thêm field dư)
- **Parent Chunk (`13` field, KHÔNG có `parent_chunk_id`) — Chiến lược Cách B theo NGƯỠNG TOKEN `bge-m3`:**
  `chunk_id`, `text`, `public_source_path`, `law_clause_title`, `original_law_name`, `status`, `issue_date`, `source_url`, `updated_at`, `law_references`, `replaced_by_chunk_id`, `char_start`, `content_sha256`
  - **Trường hợp 1 (`~95%`):** Nguyên `1 Điều` nếu `<= 1.200` tokens (`~4.000` ký tự văn xuôi).
  - **Trường hợp 2 & 3 (`~5%` Điều siêu dài `> 1.200` tok):** Fallback tách xuống `Khoản` / `Điểm` / `Phần` (`<= 1.200` tok).
  - **Trường hợp 4 (Phụ lục / Bảng biểu & Phần trước `Điều 1`):** Phụ lục/Bảng cuối file trần `<= 900` tokens; phần trước `Điều 1` tự động **bỏ** Quốc hiệu & `Căn cứ...` ở văn bản thường để tránh nhiễu, nhưng **giữ sạch** Bảng biểu đầu file (VD `204/2004/NĐ-CP`) và `1` chunk `"Thông tin hợp nhất"` cho `11` văn bản hợp nhất (`VBHN`).
- **Semantic Chunk (`5` field — tối giản theo `BAAI/bge-m3`):**
  `chunk_id`, `parent_chunk_id`, `text`, `status`, `content_sha256`
  - **4 tham số theo token:** `min_parent_tokens = 140`, `similarity_threshold = 0.60`, `min_tokens = 45`, `max_tokens = 280`.
  - **Chống mất ngữ cảnh pháp lý:** Mọi Semantic Chunk bắt buộc gắn `[Tên văn bản luật | Điều X - Khoản Y]` (+ câu dẫn Khoản khi tách từ Điểm `b)`, `c)`, `d)`) ngay đầu `sem["text"]` mà **không thêm field mới**.
- **Qdrant Point ID:** `str(uuid.uuid5(uuid.NAMESPACE_DNS, chunk_id))` để `3_nodeHybridRetrieve` tra `O(1)`.
- **Context Builder (Node 3 → Node 6):** Dedup theo `parent_chunk_id` + `content_sha256` và giới hạn tổng ngân sách context (`max_context_tokens`) trước khi đưa vào Main LLM.

## 2. Cấu trúc module trong `ingestion_chunk/`
| File | Chức năng |
| :--- | :--- |
| `config.yaml` | Cấu hình đường dẫn, ngưỡng tách Parent/Semantic, OpenRouter `baai/bge-m3` (`1024d`), BM25, Qdrant `edu_law_bge_m3` |
| `law_lifecycle.yaml` | Bảng quản lý văn bản hết hiệu lực (`expired`) và ánh xạ văn bản gốc → Văn bản hợp nhất (`amended` + `replaced_by_chunk_id`) |
| `sync_public_sources.py` | Đồng bộ file gốc từ `raw_data_chunk/raw/` sang `public/laws/<chu_de>/` theo ưu tiên `.pdf` > `_1.pdf` > `_congbao.pdf` > `.docx/.doc/.rtf` |
| `legal_chunker.py` | Tách cấu trúc `Chương/Mục/Điều/Khoản/Điểm/Phụ lục` (cả bản UTF-8 chuẩn & 5 bản OCR `Dieu`), sinh Parent `13` field + Semantic `5` field, kiểm định schema |
| `pdf_locator.py` | Định vị chính xác số trang (`page`) và tọa độ highlight (`bboxes` tỷ lệ `0..1`) trong file PDF gốc ở `public/laws/` khi Main LLM trả lời |
| `bm25_vietnamese.py` | Bộ mã hóa Sparse BM25 tiếng Việt tất định (giữ nguyên số hiệu luật `43/2019/QH14`, `Điều 85`), dùng chung cho cả Ingest và `3_nodeHybridRetrieve` |
| `ingest_qdrant.py` | Kịch bản chạy trọn bộ: `--dry-run`, `--verify-pdf-sample`, `--embed-and-upsert` (có cache embedding theo `content_sha256` chống tốn token khi chạy lại) |

## 3. Lệnh chạy nhanh
```bash
# Bước 1: Đồng bộ file gốc sang public/laws/
python ingestion_chunk/sync_public_sources.py

# Bước 2: Chạy thử toàn bộ 77 văn bản, xuất JSONL & kiểm định 100% schema 13/5 field
python ingestion_chunk/ingest_qdrant.py --dry-run

# Bước 3: Kiểm thử định vị trang + tọa độ highlight trong PDF gốc
python ingestion_chunk/pdf_locator.py --sample 10

# Bước 4: Bật Qdrant Docker & nạp thật vào Qdrant (baai/bge-m3 + BM25)
docker compose up -d qdrant
python ingestion_chunk/ingest_qdrant.py --embed-and-upsert
```
