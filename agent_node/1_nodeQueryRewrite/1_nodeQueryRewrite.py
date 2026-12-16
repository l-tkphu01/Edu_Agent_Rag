"""Node 1: 1_nodeQueryRewrite.

Chức năng chính:
1. Kiểm tra đầu vào câu hỏi gốc (user_query).
2. Gọi model chính trên OpenRouter (deepseek/deepseek-v4.1-flash-1214, timeout 15s, max_retries=0).
3. Chỉ fallback sang DeepSeek Platform (deepseek-chat) khi model chính quá 15 giây chưa phản hồi.
4. Nếu bị cắt token (finish_reason == "length"), tự thử lại 1 lần với max_tokens gấp đôi (tối đa 4096).
5. Chuẩn hóa danh sách câu hỏi con giữ đủ ngữ cảnh gốc (context_anchor). Không dùng tag/router
   vì các bước tìm kiếm sau dùng thẳng Hybrid Search (Cosine Similarity + BM25).
6. Cung cấp node riêng review_list_node dùng interrupt() của LangGraph để người dùng sửa trực tiếp List,
   thêm câu hỏi, thêm ghi chú, bấm OK hoặc Hủy truy vấn mà KHÔNG gọi lại LLM lần 2.
"""

from pathlib import Path
from typing import Any, Callable, Literal, TypedDict
import json
import os
import queue
import re
import threading
import time

# Đường dẫn thư mục hiện tại của Node 1 (dùng để tìm file config và prompt cùng thư mục)
NODE_DIR = Path(__file__).parent
# Lấy tên thư mục hiện tại làm tiền tố chuẩn (VD: "1_nodeQueryRewrite")
NODE_STEM = NODE_DIR.name

# Biểu thức chính quy phát hiện nguy cơ dán nhầm API key thật vào file YAML
_SECRET_PATTERN = re.compile(r"(sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\-]{20,}|[?&]key=)")
# Biểu thức chính quy bóc JSON nếu model vô tình bọc trong khối ```json ... ```
_CODE_FENCE_PATTERN = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


class QueryItem(TypedDict):
    """Cấu trúc 1 dòng câu hỏi con trong danh sách của Node 1."""

    id: str  # Mã ổn định của dòng (VD: "q1", "q2", "u1")
    text: str  # Nội dung câu hỏi con đầy đủ ngữ cảnh
    origin: Literal["ai", "user_edited", "user_added"]  # Nguồn gốc dòng để khóa bảo vệ dòng user sửa


class Node1State(TypedDict, total=False):
    """Phần State chuẩn LangGraph mà Node 1 đọc vào và trả cập nhật từng phần."""

    user_query: str  # Câu hỏi gốc từ người dùng
    recent_context_summary: str  # Tóm tắt ngắn lượt trước (tùy chọn)
    context_anchor: str  # Khung dữ kiện cố định trích từ câu hỏi gốc
    query_items: list[QueryItem]  # Danh sách câu hỏi kèm id và origin
    sub_queries: list[str]  # Bản rút gọn list[str] cho các node sau đọc nhanh (Cosine + BM25)
    user_note: str  # Ghi chú bổ sung của người dùng (nếu có) chuyển sang Node 3
    review_action: Literal["confirm", "cancel"]  # Quyết định tại UI1
    node1_meta: dict[str, Any]  # Thông tin theo dõi: provider, fallback, finish_reason, elapsed_ms


