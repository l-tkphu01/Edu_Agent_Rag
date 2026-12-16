# Quy định kiến trúc thư mục `agent_node/`

Tài liệu này quy định **cách tổ chức, đặt tên và cấu trúc file** cho toàn bộ các Agent Node của hệ thống **Chatbot Luật Giáo dục Việt Nam (Agentic RAG)**.

> **Nguyên tắc cốt lõi:** Đánh số đúng theo **thứ tự chạy trong luồng truy vấn**; tách riêng **code – config model – system prompt – mô tả ngắn** để dễ đọc, dễ sửa, dễ tìm file và nắm ngay luồng `Input → Output` của từng node mà không cần đọc code.

---

## 1. Quy tắc đặt tên

### 1.1. Tên thư mục gốc
- Thư mục gốc: **`agent_node/`**

### 1.2. Tên thư mục từng node
Cú pháp chuẩn:

```text
<stt>[nhánh_song_song]_node<TenChucNang>/
```

| Quy tắc | Ví dụ đúng | Giải thích |
| :--- | :--- | :--- |
| **Node tuần tự** | `1_nodeQueryRewrite/` | Chạy lần lượt theo số thứ tự `1, 2, 3...` |
| **Các node chạy song song** | `10a_nodeChatHistory/`, `10b_nodeLawMemoryCache/`, `10c_nodeDoneTaskList/` | Cùng chung `stt`, thêm hậu tố `a, b, c...` |
| **Hậu tố mở rộng song song sau này** | `5a_nodeLawRetrieve/`, `5b_nodeDecreeRetrieve/`, `5c_nodeCircularRetrieve/` | Nếu sau này chia kho luật để query song song ở bước 5 thì gắn `a, b, c` |
| **Tên chức năng** | `QueryRewrite`, `MainAnswer` | Viết `PascalCase` tiếng Anh gọn, chuẩn chính tả (`Query`, không viết `Querry`), rõ chức năng |

### 1.3. Quy định 4 file nhỏ bên trong mỗi node
**Bắt buộc mỗi thư mục node phải có đúng 4 file nhỏ** mang tiền tố trùng tên thư mục (để không bao giờ nhầm tab khi mở nhiều node cùng lúc trong IDE):

```text
<ten_node>/
├── <ten_node>.py            # (1) Code xử lý agent & đóng gói thành node
├── <ten_node>.config.yaml   # (2) Cấu hình model (model_name, api_address, temperature, max_tokens...)
├── <ten_node>.prompt.md     # (3) System prompt engineering
└── <ten_node>.info.md       # (4) Mô tả công dụng bằng tiếng Việt (Input → Output, từ node nào → đến node nào)
```

| Đuôi file | Nội dung duy nhất được phép đặt ở đây | Không được đặt ở đây |
| :--- | :--- | :--- |
| `*.py` | Logic tiền xử lý input, load config & prompt, gọi LLM/tool, parse & validate output, đóng gói thành node | Không hardcode `model_name`, `temperature`, `api_address`, API key hay chuỗi system prompt dài |
| `*.config.yaml` | `model_name`, `api_address`, `api_key_env`, `temperature`, `max_tokens`, `timeout_sec`, `retry` | **Không ghi API key thật** (chỉ ghi tên biến trong `.env`) |
| `*.prompt.md` | System prompt, quy tắc ràng buộc (VD: giữ đủ ngữ cảnh gốc), schema JSON đầu ra, ví dụ few-shot | Không đặt logic Python hay thông số kết nối API |
| `*.info.md` | Mô tả ngắn gọn bằng tiếng Việt: công dụng, `Input` (nhận từ node nào), `Output` (gửi tới node nào) | Không viết dài dòng hay dán code / prompt vào đây |

> **Lưu ý khi `import` trong Python:** Tên file bắt đầu bằng chữ số (VD `1_nodeQueryRewrite.py`) không dùng cú pháp `import 1_nodeQueryRewrite` trực tiếp được. Nên tạo 1 bộ nạp trung tâm dùng `importlib.util.spec_from_file_location` (xem mục 5) để giữ nguyên tên thư mục/file đánh số đẹp mắt khi tìm kiếm.

---

## 2. Cây thư mục đầy đủ theo thứ tự flow

