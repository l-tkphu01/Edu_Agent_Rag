# 3_nodeQueryRefine

- **Công dụng:** Gộp ghi chú mới của người dùng vào List đã chỉnh sửa trực tiếp (vẫn giữ đủ ngữ cảnh gốc) rồi chuyển đi tìm kiếm luôn.

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `context_anchor`, `edited_list[]` (List người dùng vừa sửa trực tiếp), `user_note` (ghi chú mới) | Nhận từ: **UI1** *(chỉ chạy khi người dùng bấm OK **có kèm ghi chú mới**)* |
| **Output** | `final_queries[]` (danh sách câu hỏi đã sửa đổi/bổ sung, đủ ngữ cảnh) | Chuyển tới: **`4_nodeQueryExpand`** |

## Ví dụ ngắn
- **Input:** List 2 mục đã sửa + ghi chú "hỏi thêm chi phí đào tạo".
- **Output:** List 3 mục hoàn chỉnh (mục mới vẫn giữ đầy đủ ngữ cảnh gốc) chuyển thẳng sang node 4.