def _kiem_tra_an_toan_config(raw_text: str, cfg: dict[str, Any], config_path: Path) -> None:
    """Kiểm tra file YAML không chứa API key thật và mọi api_address đều dùng giao thức an toàn."""
    # Nếu phát hiện chuỗi giống API key thật trong nội dung YAML thì dừng ngay để tránh lộ bí mật
    if _SECRET_PATTERN.search(raw_text):
        raise ValueError(
            f"Phát hiện khả năng lộ API key trong {config_path.name}. Chỉ được dùng api_key_env!"
        )

    # Kiểm tra cả cấu hình model chính lẫn model dự phòng
    for section_name in ("model", "fallback_model"):
        # Lấy dict cấu hình của từng mục; nếu không có thì trả dict rỗng
        section = cfg.get(section_name) or {}
        # Nếu api_address là None hoặc rỗng thì dùng "" (toán tử 'or' thay thế giá trị rỗng)
        api_url = (section.get("api_address") or "").strip()

        # Nếu api_url rỗng (mục không khai báo URL) thì bỏ qua kiểm tra mục này
        if not api_url:
            continue

        # Chỉ cho phép HTTPS hoặc localhost/127.0.0.1 khi chạy server model cục bộ
        is_safe_url = (
            api_url.startswith("https://")
            or api_url.startswith("http://localhost")
            or api_url.startswith("http://127.0.0.1")
        )
        # Nếu URL không an toàn (VD: http:// tới host lạ) thì báo lỗi
        if not is_safe_url:
            raise ValueError(
                f"api_address không an toàn trong [{section_name}] của {config_path.name}: {api_url}"
            )


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Đọc cấu hình riêng của Node 1 từ file YAML và kiểm tra an toàn."""
    import yaml  # Import tại chỗ để tránh lỗi sớm khi chưa cần đọc YAML

    # Nếu không truyền đường dẫn tùy chỉnh thì dùng file config chuẩn cạnh file .py này
    if config_path is not None:
        target_path = config_path
    else:
        target_path = NODE_DIR / f"{NODE_STEM}.config.yaml"

    raw_text = target_path.read_text(encoding="utf-8")
    cfg = yaml.safe_load(raw_text)

    # Nếu nội dung YAML không phải dạng dict (VD: file trống hoặc sai định dạng) thì báo lỗi
    if not isinstance(cfg, dict):
        raise ValueError(f"Cấu hình trong {target_path.name} phải là dạng key-value (dict).")

    _kiem_tra_an_toan_config(raw_text, cfg, target_path)
    return cfg


def load_system_prompt(prompt_path: Path | None = None) -> str:
    """Đọc system prompt riêng của Node 1 từ file .prompt.md."""
    # Nếu không truyền đường dẫn tùy chỉnh thì dùng file prompt chuẩn cạnh file .py này
    if prompt_path is not None:
        target_path = prompt_path
    else:
        target_path = NODE_DIR / f"{NODE_STEM}.prompt.md"

    # Nếu thiếu file prompt (VD: trên nhánh main không lưu file .md) thì báo lỗi rõ ràng
    if not target_path.exists():
        raise FileNotFoundError(
            f"Thiếu file prompt {target_path.name} (nhánh main không chứa file .md; "
            f"hãy dùng nhánh tgq/doc hoặc truyền prompt từ nguồn private)."
        )

    return target_path.read_text(encoding="utf-8")


def kiem_tra_dau_vao(user_query: Any, max_chars: int = 4000) -> tuple[bool, str, str]:
    """Kiểm tra câu hỏi người dùng trước khi gọi LLM để tránh tốn token vô ích."""
    # Nếu giá trị truyền vào không phải chuỗi (VD: None hoặc số) thì báo đầu vào rỗng
    if not isinstance(user_query, str):
        return (False, "empty_input", "")

    cleaned = user_query.strip()

    # Nếu chuỗi sau khi bỏ khoảng trắng đầu/cuối bị rỗng thì trả lỗi empty_input
    if not cleaned:
        return (False, "empty_input", "")

    # Nếu chuỗi không chứa bất kỳ chữ cái hay chữ số nào (chỉ dấu câu/ký tự lạ) thì coi như rỗng
    if not re.search(r"[\w]", cleaned, flags=re.UNICODE):
        return (False, "empty_input", "")

    # Nếu câu hỏi dài hơn giới hạn cho phép thì trả lỗi too_long
    if len(cleaned) > max_chars:
        return (False, "too_long", cleaned)

    return (True, "ok", cleaned)


def is_timeout_error(err: BaseException) -> bool:
    """Xác định lỗi có phải do quá thời gian chờ (timeout) hay không.

    Lưu ý theo yêu cầu thiết kế: CHỈ fallback sang DeepSeek Platform khi hàm này trả về True.
    """
    # Các lỗi timeout chuẩn của Python
    if isinstance(err, TimeoutError):
        return True

    # Duyệt chuỗi lớp cha của exception để bắt các lỗi timeout từ httpx/openai/openrouter
    for cls in type(err).__mro__:
        class_name = cls.__name__.lower()
        # Nếu tên lớp lỗi chứa từ "timeout" hoặc "timedout" thì xem là lỗi quá thời gian
        if "timeout" in class_name or "timedout" in class_name:
            return True

    # Kiểm tra thêm nội dung thông báo lỗi phòng trường hợp SDK bọc thành lỗi chung
    message = str(err).lower()
    if "timed out" in message or "timeout" in message:
        return True

    return False


def goi_ham_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy một hàm đồng bộ với giới hạn thời gian cứng bằng daemon thread.

    Dùng daemon=True để nếu luồng chính quá timeout_sec và đã chuyển sang fallback,
    tiến trình Python không bị treo khi thoát (lỗi thực tế gặp ở ThreadPoolExecutor).
    """
    result_queue: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    # Hàm chạy trong luồng nền để đưa kết quả hoặc lỗi vào hàng đợi
    def _worker() -> None:
        try:
            result_queue.put((True, fn()))
        except BaseException as err:
            result_queue.put((False, err))

    worker_thread = threading.Thread(target=_worker, daemon=True)
    worker_thread.start()

    try:
        # Chờ kết quả tối đa đúng timeout_sec giây
        ok, payload = result_queue.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"Model quá thời gian phản hồi ({timeout_sec}s).")

    # Nếu luồng nền báo thành công thì trả giá trị; ngược lại ném lại đúng lỗi gốc
    if ok:
        return payload
    raise payload