```text
agent_node/
├── README.md                                  # File quy định & bản đồ node (tài liệu này)
│
├── 1_nodeQueryRewrite/                        # [Tuần tự 1] AG1: Tách User Query thành List (giữ đủ ngữ cảnh)
│   ├── 1_nodeQueryRewrite.py
│   ├── 1_nodeQueryRewrite.config.yaml
│   ├── 1_nodeQueryRewrite.prompt.md
│   └── 1_nodeQueryRewrite.info.md
│
├── 2_nodeCertaintyCheck/                      # [Tuần tự 2] D1: Đánh giá List đủ rõ chưa (mở UI1 nếu chưa chắc)
│   ├── 2_nodeCertaintyCheck.py
│   ├── 2_nodeCertaintyCheck.config.yaml
│   ├── 2_nodeCertaintyCheck.prompt.md
│   └── 2_nodeCertaintyCheck.info.md
│
├── 3_nodeQueryRefine/                         # [Tuần tự 3 - có điều kiện] AG2: Gộp ghi chú mới vào List đã sửa
│   ├── 3_nodeQueryRefine.py
│   ├── 3_nodeQueryRefine.config.yaml
│   ├── 3_nodeQueryRefine.prompt.md
│   └── 3_nodeQueryRefine.info.md
│
├── 4_nodeQueryExpand/                         # [Tuần tự 4] EXP: Mỗi mục List → 1 query gốc + 3 query gần nghĩa
│   ├── 4_nodeQueryExpand.py
│   ├── 4_nodeQueryExpand.config.yaml
│   ├── 4_nodeQueryExpand.prompt.md
│   └── 4_nodeQueryExpand.info.md
│
├── 5_nodeVectorRetrieve/                      # [Tuần tự 5] EMB + VEC: Embedding & tìm Parent-Child Chunk nội bộ
│   ├── 5_nodeVectorRetrieve.py
│   ├── 5_nodeVectorRetrieve.config.yaml
│   ├── 5_nodeVectorRetrieve.prompt.md
│   └── 5_nodeVectorRetrieve.info.md
│
├── 6_nodeMainAnswer/                          # [Tuần tự 6] MAIN: Tổng hợp trả lời + gắn trích dẫn điều luật/PDF
│   ├── 6_nodeMainAnswer.py
│   ├── 6_nodeMainAnswer.config.yaml
│   ├── 6_nodeMainAnswer.prompt.md
│   └── 6_nodeMainAnswer.info.md
│
├── 7_nodeWebAgenticSearch/                    # [Tuần tự 7 - khi chọn Tra cứu sâu] Tái sử dụng List cũ tìm Internet
│   ├── 7_nodeWebAgenticSearch.py
│   ├── 7_nodeWebAgenticSearch.config.yaml
│   ├── 7_nodeWebAgenticSearch.prompt.md
│   └── 7_nodeWebAgenticSearch.info.md
│
├── 8_nodeWebEmbedding/                        # [Tuần tự 8 - nhánh Internet] Embedding lọc đoạn web liên quan nhất
│   ├── 8_nodeWebEmbedding.py
│   ├── 8_nodeWebEmbedding.config.yaml
│   ├── 8_nodeWebEmbedding.prompt.md
│   └── 8_nodeWebEmbedding.info.md
│
├── 9_nodeContextCompress/                     # [Tuần tự 9 - nhánh Internet] Nén / Convert ngữ cảnh → trả về node 6
│   ├── 9_nodeContextCompress.py
│   ├── 9_nodeContextCompress.config.yaml
│   ├── 9_nodeContextCompress.prompt.md
│   └── 9_nodeContextCompress.info.md
│
├── 10a_nodeChatHistory/                       # [Song song 10a] Lưu lịch sử chat (tách draft nếu Hủy truy vấn)
│   ├── 10a_nodeChatHistory.py
│   ├── 10a_nodeChatHistory.config.yaml
│   ├── 10a_nodeChatHistory.prompt.md
│   └── 10a_nodeChatHistory.info.md
│
├── 10b_nodeLawMemoryCache/                    # [Song song 10b] Cache bộ nhớ luật đã dùng trong phiên chat
│   ├── 10b_nodeLawMemoryCache.py
│   ├── 10b_nodeLawMemoryCache.config.yaml
│   ├── 10b_nodeLawMemoryCache.prompt.md
│   └── 10b_nodeLawMemoryCache.info.md
│
└── 10c_nodeDoneTaskList/                      # [Song song 10c] Cập nhật List các việc đã thực hiện xong
    ├── 10c_nodeDoneTaskList.py
    ├── 10c_nodeDoneTaskList.config.yaml
    ├── 10c_nodeDoneTaskList.prompt.md
    └── 10c_nodeDoneTaskList.info.md
```

---

## 3. Ánh xạ chi tiết từng node với luồng xử lý

