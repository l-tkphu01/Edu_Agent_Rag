# Đặc tả Kỹ thuật — `agent_update_chunk/` (Agentic DeepSeek Tự động Cập nhật & Thêm mới Chunk Luật)

> **Trạng thái:** ĐANG CHỜ DUYỆT — **chưa triển khai code Python**.  
> **Nhánh Git:** `tqg/agent-update-chunk` (tách từ `tqg/chunking` `06efd1f`)  
> **Tài liệu liên quan:** [RULES.md](file:///e:/TLCN/RULES.md) · [2_3_taskOrchestrator_hybridRetrieve.spec.md](file:///e:/TLCN/agent_node/2_3_taskOrchestrator_hybridRetrieve.spec.md) · [SKILL.md](file:///e:/TLCN/ingestion_chunk/SKILL.md)

---

## 1. Mục tiêu & Nguyên tắc Kiến trúc

Thư mục **`agent_update_chunk/`** là một **Agentic Ingestion Workflow độc lập** (tách riêng hoàn toàn khỏi `agent_node/` phục vụ luồng chat người dùng), chạy mỗi khi có **văn bản luật mới** cần đưa vào hệ thống Qdrant (`edu_law_bge_m3`).

Khi quản trị viên đưa vào 1 văn bản mới (`.md` kèm file gốc `.pdf`/`.docx`):
1. **Tách chunk chuẩn Cách B** bằng chính module có sẵn trong `ingestion_chunk/` (`Parent = Nguyên 1 Điều <= 1.200 tok` + `Semantic bge-m3`, giữ nguyên **đúng `13` field Parent / `5` field Semantic**, **0 field sinh thêm**).
2. **DeepSeek Agent tự động chọn & gọi Tools (Tool-Calling / ReAct trên LangGraph):**
   - Tự đọc các đoạn mới có tín hiệu sửa đổi/thay thế/bãi bỏ/hợp nhất.
   - Tự gọi tool tra cứu trên Qdrant để **tìm đúng chunk cũ đang tồn tại** (nếu có).
   - Tự trích xuất **JSON kế hoạch cập nhật chuẩn hóa (`update_plan`)**:
     - **Nếu ĐÃ CÓ chunk cũ:** chọn đúng hành động thay thế hoàn toàn (`replaced_by_chunk_id`), gắn tham chiếu sửa một phần (`law_references`), hoặc tắt hiệu lực (`status = "expired"`).
     - **Nếu CHƯA CÓ chunk cũ:** đánh dấu `INSERT_NEW` để nạp mới trực tiếp vào Qdrant.
     - **Nếu trùng nội dung (`content_sha256`):** đánh dấu `SKIP_DUPLICATE`.
     - **Nếu chưa tới ngày hiệu lực (`effective_date > today`):** đánh dấu `DEFER_PENDING_EFFECTIVE` chờ đúng ngày mới tắt luật cũ.
3. **Nguyên tắc An toàn Tuyệt đối (Read-Only Agent + Review Gate `interrupt()`):**
   - **DeepSeek KHÔNG có tool ghi/xóa trực tiếp trên Qdrant.** DeepSeek chỉ có các **Tool Đọc / Tra cứu** và **Tool Đề xuất JSON kế hoạch**.
   - Kế hoạch JSON phải đi qua **bộ kiểm định cứng** (`schema 13/5 field`, chống vòng lặp `replaced_by_chunk_id`, xác minh tồn tại `target_chunk_id`) và **cổng duyệt `interrupt()`** trước khi node cuối thực thi `upsert()` / `set_payload()` lên Qdrant (kèm lưu snapshot rollback).

---

## 2. Cấu trúc thư mục dự kiến (tuân thủ `RULES.md`)

Tách rõ từng thành phần để dễ đọc, dễ sửa prompt/config và test độc lập trong `test_nodes/`:

```text
agent_update_chunk/
├── agent_update_chunk.spec.md        # Tài liệu đặc tả kỹ thuật (file hiện tại)
├── agent_update_chunk.info.md        # Mô tả ngắn tiếng Việt: Input -> Output & các node
├── agent_update_chunk.config.yaml    # Cấu hình DeepSeek (OpenRouter + fallback DeepSeek Platform), Qdrant, giới hạn tool steps
├── agent_update_chunk.prompt.md      # System prompt cho DeepSeek Tool-Calling Agent (chống Prompt Injection)
├── state.py                          # Định nghĩa UpdateAgentState (TypedDict + Annotated reducer chuẩn LangGraph)
├── tools.py                          # Các Tool Read-Only + Tool đề xuất JSON để DeepSeek tự chọn gọi
├── validator.py                      # Kiểm định cứng UpdatePlan JSON, phân nhóm ReviewBatch (NEW / UPDATE_REPLACE / EXPIRE / SKIPPED)
├── qdrant_applier.py                 # Thực thi hàng loạt: upsert chunk mới + set_payload chunk cũ ($0 re-embed) + rollback snapshot
├── apply_scheduled_expiries.py       # Kích hoạt hàng loạt các mục hết hiệu lực hẹn ngày trong pending_effective.yaml
└── graph.py                          # Dựng LangGraph StateGraph (5 node + interrupt() duyệt hàng loạt) & CLI chạy thử

test_nodes/
└── test_agent_update_chunk/          # Bộ test độc lập OOP kế thừa BaseNodeTester + Form HTML basic
    ├── test_agent_update_chunk.py
    ├── test_agent_update_chunk.html
    └── mock_input.json
```

---

## 3. Sơ đồ luồng LangGraph (`StateGraph`)

```mermaid
flowchart TD
    START(("START: New Legal Doc (.md + raw file)")) --> N1["1_parse_new_doc: Sync public/laws + Tách Parent(13) & Semantic(5) + Lọc ứng viên"]
    N1 --> N2["2_deepseek_agent: DeepSeek phân tích chunk mới & tự chọn Tool cần gọi"]
    N2 -->|"Có tool_calls & steps < max_tool_steps"| N3["3_tool_node: Tra cứu Qdrant / Hash / Đọc đầy đủ Điều cũ"]
    N3 --> N2
    N2 -->|"Hoàn tất phân tích toàn văn bản"| N4["4_validate_and_review: Kiểm định 13/5 field & Gom ReviewBatch thành 4 nhóm rõ ràng"]
    N4 --> UI["CỔNG DUYỆT HUMAN (interrupt):<br/>1. NEW (Dự kiến thêm mới)<br/>2. UPDATE_REPLACE (Đã có -> đối chiếu Cũ/Mới)<br/>3. EXPIRE (Hết hiệu lực + Cài đặt chi tiết)<br/>4. SKIPPED (Trùng SHA-256)"]
    UI -->|"Human bấm: Hủy toàn bộ"| END_CANCEL(("END: 0 thay đổi trên Qdrant"))
    UI -->|"Human tick chọn + chỉnh cài đặt -> Bấm Cập nhật hàng loạt"| N5["5_apply_qdrant_and_log: Lưu rollback snapshot -> Batch upsert NEW/UPDATE -> Batch set_payload REPLACE/EXPIRE -> Lưu pending_effective.yaml & law_lifecycle.yaml"]
    N5 --> END_OK(("END: Trả BatchUpdateReport chi tiết"))
```

### Quy tắc chia tách trách nhiệm giữa các Node
- **`1_parse_new_doc` (Python thuần — 0 đồng):**
  - Gọi lại `sync_public_sources.py` và `legal_chunker.py` (Cách B) để sinh đầy đủ `new_parent_chunks` (`13` field) & `new_semantic_chunks` (`5` field) cho riêng văn bản mới.
  - Tự kiểm tra nhanh `content_sha256` với Qdrant: chunk nào trùng 100% đánh dấu ngay `SKIP_DUPLICATE`.
  - Lọc 2 nhóm chunk chuyển vào DeepSeek:
    - **Nhóm A (Có tín hiệu sửa đổi/thay thế/bãi bỏ/hợp nhất):** chứa từ khóa pháp lý (`sửa đổi`, `bổ sung`, `thay thế`, `bãi bỏ`, `hết hiệu lực`, `hợp nhất`) **và/hoặc** là văn bản `VBHN` → **đưa cho DeepSeek tự chọn tool tìm chunk cũ & quyết định hành động**.
    - **Nhóm B (Quy định mới thuần túy, không nhắc sửa đổi văn bản khác):** kiểm tra nhanh `chunk_id` có tồn tại trên Qdrant chưa; nếu chưa có → tự xếp mặc định `INSERT_NEW` *(không tốn token gọi DeepSeek cho hàng chục điều bình thường!)*.
- **`2_deepseek_agent` ↔ `3_tool_node` (LangGraph ReAct Loop):**
  - Chỉ chạy trên **Nhóm A** (thường chỉ `2–15` chunk/văn bản mới → nhanh và siêu rẻ!).
  - Nội dung văn bản luật đưa vào DeepSeek luôn bọc trong thẻ `<legal_document>...</legal_document>` kèm rule chống Indirect Prompt Injection (theo `RULES.md` mục 6).
  - Bị chặn vòng lặp bởi `max_tool_steps: 12` cho mỗi lô phân tích.
- **`4_validate_and_review`:**
  - Xác minh mọi `target_chunk_id` tồn tại thật trên Qdrant, không tự trỏ về chính mình, không tạo vòng lặp `replaced_by_chunk_id`, và `new_chunk` đạt chuẩn `13 / 5` field.
  - Tổng hợp toàn bộ kết quả (Nhóm A từ DeepSeek + Nhóm B thêm mới + mục trùng hash) thành **1 bảng kiểm duyệt tập trung `ReviewBatch` gồm 4 nhóm (`NEW` · `UPDATE_REPLACE` · `EXPIRE` · `SKIPPED`)**, xuất ra file `ingestion_chunk/output/update_plan_<so_hieu>.json` và tạm dừng tại **`interrupt(review_batch)`** để **Human là người ra quyết định chọn mục & bấm Cập nhật hàng loạt** *(chi tiết tại Mục 6)*.
- **`5_apply_qdrant_and_log` (Thực thi hàng loạt theo quyết định Human):**
  - Chỉ xử lý **đúng danh sách các mục được Human tick duyệt (`selected == true`)** và tuân thủ đúng chế độ/cài đặt Human đã chỉnh.
  - Trước khi ghi: lưu `before_payload` của toàn bộ chunk cũ bị tác động vào `ingestion_chunk/output/update_audit_log.jsonl` (phục vụ rollback 1 lệnh nếu cần).
  - **Batch 1 — Nhóm `NEW` & phần chunk mới của `UPDATE_REPLACE`:** gom nhúng `baai/bge-m3` (`1024d`, dùng cache) + Sparse `bm25_vietnamese` rồi gọi `client.upsert()` theo lô (`upsert_batch_size = 64`, ID = `UUIDv5(chunk_id)`).
  - **Batch 2 — Cập nhật chunk cũ của `UPDATE_REPLACE`:** gọi `client.set_payload()` hàng loạt (`REPLACE_FULL_ARTICLE` → `status="amended"` + `replaced_by_chunk_id`; `AMEND_PARTIAL_ATTACH_REF` → giữ `status="active"` + bổ sung `law_references`), đồng bộ `status` xuống Semantic con — **tốn `\$0` re-embed luật cũ!**
  - **Batch 3 — Xử lý nhóm `EXPIRE` theo cài đặt hết hiệu lực chi tiết của Human:**
    - `expiry_mode == "immediate"` → gọi `client.set_payload(status="expired")` ngay lập tức cho toàn bộ Parent + Semantic con bị ảnh hưởng.
    - `expiry_mode == "scheduled"` → **chưa** đổi `status` trên Qdrant; ghi lịch hẹn vào `ingestion_chunk/pending_effective.yaml` để `apply_scheduled_expiries.py` tự tắt đúng ngày `effective_date`.
    - `expiry_mode == "keep_active"` → bỏ qua, giữ nguyên `active`.
  - Cập nhật đồng bộ [law_lifecycle.yaml](file:///e:/TLCN/ingestion_chunk/law_lifecycle.yaml) và trả về **`BatchUpdateReport`** thống kê chi tiết số lượng `inserted / replaced / partial_attached / expired_now / expired_scheduled / skipped_by_human / failed`.

---

## 4. Danh mục Tools cho DeepSeek tự chọn gọi (`tools.py`)

> **Thiết kế tối giản — Đúng `4` Tool rõ ràng, không dư thừa, 100% Read-Only + Propose:**

| # | Tên Tool | Tham số đầu vào | Kết quả trả về cho DeepSeek | Khi nào DeepSeek chọn gọi |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **`find_existing_chunk_exact`** | `law_code: str`, `article_no: str \| null`, `clause_no: str \| null` | Danh sách chunk cũ khớp đích danh trên Qdrant (`chunk_id`, `law_clause_title`, `original_law_name`, `status`, `text_preview`, `law_references`, `replaced_by_chunk_id`) | Khi văn bản mới nêu đích danh *"Điều 66 Luật 41/2024/QH15"* hoặc *"Thông tư 05/2025/TT-BGDĐT"* (tra `O(1)` theo `slug` & payload filter) |
| 2 | **`search_existing_chunks_hybrid`** | `query: str`, `law_code_filter: str \| null`, `limit: int = 5` | Top `limit` Parent Chunks gần nghĩa nhất trên Qdrant (`dense bge-m3` + `bm25`, bỏ qua `expired`) | Khi `find_existing_chunk_exact` trả rỗng (VD văn bản cũ tách theo Khoản/Điểm khác tên, hoặc bản OCR thiếu dấu, hoặc chỉ nhắc tên luật không ghi rõ số hiệu) |
| 3 | **`get_chunk_full_text`** | `chunk_id: str` | Trả về đầy đủ `13` field của 1 Parent Chunk cũ trên Qdrant (`O(1)` qua `UUIDv5`) | Khi DeepSeek cần đọc trọn nội dung Điều cũ để phân biệt **sửa toàn bộ Điều (`REPLACE_FULL_ARTICLE`)** hay chỉ **sửa 1 phần Khoản/Điểm (`AMEND_PARTIAL_ATTACH_REF`)** |
| 4 | **`submit_update_actions`** | `actions: list[UpdateAction]` *(JSON chuẩn mục 5)* | Xác nhận cấu trúc hợp lệ hoặc trả lỗi schema để DeepSeek sửa lại | Gọi ở bước cuối sau khi đã đối chiếu xong toàn bộ chunk cũ để chốt JSON kế hoạch |

---

## 5. Hợp đồng JSON hành động (`UpdateAction` Schema)

DeepSeek trích xuất đúng định dạng JSON sau cho từng chunk/tác động (tận dụng **đúng `13` field Parent / `5` field Semantic**, **0 field mới**):

```json
{
  "actions": [
    {
      "action": "INSERT_NEW | REPLACE_FULL_ARTICLE | AMEND_PARTIAL_ATTACH_REF | EXPIRE_EXISTING | DEFER_PENDING_EFFECTIVE | SKIP_DUPLICATE",
      "new_chunk_id": "66-2026-nd-cp-d15-parent",
      "target_old_chunk_ids": ["238-2025-nd-cp-d4-parent"],
      "target_law_code": "238/2025/NĐ-CP",
      "effective_date": "2026-03-15",
      "old_chunk_payload_patch": {
        "status": "active",
        "replaced_by_chunk_id": null,
        "add_law_references": ["66-2026-nd-cp-d15-parent"]
      },
      "confidence": 0.96,
      "reason": "Khoản 4 Điều 15 NĐ 66/2026 chỉ sửa điểm b khoản 3 Điều 4 NĐ 238/2025; các khoản 1, 2, 4 của Điều 4 cũ vẫn còn hiệu lực nên giữ active và gắn chunk sửa đổi vào law_references."
    }
  ]
}
```

### Quy tắc ánh xạ cứng cho `6` loại `action`

| `action` | Điều kiện kích hoạt | Xử lý với **Chunk MỚI** | Cập nhật lên **Chunk CŨ** (`set_payload`) |
| :--- | :--- | :--- | :--- |
| **`INSERT_NEW`** | Chưa có chunk cũ liên quan trên Qdrant | Upsert Parent (`13` field) + Semantic (`5` field), `status = "active"` | Không tác động |
| **`REPLACE_FULL_ARTICLE`** | Đã có chunk cũ & văn bản mới sửa toàn bộ Điều (hoặc là bản hợp nhất `VBHN`) | Upsert Parent + Semantic mới (`status = "active"`) | Parent cũ: `status = "amended"`, `replaced_by_chunk_id = new_chunk_id`<br>Semantic con cũ: `status = "amended"` |
| **`AMEND_PARTIAL_ATTACH_REF`** | Đã có Parent cũ là **Nguyên 1 Điều**, nhưng văn bản mới chỉ sửa **1 Khoản / 1 Điểm** | Upsert Parent + Semantic mới (`status = "active"`) | Parent cũ: **giữ `status = "active"`**, thêm `new_chunk_id` vào `law_references` *(để Node 3 kéo đính kèm chunk sửa đổi vào Main LLM mà không mất các Khoản còn lại!)* |
| **`EXPIRE_EXISTING`** | Văn bản mới **thay thế toàn bộ văn bản cũ** hoặc **bãi bỏ hoàn toàn** 1 Điều cũ | Upsert chunk mới (nếu có) | Toàn bộ Parent cũ + Semantic con bị bãi bỏ/thay thế: `status = "expired"` |
| **`DEFER_PENDING_EFFECTIVE`** | `effective_date > ngày hiện tại` (VD `399/2026/NĐ-CP` hiệu lực `01/01/2027`) | Lưu chunk mới ở hàng chờ hoặc chưa bật thay thế | **Chưa** sửa chunk cũ; ghi lịch kích hoạt vào `pending_effective.yaml` |
| **`SKIP_DUPLICATE`** | `content_sha256` đã tồn tại nguyên văn trên Qdrant | Bỏ qua, không upsert lại | Không tác động |

---

## 6. Luồng List Kiểm tra Chunk, Cài đặt Hết hiệu lực chi tiết & Quyết định Hàng loạt của Human (`4_validate_and_review`)

Sau khi DeepSeek hoàn tất chạy toàn bộ văn bản mới, hệ thống **KHÔNG tự ghi vào Qdrant**, mà xuất ra một **Danh sách kiểm duyệt tập trung (`ReviewBatch`)** chia đúng **4 nhóm rõ ràng** để **Human rà soát, tùy chỉnh chi tiết và bấm quyết định cập nhật hàng loạt trong 1 lần**:

### 6.1. Cấu trúc 4 nhóm trong Danh sách kiểm tra (`ReviewBatch`)

| Nhóm hiển thị cho Human | Bản chất | Thông tin bắt buộc hiển thị trên từng dòng | Quyền thao tác của Human |
| :--- | :--- | :--- | :--- |
| **1. `NEW` — Chunk dự kiến THÊM MỚI** | Chưa tồn tại trong CSDL Qdrant | `review_id`, `new_chunk_id`, `law_clause_title`, `original_law_name`, số lượng Semantic con đi kèm, `issue_date`, `text_preview`, `est_bge_tokens` | Tick / bỏ tick từng chunk, hoặc **Chọn tất cả / Bỏ chọn tất cả** nhóm `NEW` |
| **2. `UPDATE_REPLACE` — Chunk ĐÃ CÓ & có cập nhật/bổ sung** | Đã khớp được chunk cũ trong Qdrant, cần cập nhật hoặc thay thế | **Hiển thị song song Cũ ↔ Mới:**<br>• **Cũ:** `old_chunk_id`, `original_law_name`, `law_clause_title`, `status`, nguyên văn cũ<br>• **Mới:** `new_chunk_id`, `law_clause_title`, nguyên văn mới<br>• **AI giải thích:** `recommended_mode`, `confidence`, `reason` | • Tick / bỏ tick dòng<br>• **Đổi trực tiếp chế độ xử lý:**<br>&nbsp;&nbsp;- `REPLACE_FULL_ARTICLE` *(thay cả Điều: cũ → `amended` + `replaced_by`)*<br>&nbsp;&nbsp;- `AMEND_PARTIAL_ATTACH_REF` *(sửa 1 phần: cũ giữ `active` + gắn `law_references`)*<br>&nbsp;&nbsp;- `INSERT_NEW` *(nếu AI ghép nhầm chunk cũ → ép chỉ thêm mới!)*<br>• Cho phép chọn lại `target_old_chunk_id` nếu cần |
| **3. `EXPIRE` — Chunk HẾT HIỆU LỰC & Cài đặt hết hiệu lực chi tiết** | Chunk cũ / toàn bộ văn bản cũ bị bãi bỏ hoặc thay thế | • Phạm vi (`scope`): **`full_law`** *(toàn bộ văn bản, VD `21` Parent + `28` Semantic của `05/2025`)* hoặc **`specific_articles`** *(đích danh từng Điều)*<br>• Danh sách `target_old_chunk_ids` + số Semantic con bị ảnh hưởng<br>• Khối **`expiry_settings`** chi tiết bên dưới | • Tick / bỏ tick mục<br>• **Cấu hình trực tiếp khối `expiry_settings` chi tiết** trên từng văn bản / từng Điều |
| **4. `SKIPPED` — Chunk trùng lặp (`content_sha256`)** | Đã có nguyên văn y hệt trên Qdrant | `new_chunk_id`, `existing_chunk_id`, `content_sha256` | Chỉ xem để đối soát (mặc định `selected = false`, không ghi lại) |

### 6.2. Đặc tả chi tiết khối **Cài đặt Hết hiệu lực (`expiry_settings`)** cho Nhóm `EXPIRE`

Mỗi mục trong nhóm **`EXPIRE`** đều đi kèm bảng cài đặt chi tiết do AI điền sẵn giá trị khuyến nghị từ văn bản mới và **Human có toàn quyền chỉnh sửa trước khi bấm Cập nhật hàng loạt**:

| Trường cài đặt | Kiểu giá trị | Ý nghĩa & Hành vi thực thi |
| :--- | :--- | :--- |
| **`expiry_mode`** | `"immediate"` \| `"scheduled"` \| `"keep_active"` | • **`"immediate"`** *(mặc định khi `effective_date <= today`)*: Chuyển `status = "expired"` **ngay lập tức** trên Qdrant.<br>• **`"scheduled"`** *(mặc định khi `effective_date > today`, VD `01/01/2027`)*: **Chưa** tắt hôm nay, ghi lịch hẹn vào `pending_effective.yaml` để tự tắt đúng ngày.<br>• **`"keep_active"`**: Human ghi đè **không tắt**, giữ nguyên `status = "active"`. |
| **`effective_date`** | `string` (`YYYY-MM-DD`) | Ngày hết hiệu lực chính thức (AI trích từ Điều *"Hiệu lực thi hành"* của văn bản mới; Human được sửa nếu có điều khoản chuyển tiếp). |
| **`scope`** | `"full_law"` \| `"specific_articles"` | Tắt **toàn bộ văn bản** *(VD `05/2025/TT-BGDĐT`)* hay chỉ tắt **đích danh một số Điều/Khoản** *(VD `Điều 6, Điều 12` của `142/2025/NĐ-CP`)*. |
| **`propagate_to_semantics`** | `boolean` *(mặc định `true`)* | Tự động chuyển `status = "expired"` cho **toàn bộ Semantic Chunk con** có `parent_chunk_id` thuộc các Parent bị tắt *(chống rò rỉ chunk Semantic cũ khi tìm kiếm)*. |
| **`handle_incoming_links`** | `"repoint_to_replacement"` \| `"mark_expired_notice"` \| `"keep"` | Nếu có chunk đời cũ hơn nữa đang trỏ `replaced_by_chunk_id` tới chunk sắp tắt: tự trỏ thẳng sang `replacement_chunk_id` mới nhất (nếu có) hoặc gắn cảnh báo tránh trỏ vào chunk `expired`. |
| **`expiry_reason`** | `string` | Căn cứ pháp lý tắt hiệu lực *(VD: "Bị thay thế bởi Điều 17 Thông tư 99/2026/TT-BGDĐT")* — lưu vào `law_lifecycle.yaml` và `update_audit_log.jsonl` *(KHÔNG thêm field vào Qdrant!)*. |

### 6.3. Hợp đồng JSON trao đổi giữa Agent và Human (qua LangGraph `interrupt()`)

#### A. JSON Agent trả ra để Human kiểm tra (`ReviewBatch`)
```json
{
  "batch_id": "upd-20261219-99-2026-tt-bgddt",
  "new_document": {
    "so_hieu": "99/2026/TT-BGDĐT",
    "original_law_name": "Quy định chế độ làm việc đối với giáo viên phổ thông, dự bị đại học (99/2026/TT-BGDĐT)",
    "effective_date": "2026-11-30",
    "today_iso": "2026-12-19"
  },
  "summary_counts": {
    "new_count": 17,
    "update_replace_count": 2,
    "expire_count": 1,
    "skipped_count": 0
  },
  "groups": {
    "NEW": [
      {
        "review_id": "rev-new-01",
        "selected": true,
        "new_chunk_id": "99-2026-tt-bgddt-d1-parent",
        "law_clause_title": "Điều 1",
        "semantic_children_count": 2,
        "est_bge_tokens": 215,
        "text_preview": "### Điều 1. Phạm vi điều chỉnh và đối tượng áp dụng..."
      }
    ],
    "UPDATE_REPLACE": [
      {
        "review_id": "rev-upd-01",
        "selected": true,
        "recommended_mode": "AMEND_PARTIAL_ATTACH_REF",
        "allowed_modes": ["REPLACE_FULL_ARTICLE", "AMEND_PARTIAL_ATTACH_REF", "INSERT_NEW"],
        "new_chunk": {
          "chunk_id": "66-2026-nd-cp-d15-parent",
          "law_clause_title": "Điều 15",
          "text_preview": "4. Sửa đổi, bổ sung quy định tại điểm b khoản 3 Điều 4 Nghị định 238/2025/NĐ-CP..."
        },
        "old_chunks": [
          {
            "chunk_id": "238-2025-nd-cp-d4-parent",
            "original_law_name": "Quy định về chính sách học phí... (238/2025/NĐ-CP)",
            "law_clause_title": "Điều 4",
            "current_status": "active",
            "text_preview": "### Điều 4. Nguyên tắc xác định học phí..."
          }
        ],
        "confidence": 0.96,
        "reason": "Chỉ sửa Điểm b Khoản 3 Điều 4; giữ active Điều 4 cũ và gắn chunk sửa đổi vào law_references."
      }
    ],
    "EXPIRE": [
      {
        "review_id": "rev-exp-01",
        "selected": true,
        "target_law_code": "05/2025/TT-BGDĐT",
        "affected_parent_count": 21,
        "affected_semantic_count": 28,
        "target_old_chunk_ids": ["05-2025-tt-bgddt-d1-parent", "..."],
        "expiry_settings": {
          "expiry_mode": "immediate",
          "effective_date": "2026-11-30",
          "scope": "full_law",
          "propagate_to_semantics": true,
          "handle_incoming_links": "repoint_to_replacement",
          "expiry_reason": "Bị thay thế toàn bộ bởi Điều 17 Thông tư 99/2026/TT-BGDĐT (hiệu lực 30/11/2026)."
        }
      }
    ],
    "SKIPPED": []
  }
}
```

#### B. JSON Human gửi lại để thực thi hàng loạt (`Command(resume=...)`)
```json
{
  "decision": "apply_batch",
  "approved_new_ids": ["rev-new-01", "rev-new-02"],
  "approved_updates": [
    {
      "review_id": "rev-upd-01",
      "selected": true,
      "chosen_mode": "AMEND_PARTIAL_ATTACH_REF",
      "target_old_chunk_ids": ["238-2025-nd-cp-d4-parent"]
    }
  ],
  "approved_expiries": [
    {
      "review_id": "rev-exp-01",
      "selected": true,
      "expiry_settings": {
        "expiry_mode": "immediate",
        "effective_date": "2026-11-30",
        "scope": "full_law",
        "propagate_to_semantics": true,
        "handle_incoming_links": "repoint_to_replacement",
        "expiry_reason": "Bị thay thế toàn bộ bởi Điều 17 Thông tư 99/2026/TT-BGDĐT."
      }
    }
  ],
  "admin_note": "Đã kiểm tra đủ 17 điều mới và xác nhận tắt Thông tư 05/2025."
}
```

> **Quy tắc an toàn khi thực thi hàng loạt:**
> - Nếu Human chọn `"decision": "cancel"` → dừng ngay, **0 lệnh ghi xuống Qdrant**.
> - Nếu Human bỏ tick một mục (`selected: false`) → mục đó **không được ghi** và ghi rõ trạng thái `"skipped_by_human"` trong báo cáo kết quả.
> - Toàn bộ thay đổi trong 1 lần bấm **Cập nhật hàng loạt** dùng chung 1 `batch_id` trong `update_audit_log.jsonl`, cho phép **rollback nguyên lô** về đúng trạng thái trước đó nếu phát hiện sai sót sau khi bấm!

---

## 7. Cấu hình đề xuất (`agent_update_chunk.config.yaml`)

```yaml
agent_name: agent_update_chunk
agent_type: langgraph_tool_calling_updater
enabled: true

model:
  provider: openrouter
  model_name: deepseek/deepseek-v4.1-flash-1214
  api_address: https://openrouter.ai/api/v1
  api_key_env: OPENROUTER_API_KEY
  temperature: 0.0
  max_tokens: 2048
  timeout_sec: 15
  max_retries: 0

fallback_model:
  enabled: true
  trigger_on: timeout_only
  provider: deepseek
  model_name: deepseek-chat
  api_address: https://api.deepseek.com
  api_key_env: DEEPSEEK_API_KEY
  temperature: 0.0
  max_tokens: 2048
  timeout_sec: 30
  max_retries: 1

limits:
  max_tool_steps_per_batch: 12
  chunks_per_agent_batch: 5
  max_ref_hops: 3
  require_human_approval: true   # Luôn dừng tại interrupt() trừ khi truyền cờ --auto-apply

qdrant:
  url_env: QDRANT_URL
  default_url: http://127.0.0.1:6333
  collection_name: edu_law_bge_m3
  dense_vector_name: dense
  sparse_vector_name: bm25
```

---

## 8. Định nghĩa LangGraph `State` (`state.py`)

Tuân thủ `RULES.md` mục 2 (`TypedDict` thuần JSON-serializable, `Annotated` reducer, không lưu DB client / API key trong `State`):

```python
from operator import add
from typing import Annotated, TypedDict
from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class UpdateAgentState(TypedDict):
    # Đường dẫn tài liệu mới cần nạp
    new_markdown_path: str
    new_raw_file_path: str
    today_iso: str

    # Dữ liệu sau bước 1_parse_new_doc
    new_so_hieu: str
    new_effective_date: str
    new_parent_chunks: list[dict]
    new_semantic_chunks: list[dict]
    amendment_candidate_ids: list[str]

    # Lịch sử hội thoại tool-calling của DeepSeek (dùng add_messages chuẩn LangGraph)
    messages: Annotated[list[AnyMessage], add_messages]
    tool_steps_used: int

    # Danh sách hành động đề xuất & gói ReviewBatch chia 4 nhóm cho Human
    proposed_actions: list[dict]
    review_batch: dict                   # Chứa 4 nhóm: NEW / UPDATE_REPLACE / EXPIRE (+ expiry_settings) / SKIPPED
    validation_errors: list[str]

    # Quyết định hàng loạt do Human trả về sau interrupt()
    human_decision: dict                 # decision ("apply_batch" | "cancel"), approved_new_ids, approved_updates, approved_expiries
    approval_status: str                 # "pending" | "approved" | "rejected"
    admin_note: str

    # Báo cáo sau khi thực thi hàng loạt lên Qdrant
    applied_summary: dict
    audit_logs: Annotated[list[str], add]
```

---

## 9. Kịch bản Kiểm thử Nghiệm thu (`test_nodes/test_agent_update_chunk/`)

Kiểm thử bằng **dữ liệu thật trong chính kho 77 văn bản** (dùng `QdrantClient(":memory:")` hoặc `edu-qdrant` Docker):

| Mã | Kịch bản kiểm thử (văn bản thật) | Hành vi DeepSeek + Human Review kỳ vọng | Tiêu chí PASS |
| :-: | :--- | :--- | :--- |
| **TC-01** | **Thêm văn bản hoàn toàn mới (`NEW`)** *(chưa có chunk cũ trong Qdrant)* | DeepSeek gọi `find_existing_chunk_exact` → rỗng → đưa vào nhóm `NEW` → Human duyệt hàng loạt | Upsert đủ Parent (`13` field) + Semantic (`5` field) mới, `status = "active"` |
| **TC-02** | **Sửa đổi toàn bộ 1 Điều (`UPDATE_REPLACE`)** (`73/2025/QH15 Điều 40` → `Điều 66 Luật BHXH 41/2024/QH15`) | DeepSeek gọi `find_existing_chunk_exact` + `get_chunk_full_text` → xếp `UPDATE_REPLACE` (`REPLACE_FULL_ARTICLE`) → Human xác nhận | `41-2024-qh15-d66-parent` cập nhật `status = "amended"` & `replaced_by_chunk_id = "73-2025-qh15-d40-parent"` |
| **TC-03** | **Sửa đổi MỘT PHẦN Khoản/Điểm (`UPDATE_REPLACE`)** (`66/2026/NĐ-CP` → *Điểm b Khoản 3 Điều 4* của `238/2025/NĐ-CP`) | Xếp `UPDATE_REPLACE` (`AMEND_PARTIAL_ATTACH_REF`) kèm đối chiếu Cũ ↔ Mới → Human xác nhận | `238-2025-nd-cp-d4-parent` **giữ `status = "active"`**, `law_references` được thêm `chunk_id` mới *(không mất Khoản 1, 2, 4!)* |
| **TC-04** | **Hết hiệu lực ngay (`EXPIRE` — `immediate`)** (`99/2026/TT-BGDĐT` thay thế `05/2025/TT-BGDĐT`, `propagate_to_semantics = true`) | Xếp nhóm `EXPIRE` với `expiry_mode = "immediate"`, `scope = "full_law"` → Human duyệt hàng loạt | Toàn bộ `21` Parent & `28` Semantic con của `05/2025/TT-BGDĐT` chuyển sang `status = "expired"` |
| **TC-05** | **Hết hiệu lực hẹn ngày (`EXPIRE` — `scheduled`)** (`399/2026/NĐ-CP` hiệu lực `01/01/2027` > `today = 2026-12-19`) | AI điền sẵn `expiry_mode = "scheduled"`, `effective_date = "2027-01-01"` → Human duyệt → chạy `apply_scheduled_expiries.py` giả lập ngày `2027-01-02` | Tại `2026-12-19`: `293/2025` giữ `active` & lưu vào `pending_effective.yaml`. Tại `2027-01-02`: tự động chuyển `293/2025` sang `expired` |
| **TC-06** | **Nạp lại văn bản đã có (`SKIPPED`)** | Khớp `content_sha256` trên Qdrant → xếp vào nhóm `SKIPPED` | `0` điểm bị upsert trùng, `0` token embedding bị tốn thêm |
| **TC-07** | **Human từ chối tại cổng `interrupt()` (`cancel`)** | Human gửi `{"decision": "cancel"}` | Node `5_apply_qdrant_and_log` **không chạy**, Qdrant giữ nguyên 100% |
| **TC-08** | **Human duyệt chọn lọc & ghi đè cài đặt trước khi Cập nhật hàng loạt** | Trong 1 batch có cả `NEW`, `UPDATE_REPLACE` và `EXPIRE`: Human bỏ tick `2` mục `NEW`, đổi `1` mục `REPLACE` → `INSERT_NEW`, đổi `1` mục `EXPIRE` → `keep_active`, rồi bấm `apply_batch` | Thực thi chính xác đúng các mục Human đã tick & ghi đè; lưu `batch_id` vào `update_audit_log.jsonl` |
| **TC-09** | **Rollback nguyên lô theo `batch_id`** | Chạy rollback sau `TC-08` | Khôi phục nguyên vẹn `before_payload` của các chunk cũ và gỡ các chunk mới của `batch_id` đó |

---

## 10. Điểm cần bạn duyệt trước khi triển khai code

1. **Tên thư mục & nhánh:** `agent_update_chunk/` trên nhánh `tqg/agent-update-chunk` (tách riêng với `agent_node/`).
2. **Model & Fallback:** `deepseek/deepseek-v4.1-flash-1214` (OpenRouter, timeout 15s) → fallback `deepseek-chat` (DeepSeek Platform), `temperature: 0.0`.
3. **Danh sách kiểm duyệt 4 nhóm (`ReviewBatch`) & Quyết định hàng loạt của Human:**
   - **Nhóm 1 (`NEW`):** Chunk dự kiến thêm mới (chưa có trong CSDL) — tick chọn hàng loạt.
   - **Nhóm 2 (`UPDATE_REPLACE`):** Chunk đã có + cập nhật/bổ sung — đối chiếu song song Cũ ↔ Mới, Human đổi trực tiếp `REPLACE_FULL_ARTICLE` / `AMEND_PARTIAL_ATTACH_REF` / `INSERT_NEW`.
   - **Nhóm 3 (`EXPIRE`):** Chunk hết hiệu lực kèm **Cài đặt hết hiệu lực chi tiết** (`expiry_mode: immediate | scheduled | keep_active`, `effective_date`, `scope`, `propagate_to_semantics`, `handle_incoming_links`, `expiry_reason`).
   - **Nhóm 4 (`SKIPPED`):** Trùng `content_sha256` (chỉ tham khảo).
4. **Cơ chế an toàn tuyệt đối:** DeepSeek chỉ gọi `4` Tool Read-Only + đề xuất JSON; **chỉ sau khi Human bấm `Xác nhận & Cập nhật hàng loạt`** tại `interrupt()` thì node `5_apply_qdrant_and_log` mới ghi hàng loạt lên Qdrant kèm snapshot rollback theo `batch_id`.
