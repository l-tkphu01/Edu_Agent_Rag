# Node 3f — 3f_nodeFormRetrieve (Không dùng LLM)

Node này chạy truy xuất lai (Dense `baai/bge-m3` + Sparse BM25 RRF) **chỉ trên collection biểu mẫu riêng `edu_form_templates_bge_m3`**, hoàn toàn tách biệt khỏi collection quy phạm pháp luật `edu_law_bge_m3`.

- Chỉ xử lý các task có `intent == "form_template"`.
- Lọc bỏ biểu mẫu có `status == "expired"`.
- Trả về tối đa `top_k_candidates` (mặc định 5) biểu mẫu nguyên vẹn kèm điểm Cosine BGE-M3 để Node 6 đối chiếu chính xác tên đơn hoặc báo chưa tìm được mẫu đơn này.
