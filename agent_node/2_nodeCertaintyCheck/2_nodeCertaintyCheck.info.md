# 2_nodeCertaintyCheck

- **Công dụng:** Đánh giá danh sách câu hỏi con đã đủ rõ và sát ý người dùng chưa để quyết định chạy tìm luôn hay mở ô xác nhận (UI1).

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `user_query`, `context_anchor`, `sub_queries[]` | Nhận từ: **`1_nodeQueryRewrite`** |
| **Output** | `is_certain` (`true` / `false`) + `reason` ngắn (dùng nội bộ) | Chuyển tới: Nếu `true` → **`4_nodeQueryExpand`** · Nếu `false` → **UI1 (sửa trực tiếp List + ghi chú + OK / Hủy)** |

## Ví dụ ngắn
- **Input:** Câu hỏi mơ hồ thiếu cấp học/loại trường (VD: "Em có được miễn học phí không?").
- **Output:** `is_certain: false` → Orchestrator mở ô xác nhận cho người dùng bổ sung hoặc sửa List.
