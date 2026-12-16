# 6_nodeMainAnswer

- **Công dụng:** Tổng hợp câu trả lời cuối cho người dùng dựa trên câu hỏi gốc, kết quả Vector nội bộ, bộ nhớ luật phiên chat và ngữ cảnh web nén (nếu có).

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `user_query` gốc + `retrieved_chunks[]` + `session_law_cache[]` + `compressed_web_context` *(tùy chọn)* | Nhận từ: **`5_nodeVectorRetrieve`**, **`10b_nodeLawMemoryCache`** và *(khi có tra cứu sâu)* **`9_nodeContextCompress`** |
| **Output** | `answer_text` + `citations[]` (mã điều luật bấm mở Parent Chunk & PDF gốc) | Chuyển tới: **Giao diện Chat (UI người dùng)** · đồng thời báo sang **`10a_nodeChatHistory`** |

## Ví dụ ngắn
- **Input:** Câu hỏi hỗ trợ sinh viên sư phạm + Parent Chunk Điều 85 K.4.
- **Output:** Câu trả lời rõ ràng kèm thẻ `[Điều 85 · K.4]` bấm mở PDF trang 37.
