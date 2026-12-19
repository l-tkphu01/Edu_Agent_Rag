# `agent_update_chunk` — Agentic DeepSeek Tự động Cập nhật & Thêm mới Chunk Luật

## 1. Công dụng
Quy trình LangGraph độc lập (tách riêng hoàn toàn khỏi `agent_node/` phục vụ chat người dùng) giúp quản trị viên nạp văn bản luật mới vào hệ thống `edu_law_bge_m3`:
- Tách chunk theo **Cách B** (`Parent = 13 field`, `Semantic = 5 field`, **0 field thừa**).
- **DeepSeek Tool-Calling Agent** tự chọn gọi `4` Tool Read-Only + Propose (`find_existing_chunk_exact`, `search_existing_chunks_hybrid`, `get_chunk_full_text`, `submit_update_actions`) để tự tìm chunk cũ, phân biệt sửa toàn bộ Điều / sửa 1 phần Khoản-Điểm / bãi bỏ hết hiệu lực ngay / hẹn ngày hiệu lực tương lai / thêm mới hoàn toàn.
- Gom kết quả thành **Danh sách kiểm duyệt 4 nhóm (`ReviewBatch`: `NEW` · `UPDATE_REPLACE` · `EXPIRE` kèm `expiry_settings` chi tiết · `SKIPPED`)** và tạm dừng tại **LangGraph `interrupt()`** để **Human là người quyết định cuối cùng trước khi cập nhật hàng loạt** (kèm snapshot rollback theo `batch_id`).

## 2. Đầu vào (`Input State`)
- `new_markdown_path` *(str, tùy chọn)* + `new_raw_file_path` *(str, tùy chọn)*: đường dẫn tài liệu luật mới.
- Hoặc `preparsed_parent_chunks` *(list[dict])* + `preparsed_semantic_chunks` *(list[dict])*: cho phép truyền thẳng danh sách chunk đã tách (rất tiện khi test từng ca khó trên Mock Store không ghi Qdrant thật).
- `today_iso` *(str, định dạng `YYYY-MM-DD`)*: ngày hiện tại để phân biệt hết hiệu lực ngay (`immediate`) hay hẹn ngày (`scheduled`).
- `document_effective_date` *(str, tùy chọn)*: ngày có hiệu lực của văn bản mới (nếu không truyền sẽ tự trích từ Điều *Hiệu lực thi hành*).

## 3. Đầu ra (`Output State`)
- `review_batch` *(dict)*: gói kiểm duyệt 4 nhóm (`NEW`, `UPDATE_REPLACE`, `EXPIRE` với `expiry_settings`, `SKIPPED`) trình Human tại `interrupt()`.
- `validation_errors` *(list[str])*: danh sách cảnh báo/lỗi kiểm định (nếu có).
- `approval_status` *(str)*: `"pending"` | `"approved"` | `"rejected"`.
- `applied_summary` *(dict)*: báo cáo `BatchUpdateReport` sau khi Human bấm `apply_batch` (số lượng `inserted`, `replaced`, `partial_attached`, `expired_now`, `expired_scheduled`, `skipped_by_human`, `batch_id`).
- `audit_logs` *(list[str])*: nhật ký từng bước thực thi & các tool DeepSeek đã gọi.

## 4. Các node trong `StateGraph`
1. `1_parse_new_doc` → Tách chunk chuẩn Cách B (hoặc nhận `preparsed_*`), kiểm tra trùng `content_sha256`, lọc Nhóm A (ứng viên sửa đổi/hết hiệu lực đưa cho DeepSeek) và Nhóm B (quy định mới thuần túy xếp thẳng `NEW`).
2. `2_deepseek_agent` → DeepSeek (`deepseek/deepseek-v4.1-flash-1214` OpenRouter timeout 15s → fallback `deepseek-chat`) tự chọn Tool tra cứu & chốt JSON hành động qua `submit_update_actions`.
3. `3_tool_node` → Thực thi các Tool Read-Only mà DeepSeek yêu cầu và tăng bộ đếm `tool_steps_used`.
4. `4_validate_and_review` → Kiểm định cứng `13/5` field, chống vòng lặp `replaced_by_chunk_id`, lập `ReviewBatch` 4 nhóm và dừng tại `interrupt(review_batch)` chờ Human duyệt hàng loạt.
5. `5_apply_qdrant_and_log` → Lưu rollback snapshot theo `batch_id`, áp dụng 3 lô cập nhật (`NEW` / `UPDATE_REPLACE` / `EXPIRE` theo `expiry_settings`) lên Qdrant (hoặc Mock Store trong RAM khi kiểm thử).
