# 4_nodeQueryExpand

- **Công dụng:** Duyệt trình tự từng mục trong `final_queries[]`; với mỗi mục sinh thêm 3 query viết lại gần nghĩa (vẫn giữ đủ ngữ cảnh gốc).

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `final_queries[]` (từng mục một theo thứ tự) + `context_anchor` | Nhận từ: **`2_nodeCertaintyCheck`** (nếu chắc chắn) hoặc **UI1** (OK không ghi chú) hoặc **`3_nodeQueryRefine`** (OK có ghi chú) |
| **Output** | `expanded_queries[]` gồm `{ original_query, rewrites[3] }` cho từng mục | Chuyển tới: **`5_nodeVectorRetrieve`** |

## Ví dụ ngắn
- **Input:** "HĐLĐ 12 tháng, đã làm 8 tháng và nghỉ trước hạn thì phải báo trước bao lâu?"
- **Output:** 1 query gốc + 3 biến thể kiểu "Tìm luật liên quan đến..." đều giữ đủ "HĐLĐ 12 tháng, đã làm 8 tháng, nghỉ trước hạn".
