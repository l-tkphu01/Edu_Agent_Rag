"""Node 1: 1_nodeQueryRewrite — tách câu hỏi gốc thành list nhu cầu tìm kiếm (giữ đúng ngữ cảnh).

- Chính: OpenRouter (deepseek/deepseek-v4.1-flash-1214, timeout 15s, max_retries=0).
- Dự phòng: DeepSeek Platform (deepseek-chat), CHỈ fallback khi model chính quá 15s chưa phản hồi.
- Không dùng tag/router (bước Retrieve sau dùng Cosine Similarity + BM25).
- Tuân thủ RULES.md: partial update dict chuẩn LangGraph, comment tiếng Việt đầy đủ.
"""

from pathlib import Path
from typing import Any, Callable, TypedDict
import json
import os
import queue
import re
import threading
import time
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tên thư mục làm tiền tố chuẩn: "1_nodeQueryRewrite"


class Node1State(TypedDict, total=False):
    """Các khóa State chuẩn LangGraph mà Node 1 đọc vào và trả cập nhật."""

    user_query: str
    conversation_summary: str
    context_anchor: str
    query_items: list[dict[str, str]]
    sub_queries: list[str]
    user_note: str
    review_action: str
    node1_meta: dict[str, Any]


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của Node 1 từ file 1_nodeQueryRewrite.config.yaml."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def load_system_prompt() -> str:
    """Đọc system prompt từ file 1_nodeQueryRewrite.prompt.md."""
    prompt_path = NODE_DIR / f"{NODE_STEM}.prompt.md"
    # Báo lỗi rõ nếu thiếu file system prompt để tránh chạy với prompt rỗng
    if not prompt_path.exists():
        raise FileNotFoundError(f"Thiếu file {prompt_path.name} trong thư mục node.")
    return prompt_path.read_text(encoding="utf-8")


