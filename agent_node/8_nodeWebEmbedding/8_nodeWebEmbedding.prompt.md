# Ghi chú Prompt — 8_nodeWebEmbedding

> Node này là **Tool / Embedding Rerank Node** (không gọi LLM sinh văn bản).
> File này giữ để đồng bộ cấu trúc 4 file cho mọi node trong `agent_node/`.

## Lưu ý xử lý
- Cắt đoạn (chunk) các bài web theo ranh giới đoạn văn/điều khoản.
- Tính cosine similarity với embedding của `final_queries` và chọn `top_k` đoạn liên quan nhất.
- Giữ kèm `url`, `domain`, `title`, `score` để chuyển sang `9_nodeContextCompress`.
