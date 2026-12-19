# 1_nodeQueryRewrite

- **Công dụng:** Tách câu hỏi gốc của người dùng thành danh sách các yêu cầu tự đứng độc lập (giữ đủ ngữ cảnh gốc, tối đa `5` yêu cầu, người dùng tự sửa/thêm tối đa `150` ký tự). **Không dùng tag/router.**
- **Model & Fallback:** Chính = `deepseek/deepseek-v4.1-flash-1214` (OpenRouter, timeout `15s`, `max_retries: 0`); Dự phòng = `deepseek-chat` (DeepSeek Platform, chỉ fallback khi timeout quá `15s`).

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `user_query` (câu hỏi gốc của người dùng) | Nhận từ: **Giao diện Chat (React UI)** |
| **Output** | `context_anchor`, `query_items[]`, `sub_queries[]`, `node1_meta` | Chuyển tới: **UI tick chọn → lọc Python (0 LLM) → `2_nodeTaskOrchestrator`** |
