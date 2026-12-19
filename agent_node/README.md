# Quy định kiến trúc thư mục `agent_node/`

Tài liệu này quy định **cách tổ chức, đặt tên và cấu trúc file** cho toàn bộ các Agent Node của hệ thống **Chatbot Luật Giáo dục Việt Nam (Agentic RAG)**.

> **Nguyên tắc cốt lõi:** Đánh số đúng theo **thứ tự chạy trong luồng truy vấn**; tách riêng **code – config model – system prompt – mô tả ngắn** để dễ đọc, dễ sửa, dễ tìm file và nắm ngay luồng `Input → Output`. Không dùng file config chung (`_defaults.yaml`).

---

## 1. Quy tắc đặt tên & 4 file chuẩn trong mỗi node

Cú pháp tên thư mục: `<stt>[nhánh_song_song]_node<TenChucNang>/`

```text
<ten_node>/
├── <ten_node>.py            # (1) Code xử lý agent & đóng gói thành node LangGraph
├── <ten_node>.config.yaml   # (2) Cấu hình model / API / limits (KHÔNG ghi API key thật)
├── <ten_node>.prompt.md     # (3) System prompt engineering (được phép push lên main)
└── <ten_node>.info.md       # (4) Mô tả ngắn Input → Output bằng tiếng Việt (giữ nội bộ)
```

> **Lưu ý `.gitignore`:** `*.md` bị chặn trên `main`, chỉ mở ngoại lệ **`!*.prompt.md`** vì code backend bắt buộc đọc prompt khi chạy.

---

## 2. Cây thư mục theo kiến trúc đã chốt

```text
agent_node/
├── README.md                                         # Bản đồ & quy định thư mục (tài liệu này)
├── 2_3_taskOrchestrator_hybridRetrieve.spec.md       # Đặc tả chốt cho Node 2 & Node 3 (chưa code)
│
├── 1_nodeQueryRewrite/         # [ĐÃ XONG] Tách User Query thành List (max 5 câu, sửa/thêm max 150 ký tự)
├── 2_nodeTaskOrchestrator/     # [CHƯA CODE] Kiểm tra List, fan-out Send(), 1 gốc + 1 câu chính sách mỗi Qi
├── 3_nodeHybridRetrieve/       # [CHƯA CODE] OpenRouter baai/bge-m3 (1024d) + BM25 (20 → RRF → 5 chunk Parent; Parent 13 / Semantic 5 field)
│
├── 6_nodeMainAnswer/           # [Khung] Main LLM riêng cho từng Qi + gắn trích dẫn nguồn/PDF
├── 7_nodeWebAgenticSearch/     # [Khung] Tra cứu sâu Internet riêng cho câu Qi chưa đạt
├── 8_nodeWebEmbedding/         # [Khung] Embedding lọc đoạn web liên quan (riêng Qi)
├── 9_nodeContextCompress/      # [Khung] Nén ngữ cảnh web → cập nhật riêng Answer_i
│
├── 10a_nodeChatHistory/        # [Khung - Song song] Lưu lịch sử chat (bỏ qua lượt bấm Tạm dừng)
├── 10b_nodeLawMemoryCache/     # [Khung - Song song] Cache điều luật đã dùng trong phiên
└── 10c_nodeDoneTaskList/       # [Khung - Song song] Theo dõi danh sách nhiệm vụ đã hoàn tất
```

*(Các thư mục cũ `2_nodeCertaintyCheck`, `3_nodeQueryRefine`, `4_nodeQueryExpand`, `5_nodeVectorRetrieve` đã được xóa sạch sau khi chốt luồng mới.)*

---

## 3. Luồng dữ liệu chính (`Input → Output`)

| STT | Node | Đầu vào | Đầu ra | Trạng thái |
| :--- | :--- | :--- | :--- | :--- |
| **1** | `1_nodeQueryRewrite` | `user_query` | `context_anchor`, `query_items[]`, `sub_queries[]`, `node1_meta` | **Hoàn tất** *(OpenRouter `deepseek/deepseek-v4.1-flash-1214`, fallback `deepseek-chat` timeout 15s)* |
| **2** | `2_nodeTaskOrchestrator` | `sub_queries[]` đã tick (tối đa 5) | `task_packages[]` (`task_id`, `q_main`, `q_policy`) | **Đã chốt đặc tả** |
| **3** | `3_nodeHybridRetrieve` | 1 `task_package` (`2` queries) | **`5` chunk Parent** (`status != "expired"`, `parent_chunk_id` Semantic→Parent, `replaced_by_chunk_id`, Parent `13` / Semantic `5` field) | **Đã chốt đặc tả** |
| **6** | `6_nodeMainAnswer` | `q_main` + `chunks[]` + cache phiên | `answer_i` + `citations_i[]` (ghép mảng ra UI **Back / Next**) | Khung chờ |
| **7–9** | `7_` → `9_` | Riêng câu `Qi` cần tìm sâu | Ngữ cảnh web nén cập nhật lại đúng `answer_i` | Khung chờ |
| **10a–c** | `10a_` `10b_` `10c_` | Trạng thái từ luồng chính | Lịch sử, cache luật phiên, danh sách việc xong | Khung chờ |

---

## 4. Cách nạp node đánh số từ Orchestrator

```python
import importlib.util
from pathlib import Path


def load_agent_node(node_folder: str):
    """VD: node = load_agent_node('1_nodeQueryRewrite'); out = node.run_node(state)"""
    path = Path("agent_node") / node_folder / f"{node_folder}.py"
    spec = importlib.util.spec_from_file_location(f"agent_{node_folder}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
```
