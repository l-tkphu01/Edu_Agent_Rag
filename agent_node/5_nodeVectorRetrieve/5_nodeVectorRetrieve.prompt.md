# Ghi chú Prompt — 5_nodeVectorRetrieve

> Node này là **Tool / Embedding Retrieval Node** (không gọi LLM sinh văn bản).
> File này được giữ để đồng bộ cấu trúc 4 file cho mọi node trong `agent_node/`.

## Lưu ý cấu hình Embedding / Retrieval
- Luôn embedding đủ `1 query gốc + 3 query viết lại` cho từng mục trong `expanded_queries`.
- Hợp nhất & khử trùng theo `doc_code + article + clause`.
- Metadata bắt buộc giữ lại để hiển thị trên UI đối chiếu PDF gốc:
  - `doc_name`, `doc_code`, `status`, `issued_date`
  - `chapter`, `section`, `article`, `clause`, `point`
  - `parent_chunk`, `child_chunk`, `page`, `total_pages`, `bbox`