def build_primary_client(model_cfg: dict[str, Any], api_key: str, max_tokens: int):
    """Khởi tạo client OpenRouter (ChatOpenRouter) cho model chính.

    Quan trọng: theo tài liệu chính thức langchain_openrouter, tham số timeout tính bằng MILLISECONDS.
    """
    from langchain_openrouter import ChatOpenRouter

    timeout_sec = float(model_cfg.get("timeout_sec", 15))
    # Quy đổi giây sang mili-giây cho ChatOpenRouter (VD: 15s -> 15000ms)
    timeout_ms = int(timeout_sec * 1000)

    return ChatOpenRouter(
        model=model_cfg["model_name"],
        base_url=model_cfg["api_address"],
        api_key=api_key,
        temperature=float(model_cfg.get("temperature", 0.0)),
        max_tokens=int(max_tokens),
        top_p=float(model_cfg.get("top_p", 1.0)),
        timeout=timeout_ms,
        # Giữ max_retries=0 ở model chính để timeout không bị cộng dồn vượt mốc 15s
        max_retries=int(model_cfg.get("max_retries", 0)),
        model_kwargs={"response_format": {"type": "json_object"}},
    )


def build_fallback_client(fallback_cfg: dict[str, Any], api_key: str, max_tokens: int):
    """Khởi tạo client DeepSeek Platform (ChatDeepSeek) cho model dự phòng.

    Quan trọng: theo tài liệu chính thức langchain_deepseek, tham số timeout tính bằng GIÂY (seconds).
    """
    from langchain_deepseek import ChatDeepSeek

    return ChatDeepSeek(
        model=fallback_cfg["model_name"],
        api_base=fallback_cfg["api_address"],
        api_key=api_key,
        temperature=float(fallback_cfg.get("temperature", 0.0)),
        max_tokens=int(max_tokens),
        top_p=float(fallback_cfg.get("top_p", 1.0)),
        timeout=float(fallback_cfg.get("timeout_sec", 30)),
        max_retries=int(fallback_cfg.get("max_retries", 1)),
        model_kwargs={"response_format": {"type": "json_object"}},
    )


def _lay_chuoi_noi_dung(response: Any) -> str:
    """Trích chuỗi văn bản JSON từ kết quả trả về của LangChain message hoặc dict."""
    # Nếu kết quả là dict (thường gặp khi test bằng mock runner) thì lấy khóa "content"
    if isinstance(response, dict):
        # Dùng 'or ""' để đảm bảo nếu content là None thì vẫn nhận chuỗi rỗng
        raw_content = response.get("content") or ""
    else:
        raw_content = getattr(response, "content", "") or ""

    # Nếu content là list nhiều block (một số provider trả kiểu multimodal) thì nối các block text
    if isinstance(raw_content, list):
        parts: list[str] = []
        for block in raw_content:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        return "".join(parts)

    return str(raw_content)


