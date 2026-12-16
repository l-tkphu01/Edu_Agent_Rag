# 8_nodeWebEmbedding

- **Công dụng:** Embedding các kết quả web thu được từ Agentic Search và xếp hạng các đoạn sát nghĩa nhất với `final_queries[]`.

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `final_queries[]` + `raw_web_results[]` | Nhận từ: **`7_nodeWebAgenticSearch`** |
| **Output** | `ranked_web_chunks[]` (các đoạn web liên quan nhất kèm điểm tương đồng & URL nguồn) | Chuyển tới: **`9_nodeContextCompress`** |

## Ví dụ ngắn
- **Input:** 10 bài viết thô từ Internet.
- **Output:** Top 5 đoạn văn web khớp cao nhất (`88%`, `81%`, ...).