def _goi_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy hàm với giới hạn thời gian cứng bằng daemon thread (tránh treo Python khi thoát)."""
    hop_ket_qua: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _chay() -> None:
        """Thực thi hàm mục tiêu trong thread riêng và đẩy kết quả/lỗi vào hàng đợi."""
        try:
            hop_ket_qua.put((True, fn()))
        except BaseException as err:
            hop_ket_qua.put((False, err))

    threading.Thread(target=_chay, daemon=True).start()
    try:
        thanh_cong, du_lieu = hop_ket_qua.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"Model quá thời gian phản hồi ({timeout_sec}s).")

    # Nếu thành công thì trả kết quả, nếu lỗi thì ném lại đúng lỗi gốc
    if thanh_cong:
        return du_lieu
    raise du_lieu


def _la_loi_timeout(err: BaseException) -> bool:
    """Kiểm tra lỗi có phải timeout không (chỉ fallback sang DeepSeek khi hàm này True)."""
    if isinstance(err, TimeoutError):
        return True
    # Gộp kiểm tra tên lớp lỗi và thông báo lỗi chứa chữ "timeout"
    ten_va_msg = f"{type(err).__name__} {err}".lower()
    return "timeout" in ten_va_msg or "timed out" in ten_va_msg


def _tao_client(cfg: dict[str, Any], max_tokens: int):
    """Khởi tạo client LangChain theo đúng provider trong YAML (OpenRouter dùng ms, DeepSeek dùng s)."""
    # Toán tử 'or ""' đổi giá trị None thành chuỗi rỗng trước khi strip()
    api_key = (os.getenv(cfg.get("api_key_env") or "") or "").strip()
    if not api_key:
        raise RuntimeError(f"Thiếu biến môi trường {cfg.get('api_key_env')}.")

    timeout_sec = float(cfg.get("timeout_sec", 15))
    if cfg.get("provider") == "openrouter":
        from langchain_openrouter import ChatOpenRouter
        kwargs: dict[str, Any] = {
            "model": cfg["model_name"],
            "base_url": cfg["api_address"],
            "api_key": api_key,
            "temperature": float(cfg.get("temperature", 0.0)),
            "max_tokens": int(max_tokens),
            "top_p": float(cfg.get("top_p", 1.0)),
            "timeout": int(timeout_sec * 1000),  # ChatOpenRouter tính timeout theo mili-giây
            "max_retries": int(cfg.get("max_retries", 0)),  # Giữ 0 để không vượt mốc 15s
            "model_kwargs": {"response_format": {"type": "json_object"}},
        }
        # Truyền trực tiếp reasoning={"enabled": False} để tắt thinking ngầm trên OpenRouter
        if "reasoning_enabled" in cfg:
            kwargs["reasoning"] = {"enabled": bool(cfg["reasoning_enabled"])}
        return ChatOpenRouter(**kwargs)  # Unpacking kwargs theo cấu hình YAML

    from langchain_deepseek import ChatDeepSeek
    return ChatDeepSeek(
        model=cfg["model_name"],
        api_base=cfg["api_address"],
        api_key=api_key,
        temperature=float(cfg.get("temperature", 0.0)),
        max_tokens=int(max_tokens),
        top_p=float(cfg.get("top_p", 1.0)),
        timeout=timeout_sec,  # ChatDeepSeek tính timeout theo giây
        max_retries=int(cfg.get("max_retries", 1)),
        model_kwargs={"response_format": {"type": "json_object"}},
    )


def _goi_llm(messages: list[tuple[str, str]], model_cfg: dict, fallback_cfg: dict, max_tokens: int, llm_runner=None):
    """Gọi OpenRouter; CHỈ fallback sang DeepSeek Platform khi quá timeout 15s."""
    def _chay_mot_model(role: str, cfg: dict[str, Any]):
        """Gọi llm_runner mock nếu có, ngược lại khởi tạo client thật và invoke."""
        if llm_runner is not None:
            return llm_runner(role, cfg, messages, max_tokens)
        return _tao_client(cfg, max_tokens).invoke(messages)

    try:
        # lambda bọc lời gọi model chính không tham số cho daemon thread timeout
        res = _goi_co_timeout(lambda: _chay_mot_model("primary", model_cfg), float(model_cfg.get("timeout_sec", 15)))
        return (res, model_cfg.get("provider", "openrouter"), model_cfg["model_name"], False)
    except Exception as err:
        # Không fallback nếu đang tắt fallback hoặc lỗi không phải timeout (VD: 401, thiếu key)
        if not fallback_cfg.get("enabled") or not _la_loi_timeout(err):
            raise
        # lambda bọc lời gọi model dự phòng không tham số cho daemon thread timeout
        res = _goi_co_timeout(lambda: _chay_mot_model("fallback", fallback_cfg), float(fallback_cfg.get("timeout_sec", 30)))
        return (res, "deepseek_fallback", fallback_cfg["model_name"], True)


def _lay_text_va_reason(res: Any) -> tuple[str, str]:
    """Đọc nội dung JSON và finish_reason từ AIMessage hoặc dict mock."""
    if isinstance(res, dict):
        meta = res.get("response_metadata") or {}
        return (str(res.get("content") or ""), str(res.get("finish_reason") or meta.get("finish_reason") or "").lower())
    meta = getattr(res, "response_metadata", None) or {}
    return (str(getattr(res, "content", "") or ""), str(meta.get("finish_reason") or "").lower())


def _ket_qua_loi(
    status: str,
    start: float,
    provider: str = "none",
    model: str = "",
    fallback: bool = False,
    err: str = "",
    conversation_summary_used: bool = False,
) -> dict[str, Any]:
    """Tạo dict trả về gọn khi đầu vào không hợp lệ, ngoài phạm vi hoặc model lỗi."""
    # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "context_anchor": "",
        "query_items": [],
        "sub_queries": [],
        "node1_meta": {
            "status": status,
            "provider": provider,
            "model": model,
            "fallback": fallback,
            "elapsed_ms": elapsed_ms,
            "error": err,
            "conversation_summary_used": bool(conversation_summary_used),
        },
    }


def run_node(state: dict[str, Any], llm_runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph của Node 1 — chỉ trả về partial dict update."""
    start = time.perf_counter()
    cfg = load_config()
    model_cfg, fb_cfg, limits = cfg["model"], cfg.get("fallback_model") or {}, cfg.get("limits") or {}

    # Bước 1: Kiểm tra câu hỏi đầu vào (chặn rỗng hoặc quá dài trước khi tốn token)
    query = str(state.get("user_query") or "").strip()
    if not query:
        return _ket_qua_loi("empty_input", start, err="Câu hỏi rỗng.")
    if len(query) > int(limits.get("max_user_query_chars", 4000)):
        return _ket_qua_loi("too_long", start, err="Câu hỏi vượt giới hạn ký tự.")

    # Bước 2: Đóng gói prompt (vô hiệu hóa thẻ đóng/mở giả để phòng thủ thoát khung dữ liệu / prompt injection)
    def _thoat_the_xml(van_ban: str) -> str:
        """Mã hóa HTML các thẻ XML khung dữ liệu giả để giữ ranh giới dữ liệu an toàn."""
        # lambda đổi dấu < > thành thực thể HTML an toàn ngay tại thẻ khớp
        return re.sub(
            r"(?i)(</?(?:user_query|conversation_context)(?:\s[^>]*)?>)",
            lambda m: m.group(1).replace("<", "&lt;").replace(">", "&gt;"),  # Thay < > tại thẻ khớp
            van_ban,
        )

    safe_query = _thoat_the_xml(query)
    raw_summary = str(state.get("conversation_summary") or "").strip()
    max_summary_chars = int(limits.get("max_conversation_summary_chars", 1800))
    # Nếu State có tóm tắt hội thoại từ 10a_nodeChatHistory thì gắn trước <user_query> để nối ngữ cảnh
    if raw_summary:
        # Cú pháp [:max_summary_chars] cắt gọn tóm tắt tránh vượt trần token đầu vào
        safe_summary = _thoat_the_xml(raw_summary[:max_summary_chars].strip())
        human_content = f"<conversation_context>\n{safe_summary}\n</conversation_context>\n\n<user_query>\n{safe_query}\n</user_query>"
    else:
        human_content = f"<user_query>\n{safe_query}\n</user_query>"
    messages = [("system", load_system_prompt()), ("human", human_content)]
    max_tokens = int(model_cfg.get("max_tokens", 2048))
    retry_cap = int(model_cfg.get("max_tokens_retry_cap", 4096))
    max_items = int(limits.get("max_list_items", 5))
    max_item_chars = int(limits.get("max_item_chars", 500))
    max_user_edit_chars = int(limits.get("max_user_edit_chars", 150))

    # Bước 3: Gọi model (cho phép thử lại 1 lần nâng max_tokens lên 4096 nếu bị cắt 'length')
    provider, model_name, used_fb = "none", "", False
    parsed: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            res, provider, model_name, fb_flag = _goi_llm(messages, model_cfg, fb_cfg, max_tokens, llm_runner)
            used_fb = used_fb or fb_flag
            content, finish_reason = _lay_text_va_reason(res)
            if finish_reason == "length":
                # Nếu còn lượt thử lại và chưa chạm trần 4096 token thì nhân đôi max_tokens rồi gọi lại
                if attempt == 0 and max_tokens < retry_cap:
                    max_tokens = min(max_tokens * 2, retry_cap)
                    continue
                return _ket_qua_loi("truncated", start, provider, model_name, used_fb, "Phản hồi bị cắt do thiếu max_tokens.")
            parsed = json.loads(content)
            break
        except Exception as err:
            return _ket_qua_loi("llm_error", start, provider, model_name, used_fb, str(err))

    # Bước 4: Chuẩn hóa danh sách câu hỏi con (mỗi dòng có id và origin="ai")
    raw_items = parsed.get("items") if isinstance(parsed, dict) else None
    if not isinstance(raw_items, list):
        return _ket_qua_loi("llm_error", start, provider, model_name, used_fb, "JSON thiếu mảng 'items'.")

    query_items: list[dict[str, str]] = []
    sub_queries: list[str] = []
    valid_raw_count = 0
    for entry in raw_items:
        # Toán tử if/else rút gọn: lấy trường "text" nếu phần tử là dict, ngược lại ép thẳng sang chuỗi
        text = str((entry.get("text") if isinstance(entry, dict) else entry) or "").strip()
        if not text:
            continue
        valid_raw_count += 1
        # Chỉ giữ tối đa max_items dòng trả ra UI nhưng vẫn đếm tổng để báo người dùng biết đã cắt bớt
        if len(query_items) < max_items:
            # Cú pháp [:max_item_chars] cắt từ ký tự đầu (0) đến trước vị trí max_item_chars
            text = text[:max_item_chars].strip()
            query_items.append({"id": f"q{len(query_items) + 1}", "text": text, "origin": "ai"})
            sub_queries.append(text)

    if not query_items:
        # Phân biệt rõ câu hỏi ngoài phạm vi/phi pháp lý (items=[]) với lỗi kỹ thuật LLM
        return _ket_qua_loi(
            "no_legal_query",
            start,
            provider,
            model_name,
            used_fb,
            "Tôi chưa phân tích được câu hỏi pháp luật giáo dục cần tra cứu, vui lòng nhập rõ ràng hơn.",
            conversation_summary_used=bool(raw_summary),
        )

    truncated_item_count = max(0, valid_raw_count - len(query_items))
    # Cú pháp :.1f làm tròn thời gian chạy còn đúng 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "context_anchor": str(parsed.get("context_anchor") or "").strip(),
        "query_items": query_items,
        "sub_queries": sub_queries,
        "node1_meta": {
            "status": "ok",
            "provider": provider,
            "model": model_name,
            "fallback": used_fb,
            "elapsed_ms": elapsed_ms,
            "max_list_items": max_items,
            "max_user_edit_chars": max_user_edit_chars,
            "raw_item_count": valid_raw_count,
            "truncated_item_count": truncated_item_count,
            "conversation_summary_used": bool(raw_summary),
        },
    }


