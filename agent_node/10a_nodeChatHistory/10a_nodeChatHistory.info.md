# 10a_nodeChatHistory

- **Công dụng:** Agent chạy ngầm song song: lưu lịch sử câu hỏi, câu trả lời của phiên chat (và tách riêng bản nháp nếu người dùng bấm Hủy truy vấn).

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `session_id`, `user_query`, `answer_text`, `status` (`completed` | `cancelled`) | Nhận từ: **Giao diện Chat (UI1 / CANCEL)** và **`6_nodeMainAnswer`** |
| **Output** | `history_saved` (`bool`) + bản ghi phiên trong kho lịch sử | Chuyển tới: **Kho lưu lịch sử chat / Thanh trái UI** |

## Ví dụ ngắn
- **Input:** Lượt hỏi 1 + câu trả lời kèm trạng thái `completed`.
- **Output:** Đã lưu vào lịch sử phiên (các lượt `cancelled` được đánh dấu riêng, không nạp vào ngữ cảnh RAG).