def _lay_finish_reason(response: Any) -> str:
    """Lấy trường finish_reason từ metadata phản hồi để phát hiện bị cắt max_tokens."""
    if isinstance(response, dict):
        # Đọc finish_reason trực tiếp hoặc trong response_metadata
        meta = response.get("response_metadata") or {}
        reason = response.get("finish_reason") or meta.get("finish_reason") or ""
    else:
        meta = getattr(response, "response_metadata", None) or {}
        reason = meta.get("finish_reason") or ""

    return str(reason).strip().lower()


def parse_json_tu_noi_dung(noi_dung: str) -> dict[str, Any]:
    """Chuyển chuỗi phản hồi LLM thành dict JSON (hỗ trợ cả JSON bọc trong ```json ... ```)."""
    cleaned = noi_dung.strip()

    # Nếu model trả JSON nằm trong khối markdown code fence thì rút phần JSON bên trong
    fence_match = _CODE_FENCE_PATTERN.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    parsed = json.loads(cleaned)

    # Bắt buộc JSON gốc phải là object (dict), không chấp nhận list trần hay chuỗi đơn
    if not isinstance(parsed, dict):
        raise ValueError("JSON đầu ra của Node 1 phải là một object (dict).")

    return parsed


def chuan_hoa_ket_qua_node1(
    parsed: dict[str, Any],
    max_items: int = 15,
    max_item_chars: int = 500,
) -> tuple[str, list[QueryItem], list[str]]:
    """Chuẩn hóa kết quả JSON từ LLM thành (context_anchor, query_items, sub_queries)."""
    # Lấy khung ngữ cảnh cố định; nếu None hoặc không phải chuỗi thì ép về ""
    context_anchor = str(parsed.get("context_anchor") or "").strip()

    # Hỗ trợ cả khóa mới "items" lẫn khóa cũ "sub_queries" để tương thích ngược
    raw_items = parsed.get("items")
    if raw_items is None:
        raw_items = parsed.get("sub_queries")

    if not isinstance(raw_items, list):
        raise ValueError("JSON đầu ra thiếu danh sách 'items' hợp lệ.")

    query_items: list[QueryItem] = []
    sub_queries: list[str] = []

    # Duyệt từng phần tử do LLM tách ra
    for entry in raw_items:
        # Nếu phần tử là dict {"text": ...} theo schema chuẩn
        if isinstance(entry, dict):
            raw_text = str(entry.get("text") or "").strip()
        # Nếu phần tử chỉ là chuỗi đơn
        else:
            raw_text = str(entry or "").strip()

        # Bỏ qua các dòng rỗng
        if not raw_text:
            continue

        # Giới hạn độ dài tối đa của mỗi câu hỏi con để tránh payload phình to
        if len(raw_text) > max_item_chars:
            # Cú pháp [:max_item_chars] cắt lấy từ vị trí 0 đến trước vị trí max_item_chars
            raw_text = raw_text[:max_item_chars].strip()

        # Đánh mã ổn định q1, q2, q3...
        item_id = f"q{len(query_items) + 1}"
        query_items.append(
            {
                "id": item_id,
                "text": raw_text,
                "origin": "ai",
            }
        )
        sub_queries.append(raw_text)

        # Dừng nếu đã đạt giới hạn số câu hỏi tối đa cho phép
        if len(query_items) >= max_items:
            break

    # Nếu không có câu hỏi hợp lệ nào sau chuẩn hóa thì báo lỗi
    if not query_items:
        raise ValueError("Model không trích xuất được câu hỏi con hợp lệ nào.")

    return (context_anchor, query_items, sub_queries)


def _tao_messages(system_prompt: str, user_query: str, recent_context_summary: str) -> list[tuple[str, str]]:
    """Đóng gói cặp tin nhắn (system, human) gửi tới model, bọc thẻ chống prompt injection."""
    # Nếu có tóm tắt ngữ cảnh ngắn từ lượt chat trước thì gắn kèm để hiểu câu hỏi nối tiếp
    if recent_context_summary.strip():
        human_content = (
            f"<recent_context>{recent_context_summary.strip()}</recent_context>\n"
            f"<user_query>{user_query}</user_query>"
        )
    else:
        human_content = f"<user_query>{user_query}</user_query>"

    return [
        ("system", system_prompt),
        ("human", human_content),
    ]