def ap_dung_chinh_sua_nguoi_dung(
    ai_items: list[dict[str, str]],
    user_payload: dict[str, Any],
    max_items: int | None = None,
    max_item_chars: int | None = None,
    max_user_edit_chars: int | None = None,
) -> dict[str, Any]:
    """Xử lý chỉnh sửa trực tiếp List, thêm mục, OK hoặc Hủy truy vấn từ UI theo limits trong config YAML."""
    if str(user_payload.get("action") or "confirm").lower() == "cancel":
        return {"review_action": "cancel", "user_note": ""}

    # Đọc trực tiếp giới hạn từ config Node 1 nếu caller không truyền ghi đè
    limits = load_config().get("limits") or {}
    if max_items is None:
        max_items = int(limits.get("max_list_items", 5))
    if max_item_chars is None:
        max_item_chars = int(limits.get("max_item_chars", 500))
    if max_user_edit_chars is None:
        max_user_edit_chars = int(limits.get("max_user_edit_chars", 150))

    # Tạo dict tra cứu nhanh id -> text gốc của AI để đánh dấu dòng user sửa hay tự thêm
    ai_map = {item["id"]: item["text"].strip() for item in ai_items}
    updated_items: list[dict[str, str]] = []
    sub_queries: list[str] = []

    for entry in (user_payload.get("items") or ai_items):
        item_id = str(entry.get("id") or f"u{len(updated_items) + 1}").strip()
        raw_text = str(entry.get("text") or "").strip()
        if not raw_text:
            continue
        # Toán tử if/else rút gọn: xác định dòng do AI giữ nguyên, user sửa hay user tự thêm
        origin = ("ai" if raw_text == ai_map[item_id] else "user_edited") if item_id in ai_map else "user_added"
        # Chống chèn prompt dài: chỉ khóa cứng max_user_edit_chars với dòng người dùng tự sửa hoặc thêm mới
        if origin != "ai" and len(raw_text) > max_user_edit_chars:
            raise ValueError(
                f"Mỗi yêu cầu tự sửa hoặc thêm mới tối đa {max_user_edit_chars} ký tự (hiện có {len(raw_text)} ký tự)."
            )
        text = raw_text[:max_item_chars]  # Cắt an toàn theo giới hạn câu AI
        updated_items.append({"id": item_id, "text": text, "origin": origin})
        sub_queries.append(text)
        if len(updated_items) >= max_items:
            break

    user_note = str(user_payload.get("user_note") or "").strip()
    if not updated_items and not user_note:
        raise ValueError("Cần ít nhất 1 câu hỏi hoặc ghi chú khi bấm OK.")

    return {"review_action": "confirm", "query_items": updated_items, "sub_queries": sub_queries, "user_note": user_note}