| STT | Thư mục node | Đầu vào chính | Đầu ra chính | Ghi chú quan trọng |
| :--- | :--- | :--- | :--- | :--- |
| **1** | `1_nodeQueryRewrite` | `user_query` | `context_anchor`, `sub_queries[]` | **Bắt buộc** mỗi câu con tự đứng độc lập, lặp lại đầy đủ ngữ cảnh gốc (cấm viết cụt kiểu *"bồi thường không?"*) |
| **2** | `2_nodeCertaintyCheck` | `user_query`, `sub_queries[]` | `is_certain: bool` | Nếu `false` → Orchestrator hiện UI cho người dùng **sửa trực tiếp List + ô ghi chú + `OK` / `Hủy truy vấn`** |
| **3** | `3_nodeQueryRefine` | `context_anchor`, `edited_list[]`, `user_note` | `refined_queries[]` | Chỉ chạy khi người dùng bấm `OK` **có kèm ghi chú mới**; cập nhật xong chạy tìm kiếm luôn |
| **4** | `4_nodeQueryExpand` | 1 mục trong `final_queries[]` | `original_query` + `rewrites[3]` | Duyệt trình tự từng mục; **cả 3 query gần nghĩa** vẫn phải giữ nguyên ngữ cảnh gốc |
| **5** | `5_nodeVectorRetrieve` | `4` query / mục | `parent_chunks[]` + `child_chunks[]` + `pdf_meta` (`page`, `bbox`) | Lưu đủ `Văn bản › Chương › Mục › Điều › Khoản › Điểm` để UI mở đúng vị trí PDF gốc |
| **6** | `6_nodeMainAnswer` | `user_query` gốc + `chunks` + `law_cache` + `compressed_web` *(nếu có)* | `answer_text` + `citations[]` | Luôn đối chiếu lại `user_query` gốc; gắn trích dẫn bấm được sang khung đối chiếu |
| **7** | `7_nodeWebAgenticSearch` | `final_queries[]` *(List cũ của node 1/3)* | `raw_web_results[]` | Chỉ kích hoạt khi người dùng bấm **Tra cứu sâu Internet** sau câu trả lời của node 6 |
| **8** | `8_nodeWebEmbedding` | `final_queries[]`, `raw_web_results[]` | `ranked_web_chunks[]` | Lọc các đoạn web sát nghĩa nhất |
| **9** | `9_nodeContextCompress` | `ranked_web_chunks[]` | `compressed_web_context` | Nén / convert nội dung thô rồi đẩy ngược về **`6_nodeMainAnswer`** tổng hợp bổ sung |
| **10a** | `10a_nodeChatHistory` | `user_query`, `answer_text`, `status` | Bản ghi lịch sử phiên | Chạy ngầm; lượt bị **Hủy truy vấn** lưu riêng dạng draft, không nạp lại vào ngữ cảnh RAG |
| **10b** | `10b_nodeLawMemoryCache` | `citations[]`, `session_id` | `session_law_cache[]` | Chạy ngầm; tự xóa sạch khi người dùng bấm *Cuộc trò chuyện mới* |
| **10c** | `10c_nodeDoneTaskList` | Trạng thái từ node `5`, `7–9` | `completed_tasks[]` | Chạy ngầm; theo dõi đầu việc đã hoàn tất ở cả nhánh nội bộ và nhánh Internet |

> **Các thành phần KHÔNG phải node LLM** (đặt ở tầng UI / Orchestrator, không tạo thư mục trong `agent_node/`):
> - Ô hỏi xác nhận `UI1` (sửa trực tiếp List + ô `+ Thêm / Viết lại ghi chú` + `OK` / `Hủy truy vấn`).
> - Nhánh thoát `CANCEL`.
> - Ô phản hồi sau câu trả lời (`✓ Đúng rồi` / `✎ Sửa yêu cầu` / `Tra cứu sâu Internet`).

---

## 4. Mẫu chuẩn cho 4 file bên trong mỗi node

### 4.1. Mẫu `<ten_node>.config.yaml`

```yaml
node_name: 1_nodeQueryRewrite
enabled: true

model:
  model_name: gpt-4o-mini              # Tên model (VD: gpt-4o-mini, gemini-2.5-flash, qwen2.5...)
  api_address: https://api.openai.com/v1
  api_key_env: OPENAI_API_KEY          # CHỈ ghi tên biến môi trường, tuyệt đối không dán key thật
  temperature: 0.1
  max_tokens: 1024
  top_p: 1.0
  timeout_sec: 30
  max_retries: 2

response_format: json                  # json | text
```

### 4.2. Mẫu `<ten_node>.prompt.md`

