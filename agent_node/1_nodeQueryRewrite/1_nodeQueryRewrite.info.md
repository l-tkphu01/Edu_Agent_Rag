# 1_nodeQueryRewrite

- **Công dụng:** Tách câu hỏi gốc của người dùng thành danh sách các yêu cầu con rõ ràng, mỗi mục đều giữ đủ ngữ cảnh gốc (không viết cụt).

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `user_query` (câu hỏi gốc của người dùng) | Nhận từ: **Giao diện Chat (UI người dùng)** |
| **Output** | `context_anchor` + `sub_queries[]` (danh sách câu hỏi con đủ ngữ cảnh) | Chuyển tới: **`2_nodeCertaintyCheck`** |

## Ví dụ ngắn
- **Input:** "Sinh viên sư phạm được hỗ trợ học phí thế nào và ra trường không đi dạy có phải bồi hoàn không?"
- **Output:** 2 câu hỏi con tự đứng độc lập, đều giữ rõ đối tượng "sinh viên sư phạm".