def review_list_node(state: dict[str, Any]) -> dict[str, Any]:
    """Node interrupt() tách riêng để khi người dùng bấm OK/Hủy KHÔNG gọi lại LLM ở run_node."""
    from langgraph.types import interrupt

    if (state.get("node1_meta") or {}).get("status") != "ok":
        return {"review_action": "cancel"}

    ai_items = state.get("query_items") or []
    user_payload = interrupt({"type": "node1_review_list", "user_query": state.get("user_query", ""), "items": ai_items})
    return ap_dung_chinh_sua_nguoi_dung(ai_items, user_payload)


def build_node1_graph(checkpointer: Any = None, llm_runner: Callable[..., Any] | None = None, with_review: bool = False):
    """Dựng StateGraph riêng cho Node 1 (có thể bật with_review=True để kiểm thử interrupt/resume)."""
    from langgraph.graph import StateGraph, START, END

    workflow = StateGraph(Node1State)
    # lambda truyền thêm llm_runner vào run_node khi biên dịch graph
    workflow.add_node("1_nodeQueryRewrite", lambda s: run_node(s, llm_runner=llm_runner))
    workflow.add_edge(START, "1_nodeQueryRewrite")

    if with_review:
        workflow.add_node("1_nodeReviewList", review_list_node)
        workflow.add_edge("1_nodeQueryRewrite", "1_nodeReviewList")
        workflow.add_edge("1_nodeReviewList", END)
    else:
        workflow.add_edge("1_nodeQueryRewrite", END)

    # Toán tử if/else rút gọn: gắn checkpointer nếu caller truyền vào
    return workflow.compile(checkpointer=checkpointer) if checkpointer is not None else workflow.compile()