def _tao_meta(
    status: str,
    provider_used: str,
    model_used: str,
    fallback_triggered: bool,
    fallback_reason: str,
    total_count: int,
    truncated: bool,
    finish_reason: str,
    elapsed_ms: float,
    error_message: str = "",
) -> dict[str, Any]:
    """Tạo dict metadata thống nhất cho Node 1."""
    return {
        "status": status,
        "provider_used": provider_used,
        "model_used": model_used,
        "fallback_triggered": fallback_triggered,
        "fallback_reason": fallback_reason,
        "total_count": total_count,
        "truncated": truncated,
        "finish_reason": finish_reason,
        # Cú pháp :.1f làm tròn số mili-giây còn đúng 1 chữ số thập phân
        "elapsed_ms": float(f"{elapsed_ms:.1f}"),
        "error_message": error_message,
    }


def _goi_model_kem_fallback(
    messages: list[tuple[str, str]],
    model_cfg: dict[str, Any],
    fallback_cfg: dict[str, Any],
    max_tokens: int,
    llm_runner: Callable[..., Any] | None = None,
) -> tuple[Any, str, str, bool, str]:
    """Gọi model chính (OpenRouter) và CHỈ fallback sang DeepSeek khi quá timeout 15s.

    Trả về: (raw_response, provider_used, model_used, fallback_triggered, fallback_reason)
    """
    primary_provider = str(model_cfg.get("provider") or "openrouter")
    primary_model = str(model_cfg.get("model_name") or "")
    primary_timeout_sec = float(model_cfg.get("timeout_sec", 15))
    primary_key_env = str(model_cfg.get("api_key_env") or "OPENROUTER_API_KEY")

    # Hàm thực thi lần gọi model chính
    def call_primary():
        # Nếu có llm_runner truyền từ bộ test thì gọi mock runner thay vì gọi mạng thật
        if llm_runner is not None:
            return llm_runner("primary", model_cfg, messages, max_tokens)

        api_key = os.getenv(primary_key_env, "").strip()
        # Nếu chưa cấu hình biến môi trường API key cho model chính thì báo lỗi rõ ràng (KHÔNG fallback)
        if not api_key:
            raise RuntimeError(f"Thiếu biến môi trường {primary_key_env} cho model chính.")

        client = build_primary_client(model_cfg, api_key, max_tokens)
        return client.invoke(messages)

    try:
        # Bọc giới hạn thời gian cứng để chắc chắn mốc 15s được thực thi đúng
        response = goi_ham_co_timeout(call_primary, primary_timeout_sec)
        return (response, primary_provider, primary_model, False, "")
    except Exception as primary_err:
        # Kiểm tra có bật fallback và lỗi hiện tại có đúng là timeout hay không
        fallback_enabled = bool(fallback_cfg.get("enabled", False))
        la_loi_timeout = is_timeout_error(primary_err)

        # Nếu KHÔNG bật fallback hoặc KHÔNG phải lỗi timeout thì ném lỗi thẳng, không fallback bừa
        if not fallback_enabled or not la_loi_timeout:
            raise

        fallback_provider = str(fallback_cfg.get("provider") or "deepseek")
        fallback_model = str(fallback_cfg.get("model_name") or "deepseek-chat")
        fallback_timeout_sec = float(fallback_cfg.get("timeout_sec", 30))
        fallback_key_env = str(fallback_cfg.get("api_key_env") or "DEEPSEEK_API_KEY")

        # Hàm thực thi lần gọi model dự phòng DeepSeek Platform
        def call_fallback():
            if llm_runner is not None:
                return llm_runner("fallback", fallback_cfg, messages, max_tokens)

            api_key = os.getenv(fallback_key_env, "").strip()
            if not api_key:
                raise RuntimeError(
                    f"Model chính quá {primary_timeout_sec}s và thiếu biến môi trường "
                    f"{fallback_key_env} cho model dự phòng."
                )

            client = build_fallback_client(fallback_cfg, api_key, max_tokens)
            return client.invoke(messages)

        response = goi_ham_co_timeout(call_fallback, fallback_timeout_sec)
        return (
            response,
            "deepseek_fallback",
            fallback_model,
            True,
            f"primary_timeout_{primary_timeout_sec}s",
        )


