# 7_nodeWebAgenticSearch

- **Công dụng:** Khi người dùng chọn Tra cứu sâu Internet, tái sử dụng List cũ của node 1/3 để tìm kiếm nguồn pháp lý trên web.

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `final_queries[]` (List cũ từ node `1_` / `3_`) | Nhận từ: **Ô phản hồi sau `6_nodeMainAnswer`** *(khi người dùng bấm **Tra cứu sâu Internet**)* |
| **Output** | `raw_web_results[]` (tiêu đề, URL, đoạn trích thô từ Internet) | Chuyển tới: **`8_nodeWebEmbedding`** |

## Ví dụ ngắn
- **Input:** List cũ về chính sách hỗ trợ học phí & bồi hoàn sư phạm.
- **Output:** Danh sách kết quả từ các trang chính thống (`chinhphu.vn`, `thuvienphapluat.vn`, `luatvietnam.vn`...).