```markdown
# System Prompt — 1_nodeQueryRewrite

## Vai trò
Bạn là bộ phân tích truy vấn chuyên cho hệ thống tra cứu Luật Giáo dục Việt Nam.

## Nhiệm vụ
1. Trích xuất toàn bộ dữ kiện cố định từ câu hỏi gốc (`context_anchor`: đối tượng, loại hợp đồng/cấp học, mốc thời gian, tình huống chính).
2. Tách thành danh sách câu hỏi con (`sub_queries`).

## Quy tắc bắt buộc
- **KHÔNG mất ngữ cảnh:** mỗi câu hỏi con phải tự đứng độc lập và lặp lại đầy đủ `context_anchor`.
- **CẤM viết câu cụt** kiểu "cần thủ tục gì?" hay "có bồi thường không?".
- Chỉ trả về JSON hợp lệ theo schema bên dưới.

## Output JSON Schema
{
  "context_anchor": "string",
  "sub_queries": ["string"]
}

## Ví dụ chuẩn
Input: "Hợp đồng lao động 12 tháng, làm 8 tháng muốn nghỉ trước hạn thì báo trước bao lâu và có bồi thường không?"
Output:
{
  "context_anchor": "Hợp đồng lao động 12 tháng, đã làm 8 tháng và nghỉ trước hạn",
  "sub_queries": [
    "Hợp đồng lao động 12 tháng, đã làm 8 tháng và nghỉ trước hạn thì phải báo trước bao lâu?",
    "Hợp đồng lao động 12 tháng, đã làm 8 tháng và nghỉ trước hạn thì có phải bồi thường không?"
  ]
}
```

### 4.3. Mẫu `<ten_node>.py`

```python
from pathlib import Path
import json
import os
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tự khớp tên thư mục, VD: 1_nodeQueryRewrite


def load_config() -> dict:
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_system_prompt() -> str:
    prompt_path = NODE_DIR / f"{NODE_STEM}.prompt.md"
    return prompt_path.read_text(encoding="utf-8")


def run_node(state: dict) -> dict:
    """
    Điểm vào chuẩn (entrypoint) cho mọi node trong agent_node/.
    Nhận state chung của pipeline và trả về phần state đã cập nhật.
    """
    config = load_config()
    model_cfg = config["model"]
    system_prompt = load_system_prompt()
    api_key = os.getenv(model_cfg["api_key_env"], "")

    user_query = state["user_query"]

    # TODO: Gọi LLM client bằng model_cfg["api_address"], model_cfg["model_name"],
    # api_key, model_cfg["temperature"], model_cfg["max_tokens"], system_prompt, user_query.
    _ = (api_key, system_prompt, user_query)

    raw_output = json.dumps({"context_anchor": "", "sub_queries": []}, ensure_ascii=False)
    parsed = json.loads(raw_output)

    return {
        **state,
        "context_anchor": parsed["context_anchor"],
        "sub_queries": parsed["sub_queries"],
    }
```

### 4.4. Mẫu `<ten_node>.info.md` (mô tả ngắn gọn bằng tiếng Việt)

```markdown
# 1_nodeQueryRewrite

- **Công dụng:** Tách câu hỏi gốc của người dùng thành danh sách các yêu cầu con rõ ràng, mỗi mục đều giữ đủ ngữ cảnh gốc (không viết cụt).

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `user_query` (câu hỏi gốc của người dùng) | Nhận từ: **Giao diện Chat (UI người dùng)** |
| **Output** | `context_anchor` + `sub_queries[]` (danh sách câu hỏi con đủ ngữ cảnh) | Chuyển tới: **`2_nodeCertaintyCheck`** |

## Ví dụ ngắn
- **Input:** *"Sinh viên sư phạm được hỗ trợ học phí thế nào và không đi dạy có phải bồi hoàn không?"*
- **Output:** 2 câu hỏi con đầy đủ ngữ cảnh gửi sang node 2 để kiểm tra độ chắc chắn.
```

---

## 5. Cách nạp node đánh số từ Orchestrator (tránh lỗi cú pháp `import`)

```python
import importlib.util
from pathlib import Path


def load_agent_node(node_folder: str):
    """VD: node = load_agent_node('1_nodeQueryRewrite'); state = node.run_node(state)"""
    path = Path("agent_node") / node_folder / f"{node_folder}.py"
    spec = importlib.util.spec_from_file_location(f"agent_{node_folder}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
```

---

## 6. Checklist bảo mật & thêm node mới

- [ ] **Không dán API key** vào `*.config.yaml` hay `*.py` — luôn đọc qua `api_key_env` từ file `.env`.
- [ ] **Lưu ý `.gitignore`:** hiện repo đang chặn toàn bộ `*.md`, nên `README.md`, `*.prompt.md` và `*.info.md` đều sẽ **không bị push lên Git**. Nếu muốn đẩy riêng file tài liệu (nhưng vẫn giấu prompt), thêm `!agent_node/README.md` và `!agent_node/**/*.info.md` vào `.gitignore`.
- [ ] Khi thêm node mới: đặt đúng `<stt>[a|b|c]_node<TenChucNang>/`, tạo đủ **4 file** cùng tiền tố (`.py`, `.config.yaml`, `.prompt.md`, `.info.md`), khai báo hàm chuẩn `run_node(state: dict) -> dict`, và cập nhật bảng ở mục 2 & 3.