def run_node(
    state: dict[str, Any],
    llm_runner: Callable[..., Any] | None = None,
    config_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph của Node 1 (1_nodeQueryRewrite).

    Tuân thủ RULES.md:
    - Không sửa trực tiếp dict state đầu vào.
    - Chỉ trả về partial dict update (KHÔNG dùng {**state, ...}).
    """
    start_time = time.perf_counter()

    # Bước 1: Load cấu hình riêng của Node 1 (ưu tiên config_override khi test bảo mật/timeout)
    if config_override is not None:
        config = config_override
    else:
        config = load_config()

    model_cfg = config.get("model") or {}
    fallback_cfg = config.get("fallback_model") or {}
    limits_cfg = config.get("limits") or {}

    max_query_chars = int(limits_cfg.get("max_user_query_chars", 4000))
    max_items = int(limits_cfg.get("max_list_items", 15))
    max_item_chars = int(limits_cfg.get("max_item_chars", 500))
    base_max_tokens = int(model_cfg.get("max_tokens", 2048))
    retry_cap_tokens = int(model_cfg.get("max_tokens_retry_cap", 4096))

    # Bước 2: Kiểm tra đầu vào câu hỏi gốc trước khi load prompt hay gọi LLM
    raw_query = state.get("user_query", "")
    hop_le, check_status, cleaned_query = kiem_tra_dau_vao(raw_query, max_chars=max_query_chars)

    # Nếu câu hỏi rỗng hoặc quá dài thì trả về ngay, không tốn token gọi model
    if not hop_le:
        elapsed_ms = (time.perf_counter() - start_time) * 1000
        return {
            "context_anchor": "",
            "query_items": [],
            "sub_queries": [],
            "node1_meta": _tao_meta(
                status=check_status,
                provider_used="none",
                model_used="",
                fallback_triggered=False,
                fallback_reason="",
                total_count=0,
                truncated=False,
                finish_reason="",
                elapsed_ms=elapsed_ms,
                error_message="Câu hỏi không hợp lệ (rỗng hoặc vượt quá giới hạn ký tự).",
            ),
        }

    # Bước 3: Load system prompt riêng của Node 1 và dựng tin nhắn đầu vào
    system_prompt = load_system_prompt()
    recent_summary = str(state.get("recent_context_summary") or "")
    messages = _tao_messages(system_prompt, cleaned_query, recent_summary)

    # Bước 4: Gọi model (OpenRouter -> fallback DeepSeek nếu quá 15s) và chống cắt token
    current_max_tokens = base_max_tokens
    provider_used = "none"
    model_used = ""
    fallback_triggered = False
    fallback_reason = ""
    finish_reason = ""
    truncated = False
    parsed: dict[str, Any] | None = None
    last_error = ""

    # Cho phép tối đa 2 lượt: lượt đầu với 2048 token, nếu bị cắt length thì nâng lên tối đa 4096
    for attempt in range(2):
        try:
            response, provider_used, model_used, attempt_fb, attempt_fb_reason = _goi_model_kem_fallback(
                messages=messages,
                model_cfg=model_cfg,
                fallback_cfg=fallback_cfg,
                max_tokens=current_max_tokens,
                llm_runner=llm_runner,
            )

            # Giữ lại cờ fallback nếu lượt bất kỳ đã từng phải chuyển sang DeepSeek
            if attempt_fb:
                fallback_triggered = True
                fallback_reason = attempt_fb_reason

            finish_reason = _lay_finish_reason(response)

            # Nếu finish_reason là "length" thì phản hồi đã bị cắt cụt do thiếu max_tokens
            if finish_reason == "length":
                truncated = True
                last_error = "Phản hồi bị cắt do chạm giới hạn max_tokens."
                # Nếu còn lượt thử lại và chưa chạm trần 4096 token thì tăng gấp đôi rồi thử lại
                if attempt == 0 and current_max_tokens < retry_cap_tokens:
                    current_max_tokens = min(current_max_tokens * 2, retry_cap_tokens)
                    continue
                break

            # Phân tích JSON và chuẩn hóa ngay để bắt cả lỗi schema
            noi_dung = _lay_chuoi_noi_dung(response)
            parsed = parse_json_tu_noi_dung(noi_dung)
            truncated = False
            break
        except Exception as err:
            last_error = str(err)
            # Không thử lại vòng lặp cắt token với các lỗi không phải length
            break

    elapsed_ms = (time.perf_counter() - start_time) * 1000

    # Nếu không thu được JSON hợp lệ (bị cắt token hoặc lỗi provider/auth/parse) thì trả lỗi rõ ràng
    if parsed is None:
        # Toán tử if/else rút gọn: ưu tiên status "truncated" nếu bị cắt token, ngược lại "llm_error"
        fail_status = "truncated" if truncated else "llm_error"
        return {
            "context_anchor": "",
            "query_items": [],
            "sub_queries": [],
            "node1_meta": _tao_meta(
                status=fail_status,
                provider_used=provider_used,
                model_used=model_used,
                fallback_triggered=fallback_triggered,
                fallback_reason=fallback_reason,
                total_count=0,
                truncated=truncated,
                finish_reason=finish_reason,
                elapsed_ms=elapsed_ms,
                error_message=last_error,
            ),
        }

    # Bước 5: Chuẩn hóa kết quả cuối cùng và chỉ trả về các khóa Node 1 cập nhật
    try:
        context_anchor, query_items, sub_queries = chuan_hoa_ket_qua_node1(
            parsed=parsed,
            max_items=max_items,
            max_item_chars=max_item_chars,
        )
    except Exception as parse_err:
        return {
            "context_anchor": "",
            "query_items": [],
            "sub_queries": [],
            "node1_meta": _tao_meta(
                status="llm_error",
                provider_used=provider_used,
                model_used=model_used,
                fallback_triggered=fallback_triggered,
                fallback_reason=fallback_reason,
                total_count=0,
                truncated=False,
                finish_reason=finish_reason,
                elapsed_ms=elapsed_ms,
                error_message=str(parse_err),
            ),
        }

    return {
        "context_anchor": context_anchor,
        "query_items": query_items,
        "sub_queries": sub_queries,
        "node1_meta": _tao_meta(
            status="ok",
            provider_used=provider_used,
            model_used=model_used,
            fallback_triggered=fallback_triggered,
            fallback_reason=fallback_reason,
            total_count=len(query_items),
            truncated=False,
            finish_reason=finish_reason or "stop",
            elapsed_ms=elapsed_ms,
        ),
    }


def ap_dung_chinh_sua_nguoi_dung(
    ai_items: list[QueryItem],
    user_payload: dict[str, Any],
    max_items: int = 15,
    max_item_chars: int = 500,
    max_note_chars: int = 1000,
) -> dict[str, Any]:
    """Xử lý quyết định từ UI đơn giản: sửa trực tiếp dòng, thêm/xóa, ghi chú, OK hoặc Hủy truy vấn."""
    action = str(user_payload.get("action") or "confirm").strip().lower()

    # Nếu người dùng bấm "Hủy truy vấn" thì dừng ngay, không ghi đè List và trả lại user_query cũ
    if action == "cancel":
        return {
            "review_action": "cancel",
            "user_note": "",
        }

    # Tạo bảng tra nhanh từ id -> dữ liệu gốc do AI sinh để nhận diện dòng nào bị người dùng sửa
    ai_by_id: dict[str, QueryItem] = {}
    for ai_item in ai_items:
        ai_by_id[str(ai_item["id"])] = ai_item

    raw_user_items = user_payload.get("items")
    # Nếu UI không gửi trường items thì giữ nguyên danh sách AI đã tạo
    if raw_user_items is None:
        raw_user_items = ai_items

    updated_items: list[QueryItem] = []
    updated_sub_queries: list[str] = []

    # Duyệt lần lượt từng dòng người dùng gửi lên từ UI
    for entry in raw_user_items:
        # Đọc nội dung và id từ dict dòng
        if isinstance(entry, dict):
            item_id = str(entry.get("id") or f"u{len(updated_items) + 1}").strip()
            text = str(entry.get("text") or "").strip()
        else:
            item_id = f"u{len(updated_items) + 1}"
            text = str(entry or "").strip()

        # Bỏ qua các dòng người dùng để trống
        if not text:
            continue

        # Giới hạn số ký tự tối đa mỗi dòng
        if len(text) > max_item_chars:
            # Cú pháp [:max_item_chars] cắt chuỗi về tối đa max_item_chars ký tự
            text = text[:max_item_chars].strip()

        # Xác định nguồn gốc (origin) để khóa bảo vệ dòng người dùng sửa/thêm
        if item_id in ai_by_id:
            original_item = ai_by_id[item_id]
            # Nếu text giống hệt bản AI tạo thì giữ origin "ai", khác thì đánh dấu "user_edited"
            if text == original_item["text"].strip():
                origin: Literal["ai", "user_edited", "user_added"] = "ai"
            else:
                origin = "user_edited"
        else:
            origin = "user_added"

        updated_items.append(
            {
                "id": item_id,
                "text": text,
                "origin": origin,
            }
        )
        updated_sub_queries.append(text)

        # Dừng khi đạt giới hạn tối đa số dòng
        if len(updated_items) >= max_items:
            break

    # Đọc và giới hạn ghi chú thêm cho AI (nếu người dùng có nhập)
    user_note = str(user_payload.get("user_note") or "").strip()
    if len(user_note) > max_note_chars:
        # Cú pháp [:max_note_chars] cắt ghi chú về tối đa max_note_chars ký tự
        user_note = user_note[:max_note_chars].strip()

    # Nếu mọi dòng đều rỗng và không có ghi chú thì báo lỗi để UI nhắc nhập ít nhất 1 ý
    if not updated_items and not user_note:
        raise ValueError("Cần ít nhất 1 câu hỏi hoặc ghi chú khi bấm OK.")

    return {
        "review_action": "confirm",
        "query_items": updated_items,
        "sub_queries": updated_sub_queries,
        "user_note": user_note,
    }


def review_list_node(state: dict[str, Any]) -> dict[str, Any]:
    """Node tạm dừng riêng biệt (Human-in-the-Loop) dùng interrupt() của LangGraph.

    Tách riêng khỏi run_node() để khi resume bằng Command(resume=...), LangGraph
    KHÔNG chạy lại lời gọi LLM ở run_node() (tránh tốn token và giữ nguyên bản đã duyệt).
    """
    from langgraph.types import interrupt

    meta = state.get("node1_meta") or {}
    # Nếu Node 1 gặp lỗi đầu vào/model thì không mở UI xác nhận, chuyển thẳng ra ngoài
    if meta.get("status") != "ok":
        return {"review_action": "cancel"}

    ai_items = state.get("query_items") or []

    # Payload gửi xuống UI đơn giản: List sửa trực tiếp + thêm câu hỏi + ghi chú + OK / Hủy truy vấn
    user_payload = interrupt(
        {
            "type": "node1_review_list",
            "user_query": state.get("user_query", ""),
            "items": ai_items,
            "max_items": 15,
            "max_item_chars": 500,
        }
    )

    return ap_dung_chinh_sua_nguoi_dung(ai_items=ai_items, user_payload=user_payload)


def build_node1_graph(
    checkpointer: Any = None,
    llm_runner: Callable[..., Any] | None = None,
    with_review: bool = False,
):
    """Dựng và compile StateGraph riêng cho Node 1 (hỗ trợ cả chế độ có/không có UI review)."""
    from langgraph.graph import StateGraph, START, END

    workflow = StateGraph(Node1State)

    # Hàm bọc truyền llm_runner tùy chọn khi test mock mà không làm thay đổi chữ ký node thật
    def node1_wrapper(state: Node1State) -> dict[str, Any]:
        return run_node(state, llm_runner=llm_runner)

    workflow.add_node("1_nodeQueryRewrite", node1_wrapper)
    workflow.add_edge(START, "1_nodeQueryRewrite")

    # Nếu bật chế độ kiểm thử Human-in-the-Loop (UI1) thì nối thêm node interrupt riêng biệt
    if with_review:
        workflow.add_node("1_nodeReviewList", review_list_node)
        workflow.add_edge("1_nodeQueryRewrite", "1_nodeReviewList")
        workflow.add_edge("1_nodeReviewList", END)
    else:
        workflow.add_edge("1_nodeQueryRewrite", END)

    # Nếu có truyền checkpointer (bắt buộc khi dùng interrupt) thì compile kèm checkpointer
    if checkpointer is not None:
        return workflow.compile(checkpointer=checkpointer)

    return workflow.compile()
