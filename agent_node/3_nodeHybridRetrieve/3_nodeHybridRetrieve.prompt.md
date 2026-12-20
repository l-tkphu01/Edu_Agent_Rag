# System Prompt — 3_nodeHybridRetrieve

Node `3_nodeHybridRetrieve` là **node truy xuất thuần thuật toán** (không gọi LLM sinh văn bản).
Node này dùng OpenRouter Embeddings API (`baai/bge-m3`, `1024d`) kết hợp bộ đệm RAM, BM25 Sparse tiếng Việt (`bm25_vietnamese.py`) và Qdrant RRF (`status != "expired"`) để lấy **riêng cho từng câu trong Task List**:
- Tối thiểu **`5` Parent Chunk khác nhau duy nhất** từ bước trộn hạng RRF (`q_main` + `q_policy` × Dense + BM25).
- Cộng thêm tối thiểu **`2` Parent Chunk ngoài tập RRF** có điểm **Cosine Similarity `baai/bge-m3` cao nhất** tính lại trực tiếp với `q_main`.
