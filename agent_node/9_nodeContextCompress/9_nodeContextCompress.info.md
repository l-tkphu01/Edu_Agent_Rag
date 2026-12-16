# 9_nodeContextCompress

- **Công dụng:** Nén / convert các đoạn nội dung web dài thành ngữ cảnh ngắn gọn, giữ nguyên căn cứ pháp lý và nguồn rồi đưa về Model chính.

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `ranked_web_chunks[]` | Nhận từ: **`8_nodeWebEmbedding`** |
| **Output** | `compressed_web_context` (nội dung đã nén + nguồn trích dẫn) | Chuyển tới: **`6_nodeMainAnswer`** · đồng thời báo sang **`10c_nodeDoneTaskList`** |

## Ví dụ ngắn
- **Input:** ~2.400 chữ thô từ 3 trang web pháp lý.
- **Output:** ~320 chữ súc tích, bỏ trùng lặp và quảng cáo, giữ rõ số hiệu văn bản & URL nguồn.
