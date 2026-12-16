# 10b_nodeLawMemoryCache

- **Công dụng:** Agent chạy ngầm song song: cache bộ nhớ các điều luật đã từng sử dụng trong phiên chat để nhớ ngữ cảnh khi hỏi tiếp.

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `session_id`, `citations[]` / `retrieved_chunks[]` | Nhận từ: **`5_nodeVectorRetrieve`** và **`6_nodeMainAnswer`** |
| **Output** | `session_law_cache[]` (danh sách điều luật đang nhớ trong phiên) | Chuyển tới: **`6_nodeMainAnswer`** và **Khung Ngữ cảnh bên trái UI** *(tự xóa khi bấm Cuộc trò chuyện mới)* |

## Ví dụ ngắn
- **Input:** Lượt 1 dùng Điều 85 K.4 Luật Giáo dục 2019.
- **Output:** Cache giữ lại `lgd-85-k4` để lượt 2 hỏi tiếp "ra trường 2 năm sau mới đi dạy thì sao?" AI vẫn hiểu.
