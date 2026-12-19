# Đặc tả kỹ thuật chốt & Kế hoạch triển khai — `2_nodeTaskOrchestrator` + `3_nodeHybridRetrieve`

> **Trạng thái:** ĐÃ CHỐT THIẾT KẾ — **chưa triển khai code Python**.
> **Tài liệu liên quan:** [README.md](file:///e:/TLCN/agent_node/README.md) · [docker-compose.yml](file:///e:/TLCN/docker-compose.yml)

---

## 1. Các quyết định đã chốt

| Hạng mục | Quyết định cuối cùng |
| :--- | :--- |
| **Tên thư mục node** | **`2_nodeTaskOrchestrator/`** + **`3_nodeHybridRetrieve/`** *(đã xóa 4 khung cũ: `2_nodeCertaintyCheck`, `3_nodeQueryRefine`, `4_nodeQueryExpand`, `5_nodeVectorRetrieve`)* |
| **Vector Database** | **Qdrant** (`qdrant/qdrant:latest`, Docker container `edu-qdrant`, REST `6333` / gRPC `6334`, volume `qdrant_storage`) |
| **Loại chunking** | **Cách B: Parent Chunk = Nguyên `1 Điều` (`<= 1.200` tok, fallback `Khoản/Điểm` cho Điều siêu dài & `<= 900` tok cho Phụ lục) + Semantic Chunk (`BAAI/bge-m3`, `tau = 0.60`)** |
| **Metadata của chunk** | **Tối giản tách 2 tầng:** **Parent Chunk `13` field** · **Semantic Chunk `5` field** *(đã bỏ `embedding_model` & `expiry_date`, giữ `updated_at`, đổi `references_updated_at` → `replaced_by_chunk_id` — mục 5.2)* |
| **Lọc hiệu lực mặc định** | **Mọi truy vấn Qdrant luôn lọc `status != "expired"`** *(`must_not: status == "expired"`)* |
| **Chiến lược mở rộng truy vấn** | **`1` câu gốc (`q_main`) + `1` câu rewrite về chính sách pháp luật (`q_policy`) = `2` queries / mỗi `Qi`** |
| **Embedding Model (Dense)** | **`baai/bge-m3`** qua **OpenRouter Embeddings API** (`POST https://openrouter.ai/api/v1/embeddings`, key `OPENROUTER_API_KEY` trong `.env`, **`1024` chiều**, context `8.192` token, `distance = COSINE`) |
| **Sparse Search (Từ khóa)** | **BM25 trên Qdrant** (`SparseVectorParams(modifier=models.Modifier.IDF)`) |
| **Cơ chế hợp nhất kết quả** | **RRF (Reciprocal Rank Fusion)** → **RRF Output = đúng `5` chunk Parent** — **KHÔNG dùng Reranker** |
| **Pipeline Chunking / Ingest** | **Đã có ở nhánh khác** → nhánh này chỉ tuân thủ đúng **Schema Contract Qdrant (Parent `13` field / Semantic `5` field)** |
| **Chế độ thực thi sau Node 1** | **Mỗi câu `Qi` trong Task List chạy 1 nhánh độc lập** *(LangGraph `Send()` fan-out + reducer gom kết quả theo `task_id`)*; không gọi lại Node 1 |

---

## 2. Ngân sách truy vấn & số lượng chunk chốt (mỗi `Qi`)

| Thành phần | Số lượng | Ghi chú |
| :--- | :---: | :--- |
| **Original Query (`q_main`)** | **1** | Câu hỏi gốc người dùng đã tick chọn từ Node 1 |
| **Rewritten Query (`q_policy`)** | **1** | Viết lại theo văn phong **chính sách pháp luật** |
| **Tổng số Query / mỗi `Qi`** | **2** | Gồm `q_main` + `q_policy` |
| **Dense Search mỗi Query** | **5** | `baai/bge-m3` (`1024d`, Cosine) |
| **BM25 Search mỗi Query** | **5** | Sparse BM25 (`Modifier.IDF`) |
| **Tổng Dense Results** | **10** | `2 queries × 5` |
| **Tổng BM25 Results** | **10** | `2 queries × 5` |
| **Tổng đầu vào RRF** | **20** | Gộp `10 Dense + 10 BM25` |
| **RRF Output** | **5 chunk Parent** | Khử trùng bằng `content_sha256` + ánh xạ về chunk Parent (từ cả Semantic Chunk & Parent Chunk) |
| **Reranker** | **Không dùng** | *(Đã chốt bỏ)* |
| **Context đưa vào Main LLM (`6_nodeMainAnswer`)** | **5 chunk Parent** | Chuyển thẳng `5` chunk Parent sau RRF (có xử lý nhảy luật mới qua `law_references` nếu đã cập nhật) |

---

## 3. Sơ đồ luồng xử lý chốt

```mermaid
flowchart TD
    N1["1_nodeQueryRewrite + UI Tick (max 5 câu, sửa/thêm max 150 ký tự)"] --> N2["2_nodeTaskOrchestrator: Kiểm tra Task List & Fan-out Send()"]
    N2 --> EXP["Riêng từng Qi: q_main (1) + q_policy (1 câu chính sách pháp luật) = 2 queries"]
    EXP --> EMB["3_nodeHybridRetrieve: Batch OpenRouter baai/bge-m3 (2 vectors 1024d)"]
    EXP --> TOK["3_nodeHybridRetrieve: 2 sparse BM25 queries (đồng bộ tokenizer nhánh chunk)"]
    EMB --> D["Dense: 5/query (status != 'expired') → Tổng 10"]
    TOK --> B["BM25: 5/query (status != 'expired') → Tổng 10"]
    D --> RRF["Qdrant RRF (20 đầu vào)"]
    B --> RRF
    RRF --> PAR["Ánh xạ Semantic → Parent qua parent_chunk_id (O(1) bằng UUIDv5)"]
    PAR --> REF["Nếu status == 'amended' và replaced_by_chunk_id != null → map sang chunk thay thế"]
    REF --> OUT["Dedup content_sha256 → Đúng 5 chunk Parent → 6_nodeMainAnswer"]
```

> **Ghi chú cô lập lỗi:** Mỗi nhánh `Qi` bắt exception độc lập; nếu nhánh `Q2` lỗi/timeout thì `Q1`, `Q3` vẫn hoàn tất bình thường.

---

## 4. Đặc tả Node 2 — `agent_node/2_nodeTaskOrchestrator/`

### 4.1. Nhiệm vụ duy nhất
1. **Kiểm tra Task List đầu vào (`sub_queries[]`):**
   - Nhận danh sách đã tick & lọc từ `1_nodeQueryRewrite` / `ap_dung_chinh_sua_nguoi_dung()`.
   - Chặn rỗng, khử trùng chuỗi giống hệt, giới hạn `1 ≤ len(tasks) ≤ max_list_items` (mặc định `5`).
   - Cấp `task_id` cố định theo thứ tự (`t1`, `t2`, ..., `tN`).
2. **Viết lại đúng `1` câu `q_policy` về chính sách pháp luật cho mỗi `Qi`:**
   - Giữ nguyên **`q_main = Qi`**.
   - Gọi LLM viết lại **duy nhất 1 câu** theo văn phong **tra cứu chính sách pháp luật**, bảo toàn đầy đủ đối tượng, cấp học/loại trường, con số, mốc thời gian, mã số hiệu văn bản (không tự bịa thêm chủ đề ngoài ý hỏi).
   - **Ví dụ chuẩn:**
     - `q_main`: *"Sinh viên sư phạm được hỗ trợ học phí và sinh hoạt phí thế nào?"*
     - `q_policy`: *"Tất cả chính sách pháp luật quy định về hỗ trợ học phí và phí sinh hoạt với sinh viên sư phạm."*
3. **Đóng gói fan-out `Send()`:**
   ```json
   {
     "task_id": "t1",
     "order": 1,
     "q_main": "Sinh viên sư phạm được hỗ trợ học phí và sinh hoạt phí thế nào?",
     "q_policy": "Tất cả chính sách pháp luật quy định về hỗ trợ học phí và phí sinh hoạt với sinh viên sư phạm."
   }
   ```

### 4.2. Cấu hình `2_nodeTaskOrchestrator.config.yaml` (dự kiến)
```yaml
node_name: 2_nodeTaskOrchestrator
node_type: llm_orchestrator
enabled: true

model:
  provider: openrouter
  model_name: deepseek/deepseek-v4.1-flash-1214
  api_address: https://openrouter.ai/api/v1
  api_key_env: OPENROUTER_API_KEY
  temperature: 0.0
  max_tokens: 512
  timeout_sec: 15
  max_retries: 0
  response_format: json_mode

fallback_model:
  enabled: true
  trigger_on: timeout_only
  provider: deepseek
  model_name: deepseek-chat
  api_address: https://api.deepseek.com
  api_key_env: DEEPSEEK_API_KEY
  temperature: 0.0
  max_tokens: 512
  timeout_sec: 30
  max_retries: 1
  response_format: json_mode

limits:
  max_tasks: 5
  num_rewrites: 1
  max_query_chars: 500
```

---

## 5. Đặc tả Node 3 — `agent_node/3_nodeHybridRetrieve/`

### 5.1. Nhiệm vụ duy nhất
Nhận `1` `task_package` (`q_main` + `q_policy`):
1. **Batch Embedding (Dense Cosine):** gửi **1 request duy nhất** chứa mảng `input: [q_main, q_policy]` tới `POST https://openrouter.ai/api/v1/embeddings` với `model: "baai/bge-m3"` và kiểm tra `len(vector) == 1024`.
2. **Sparse BM25 Query:** tạo 2 biểu diễn BM25 từ `[q_main, q_policy]` **đồng bộ hoàn toàn** với hàm tách từ tiếng Việt của nhánh Chunking.
3. **Truy vấn Qdrant bằng RRF (KHÔNG Reranker):**
   - **Bộ lọc bắt buộc ở mọi truy vấn:** `must_not: [FieldCondition(key="status", match=MatchValue(value="expired"))]` (**luôn bỏ qua văn bản hết hiệu lực**).
   - `q_main` Dense (`limit=5`) + `q_policy` Dense (`limit=5`) → tổng **`10`** Dense results.
   - `q_main` BM25 (`limit=5`) + `q_policy` BM25 (`limit=5`) → tổng **`10`** BM25 results.
   - Gộp cả **`20`** ứng viên bằng **RRF (`FusionQuery(fusion=Fusion.RRF)`)** trên cả Semantic Chunk & Parent Chunk.
   - **Ánh xạ Semantic → Parent Chunk (`parent_chunk_id`):** nếu kết quả trúng có `parent_chunk_id` (tức Semantic Chunk), tính `UUIDv5(parent_chunk_id)` gọi `client.retrieve(ids=[...])` lấy thẳng **Parent Chunk** (giữ điểm RRF cao nhất nếu nhiều Semantic Chunk cùng trỏ về 1 Parent); nếu không có `parent_chunk_id` thì dùng trực tiếp chính chunk đó.
   - **Tự map chunk thay thế (`replaced_by_chunk_id`):** nếu Parent Chunk có `status == "amended"` và `replaced_by_chunk_id != null`, tự động lấy thẳng chunk thay thế theo `replaced_by_chunk_id` *(giới hạn `max_ref_hops: 3` chống vòng lặp; bỏ qua nếu bản thay thế có `status == "expired"`)*.
   - Khử trùng cuối theo **`parent_chunk_id` & `content_sha256`**, áp **Context Builder** giới hạn ngân sách token (`max_context_tokens`, VD `4.500` tok) và trả về **tối đa `5` chunk Parent** (không lặp cùng 1 Điều nhiều lần dù nhiều Semantic Chunk cùng khớp) đưa vào `6_nodeMainAnswer`.
   - **Lưu ý dẫn chiếu chéo (Cross-Reference) & Legal Versioning:** Parent nguyên Điều giải quyết tham chiếu nội bộ giữa các Khoản trong cùng Điều; tham chiếu sang Điều/văn bản khác tận dụng trường `law_references` + quản lý độc lập bản gốc / bản sửa đổi / VBHN (`replaced_by_chunk_id` khớp cấu trúc chi tiết).
   - **Chốt an toàn số hiệu điều luật:** nếu `q_main` gọi đích danh số hiệu văn bản/Điều (`Điều 85`, `NĐ 81/2021`) mà `BM25` khớp `rank 1` nhưng chưa lọt `top 5`, tự giữ vào vị trí cuối để không bỏ sót điều luật được gọi tên trực tiếp.

### 5.2. Schema Metadata chốt tối giản (tách riêng Parent & Semantic)

> **Quy tắc chốt:**
> - **Đã bỏ:** `embedding_model` *(đặt ở cấp collection/config)*, `expiry_date` *(đã có `status`)*, `references_updated_at` *(thay bằng `replaced_by_chunk_id`)*.
> - **Giữ lại:** `updated_at` *(kiểm tra thời điểm nạp chunk vào hệ thống)*.
> - **Qdrant Point ID:** dùng `uuid5(NAMESPACE_DNS, chunk_id)` để tra cứu `parent_chunk_id` và `replaced_by_chunk_id` trực tiếp **`O(1)`** bằng `client.retrieve(ids=[...])`.

#### A. Parent Chunk — **ĐÚNG `13` field** *(không có `parent_chunk_id`)*

| # | Khóa Metadata | Kiểu dữ liệu | Mục đích sử dụng thực tế | Index Qdrant |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `chunk_id` | `string` | Định danh duy nhất; sinh Qdrant Point ID `UUIDv5` | `keyword` |
| 2 | `text` | `string` | Nguyên văn Điều/Khoản/Điểm đưa vào Main LLM & tính `char_end = char_start + len(text)` | — |
| 3 | `public_source_path` | `string` | Đường dẫn file public gốc trong hệ thống | `keyword` |
| 4 | `law_clause_title` | `string` | Tên điểm, điều, khoản cụ thể (hiển thị chip UI & trích dẫn) | `keyword` |
| 5 | `original_law_name` | `string` | Tên gốc của văn bản luật | `keyword` |
| 6 | `status` | `"active" \| "expired" \| "amended"` | Lọc bắt buộc `status != "expired"` ngay trên Qdrant | `keyword` |
| 7 | `issue_date` | `string` (`YYYY-MM-DD`) | Ngày ban hành văn bản (hiển thị khung trích dẫn) | `datetime` |
| 8 | `source_url` | `string` | URL nguồn văn bản gốc đối chiếu | — |
| 9 | `updated_at` | `string` (ISO-8601) | Thời điểm chunk được nạp/cập nhật vào hệ thống | `datetime` |
| 10 | `law_references` | `list[string]` | Các điều/văn bản luật tham chiếu liên quan | `keyword` |
| 11 | `replaced_by_chunk_id` | `string \| null` | **`chunk_id` thay thế** khi chunk bị sửa đổi (`null` nếu chưa thay thế) → Node 3 tự map sang chunk mới | `keyword` |
| 12 | `char_start` | `int` (`>= 0`) | Vị trí ký tự bắt đầu đoạn luật trong tài liệu nguồn | `integer` |
| 13 | `content_sha256` | `string` (64 hex) | Mã hash SHA-256 chống trùng nội dung gốc khi ingest & sau RRF | `keyword` |

```json
{
  "chunk_id": "lgd-2019-d85-k4-parent",
  "text": "4. Học sinh, sinh viên sư phạm được hỗ trợ tiền đóng học phí và chi phí sinh hoạt trong toàn khóa học...",
  "public_source_path": "/public/laws/43-2019-QH14.pdf",
  "law_clause_title": "Điều 85 - Khoản 4",
  "original_law_name": "Luật Giáo dục 2019 (43/2019/QH14)",
  "status": "active",
  "issue_date": "2019-06-14",
  "source_url": "https://vanban.chinhphu.vn/...",
  "updated_at": "2026-12-18T13:45:00+07:00",
  "law_references": [],
  "replaced_by_chunk_id": null,
  "char_start": 48210,
  "content_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
}
```

#### B. Semantic Chunk — **ĐÚNG `5` field tối giản** *(chỉ dùng để match search → trỏ về Parent)*

| # | Khóa Metadata | Kiểu dữ liệu | Mục đích sử dụng thực tế | Index Qdrant |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `chunk_id` | `string` | Định danh duy nhất của Semantic Chunk | `keyword` |
| 2 | `parent_chunk_id` | `string` | Trỏ thẳng tới `chunk_id` của Parent Chunk tương ứng | `keyword` |
| 3 | `text` | `string` | Nội dung đoạn semantic phục vụ BM25 / debug | — |
| 4 | `status` | `"active" \| "expired" \| "amended"` | Đồng bộ với Parent để Qdrant lọc `status != "expired"` ngay lúc search | `keyword` |
| 5 | `content_sha256` | `string` (64 hex) | Chống nạp trùng đoạn semantic | `keyword` |

```json
{
  "chunk_id": "lgd-2019-d85-k4-sem-01",
  "parent_chunk_id": "lgd-2019-d85-k4-parent",
  "text": "Học sinh, sinh viên sư phạm được hỗ trợ tiền đóng học phí và chi phí sinh hoạt trong toàn khóa học.",
  "status": "active",
  "content_sha256": "a94a8fe5ccb19ba61c4c0873d391e987982fbbd3a94a8fe5ccb19ba61c4c0873"
}
```

> *(Ghi chú: không lặp `public_source_path`, `source_url`, `issue_date`, `original_law_name`, `law_references`, `replaced_by_chunk_id` lên Semantic Chunk để giảm ~60–70% dung lượng payload và tránh lệch dữ liệu khi cập nhật luật.)*

### 5.3. Schema Collection Qdrant (`edu_law_bge_m3`)
- **Tên collection:** `edu_law_bge_m3` *(hoặc `edu_law_chunks` theo nhánh Chunking; tên model nằm ở cấp collection/config thay vì từng chunk)*
- **Named Dense Vector:** `"dense"` — `baai/bge-m3`, `size = 1024`, `distance = COSINE`
- **Named Sparse Vector:** `"bm25"` — `SparseVectorParams(modifier=models.Modifier.IDF)` *(cùng hàm tách từ tiếng Việt với nhánh Chunking, giữ nguyên `43/2019/QH14`, `81/2021/NĐ-CP`, `Điều 85`)*
- **Payload:** Parent Chunk đúng **`13`** field · Semantic Chunk đúng **`5`** field (mục 5.2).

### 5.4. Cấu hình `3_nodeHybridRetrieve.config.yaml` (dự kiến)
```yaml
node_name: 3_nodeHybridRetrieve
node_type: hybrid_retrieve
enabled: true

embedding:
  provider: openrouter
  model_name: baai/bge-m3
  api_address: https://openrouter.ai/api/v1/embeddings
  api_key_env: OPENROUTER_API_KEY
  dimensions: 1024
  timeout_sec: 15
  max_retries: 1

qdrant:
  url_env: QDRANT_URL                  # Docker: http://qdrant:6333 | Local: http://localhost:6333
  collection_name: edu_law_bge_m3
  dense_vector_name: dense
  sparse_vector_name: bm25
  exclude_status: expired              # Luôn lọc status != "expired" trên Qdrant
  timeout_sec: 10

fusion:
  mode: rrf                            # Không dùng Reranker
  dense_limit_per_query: 5             # 2 queries × 5 = 10 Dense results
  bm25_limit_per_query: 5              # 2 queries × 5 = 10 BM25 results (tổng đầu vào RRF = 20)
  rrf_output_parent_chunks: 5          # Đúng 5 chunk Parent sau RRF
  resolve_parent_via: parent_chunk_id  # Semantic -> Parent Chunk (O(1) UUIDv5)
  dedup_key: content_sha256            # Chống trùng lặp nội dung chunk gốc
  replace_via_field: replaced_by_chunk_id  # Tự map chunk thay thế khi status == "amended" & != null
  max_ref_hops: 3                      # Chống vòng lặp tham chiếu thay thế
  keep_exact_citation_bm25_top: 1
```

---

## 6. Kế hoạch triển khai theo từng chặng

| Chặng | Nội dung | Tiêu chí hoàn thành |
| :--- | :--- | :--- |
| **Chặng 0** *(hiện tại)* | Chốt đặc tả `1 gốc + 1 chính sách`, **`RRF Output = 5 chunk Parent`**, **Parent `13` field / Semantic `5` field** (`status != "expired"`, `parent_chunk_id`, `replaced_by_chunk_id`), cấu hình `qdrant` trong `docker-compose.yml` | Tài liệu này + `README.md` đồng bộ |
| **Chặng 1** | Bật **Docker Desktop** → kéo & chạy `edu-qdrant` (`http://127.0.0.1:6333/dashboard`) | `GET /healthz` → `200 OK`; kết nối được từ `edu-agent-rag` |
| **Chặng 2** | Khớp tên khóa **Parent `13` field / Semantic `5` field** & BM25 tokenizer với nhánh Chunking | Schema Qdrant 2 nhánh khớp 100% |
| **Chặng 3** | Code **`agent_node/2_nodeTaskOrchestrator/`** (đủ 4 file) + `test_nodes/2_testTaskOrchestrator/` | `TC-01..TC-03` PASS |
| **Chặng 4** | Code **`agent_node/3_nodeHybridRetrieve/`** (đủ 4 file) + `test_nodes/3_testHybridRetrieve/` | `TC-04..TC-08` PASS |
| **Chặng 5** | Nối LangGraph `1_` → `Send()` → `2_` → `3_` và cập nhật `test_server.py` | UI React hiển thị `5` chunk Parent thật theo từng câu **`Back / Next`** |

---

## 7. Kịch bản kiểm thử dự kiến (`test_nodes/`)

| Mã | Node | Kịch bản | Tiêu chí PASS |
| :--- | :--- | :--- | :--- |
| **TC-01** | Node 2 | Input 3 câu `[Q1, Q2, Q3]` | Trả đúng 3 `task_package`, `task_id` đúng thứ tự `t1..t3` |
| **TC-02** | Node 2 | *"Sinh viên sư phạm được hỗ trợ học phí và sinh hoạt phí thế nào?"* | Đúng `1` `q_main` + `1` `q_policy` chính sách pháp luật, giữ đủ dữ kiện gốc |
| **TC-03** | Node 2 | Input rỗng / vượt `max_tasks = 5` | Chặn rỗng rõ lỗi; cắt đúng tối đa `5` task |
| **TC-04** | Node 3 | Batch embedding `baai/bge-m3` qua OpenRouter | `1` request trả đúng `2` vector `1024d` |
| **TC-05** | Node 3 | Truy vấn số hiệu (`"Điều 85 Khoản 4"`) | Đúng `Điều 85 - Khoản 4` nằm trong `5` chunk Parent |
| **TC-06** | Node 3 | RRF `20 → 5 chunk Parent` + kiểm đếm metadata | Lọc bỏ `status == "expired"`, Semantic tự map qua `parent_chunk_id` về Parent, dedup `content_sha256`, **đúng `5` chunk Parent** (Parent đúng `13` field, Semantic đúng `5` field) |
| **TC-07** | Node 3 | Chunk có `status == "amended"` và `replaced_by_chunk_id != null` | Tự động map trả chunk thay thế ngay lập tức (chống loop `max_ref_hops = 3`) |
| **TC-08** | Node 2+3 | Giả lập `Q2` timeout Qdrant | `Q1`, `Q3` vẫn trả kết quả bình thường, chỉ `Q2` báo lỗi riêng |
