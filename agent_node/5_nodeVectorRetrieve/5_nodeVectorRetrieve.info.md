# 5_nodeVectorRetrieve

- **Công dụng:** Embedding cả 4 query của từng mục, so sánh Embedding Vector trong kho Luật Giáo dục nội bộ và trả về Parent-Child Chunk kèm thông tin trang/vị trí PDF gốc.

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `expanded_queries[]` (mỗi mục gồm 1 query gốc + 3 query viết lại) | Nhận từ: **`4_nodeQueryExpand`** |
| **Output** | `retrieved_chunks[]` (gồm `parent_chunk`, `child_chunk`, đường dẫn Chương/Mục/Điều/Khoản/Điểm, `page`, `bbox` PDF) | Chuyển tới: **`6_nodeMainAnswer`** · đồng thời báo sang **`10b_nodeLawMemoryCache`** và **`10c_nodeDoneTaskList`** |

## Ví dụ ngắn
- **Input:** 4 query về chính sách hỗ trợ học phí sinh viên sư phạm.
- **Output:** Parent Chunk Điều 85 Luật Giáo dục 2019 (tô sáng Khoản 4) kèm `page: 37`.
