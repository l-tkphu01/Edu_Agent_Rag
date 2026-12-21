"""Node 1: 1_nodeQueryRewrite — tách câu hỏi gốc thành list nhu cầu tìm kiếm (giữ đúng ngữ cảnh).

- Chính: OpenRouter (deepseek/deepseek-v4.1-flash-1214, timeout 15s, max_retries=0).
- Dự phòng: DeepSeek Platform (deepseek-chat), CHỈ fallback khi model chính quá 15s chưa phản hồi.
- Không dùng tag/router (bước Retrieve sau dùng Cosine Similarity + BM25).
- Tuân thủ RULES.md: partial update dict chuẩn LangGraph, comment tiếng Việt đầy đủ.
"""

from pathlib import Path
from typing import Any, Callable, TypedDict
import os
import queue
import re
import sys
import threading
import time
import yaml

NODE_DIR = Path(__file__).resolve().parent
NODE_STEM = NODE_DIR.name  # Tên thư mục làm tiền tố chuẩn: "1_nodeQueryRewrite"
_AGENT_NODE_DIR = str(NODE_DIR.parent)

# Bảo đảm thư mục agent_node có trong sys.path khi module được nạp động qua importlib
if _AGENT_NODE_DIR not in sys.path:
    sys.path.insert(0, _AGENT_NODE_DIR)

from backend_utils import (
    escape_xml_tags,
    extract_ai_content,
    extract_json_object,
    is_timeout_error,
    is_transient_network_error,
    normalize_vn_text,
    phan_loai_intent_cau_hoi,
    validate_safe_url,
)

# Biểu thức nhận diện chuỗi có chứa ít nhất 1 chữ cái/chữ số hợp lệ (loại câu chỉ toàn dấu câu)
_CO_KY_TU_HOP_LE_RE = re.compile(r"[\wÀ-ỹ]")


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
    """Kiểm tra lỗi timeout thật theo lớp ngoại lệ (tránh dương tính giả từ HTTP 400 chứa từ 'timeout')."""
    return is_timeout_error(err)


def _la_loi_mang_tam_thoi(err: BaseException) -> bool:
    """Kiểm tra lỗi kết nối mạng / HTTP 5xx / 429 tạm thời để thử lại nhanh 1 lần trên model chính."""
    # Không gom lỗi timeout vào nhánh retry mạng để ưu tiên fallback đúng chính sách timeout_only
    if is_timeout_error(err):
        return False
    # Nhận diện nhanh các lỗi socket/httpx/502/503/529 thoáng qua từ helper dùng chung
    if is_transient_network_error(err):
        return True
    msg = str(err).lower()
    # Không bao giờ retry trên lỗi xác thực hoặc tham số sai phía client (400/401/403/404)
    if any(code in msg for code in ("400", "401", "403", "404", "invalid_api_key", "unauthorized")):
        return False
    # Cho phép retry 1 lần với lỗi quá tải tạm thời (429) hoặc lỗi máy chủ 500
    return any(hint in msg for hint in ("429", "too many requests", "http 500", "500 internal server error"))


def _tao_client(cfg: dict[str, Any], max_tokens: int):
    """Khởi tạo client LangChain theo đúng provider trong YAML sau khi kiểm tra URL an toàn."""
    # Kiểm tra URL đích an toàn bằng urlparse trước khi tạo client (chặn SSRF, file://, metadata IP)
    # Toán tử 'or ""' tránh None trước khi truyền vào validate_safe_url
    api_address = validate_safe_url(cfg.get("api_address") or "", field_name="api_address")

    # Toán tử 'or ""' đổi giá trị None thành chuỗi rỗng trước khi strip()
    api_key = (os.getenv(cfg.get("api_key_env") or "") or "").strip()
    # Chặn khởi tạo client nếu biến môi trường chứa API key đang trống
    if not api_key:
        raise RuntimeError(f"Thiếu biến môi trường {cfg.get('api_key_env')}.")

    timeout_sec = float(cfg.get("timeout_sec", 15))
    # Nhánh provider OpenRouter dùng ChatOpenRouter với timeout tính theo mili-giây
    if cfg.get("provider") == "openrouter":
        from langchain_openrouter import ChatOpenRouter
        kwargs: dict[str, Any] = {
            "model": cfg["model_name"],
            "base_url": api_address,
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
        api_base=api_address,
        api_key=api_key,
        temperature=float(cfg.get("temperature", 0.0)),
        max_tokens=int(max_tokens),
        top_p=float(cfg.get("top_p", 1.0)),
        timeout=timeout_sec,  # ChatDeepSeek tính timeout theo giây
        max_retries=int(cfg.get("max_retries", 1)),
        model_kwargs={"response_format": {"type": "json_object"}},
    )


def _goi_llm(
    messages: list[tuple[str, str]],
    model_cfg: dict,
    fallback_cfg: dict,
    max_tokens: int,
    llm_runner=None,
    *,
    force_fallback: bool = False,
    telemetry: dict[str, Any] | None = None,
):
    """Gọi OpenRouter (retry 1 lần khi lỗi mạng tạm thời); CHỈ fallback sang DeepSeek khi quá timeout."""
    # Toán tử 'or' lấy tên provider/model mặc định an toàn nếu YAML thiếu khóa
    primary_provider = str(model_cfg.get("provider") or "openrouter")
    primary_model = str(model_cfg.get("model_name") or "")
    fb_model = str(fallback_cfg.get("model_name") or "")

    def _cap_nhat_telemetry(prov: str, mdl: str, fb: bool) -> None:
        """Ghi nhận provider/model/cờ fallback gần nhất để bảo toàn telemetry ngay cả khi lỗi."""
        # Chỉ ghi khi caller truyền dict telemetry vào để giữ tương thích gọi trực tiếp
        if telemetry is not None:
            telemetry["provider"] = prov
            telemetry["model"] = mdl
            telemetry["fallback"] = fb

    def _chay_mot_model(role: str, cfg: dict[str, Any]):
        """Gọi llm_runner mock nếu có, ngược lại khởi tạo client thật và invoke."""
        # Nếu test truyền hàm giả lập thì gọi trực tiếp không tạo HTTP client
        if llm_runner is not None:
            return llm_runner(role, cfg, messages, max_tokens)
        return _tao_client(cfg, max_tokens).invoke(messages)

    def _chay_fallback():
        """Thực thi model dự phòng DeepSeek kèm timeout cứng và ghi telemetry fallback."""
        _cap_nhat_telemetry("deepseek_fallback", fb_model, True)
        # lambda bọc lời gọi model dự phòng không tham số cho daemon thread timeout
        res_fb = _goi_co_timeout(
            lambda: _chay_mot_model("fallback", fallback_cfg),
            float(fallback_cfg.get("timeout_sec", 30)),
        )
        return (res_fb, "deepseek_fallback", fb_model, True)

    # Nếu lượt trước đã phải fallback (VD: bị finish_reason='length') thì gọi thẳng fallback ở lượt nâng max_tokens
    if force_fallback and fallback_cfg.get("enabled"):
        return _chay_fallback()

    last_err: Exception | None = None
    # Cho phép thử lại nhanh 1 lần trên primary khi gặp lỗi mạng/5xx/429 thoáng qua
    for net_try in range(2):
        _cap_nhat_telemetry(primary_provider, primary_model, False)
        # Bắt lỗi từ model chính để phân loại retry mạng hay chuyển sang fallback timeout
        try:
            # lambda bọc lời gọi model chính không tham số cho daemon thread timeout
            res = _goi_co_timeout(
                lambda: _chay_mot_model("primary", model_cfg),
                float(model_cfg.get("timeout_sec", 15)),
            )
            return (res, primary_provider, primary_model, False)
        except Exception as err:
            last_err = err
            # Chỉ retry lần đầu nếu đúng là lỗi kết nối/quá tải tạm thời (không retry 400/401/timeout)
            if net_try == 0 and _la_loi_mang_tam_thoi(err):
                continue
            break

    # Không fallback nếu đang tắt fallback hoặc lỗi không phải timeout thật (VD: 400, 401, thiếu key)
    if last_err is None:
        raise RuntimeError("Không thể gọi model chính.")
    if not fallback_cfg.get("enabled") or not _la_loi_timeout(last_err):
        raise last_err
    return _chay_fallback()


def _lay_text_va_reason(res: Any) -> tuple[str, str]:
    """Đọc nội dung text (hỗ trợ cả AIMessage list block) và finish_reason bằng helper dùng chung."""
    return extract_ai_content(res)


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
    # Toán tử 'or {}' tránh lỗi khi YAML thiếu phần fallback_model hoặc limits
    model_cfg, fb_cfg, limits = cfg["model"], cfg.get("fallback_model") or {}, cfg.get("limits") or {}

    # Bước 1: Chuẩn hóa NFC + loại bỏ null byte/control/zero-width trước khi kiểm tra rỗng hoặc quá dài
    query = normalize_vn_text(state.get("user_query")).strip()
    # Chặn câu hỏi rỗng ngay trước khi gọi LLM để tiết kiệm token và tránh rác đầu vào
    if not query:
        return _ket_qua_loi("empty_input", start, err="Câu hỏi rỗng.")
    # Chặn câu hỏi vượt ngưỡng ký tự tối đa trong config
    if len(query) > int(limits.get("max_user_query_chars", 4000)):
        return _ket_qua_loi("too_long", start, err="Câu hỏi vượt giới hạn ký tự.")

    # Bước 2: Đóng gói prompt (vô hiệu hóa mọi biến thể thẻ XML nhạy cảm bằng helper dùng chung)
    safe_query = escape_xml_tags(query)
    raw_summary = normalize_vn_text(state.get("conversation_summary")).strip()
    summary_used = bool(raw_summary)
    max_summary_chars = int(limits.get("max_conversation_summary_chars", 1800))
    # Nếu State có tóm tắt hội thoại từ 10a_nodeChatHistory thì gắn trước <user_query> để nối ngữ cảnh
    if summary_used:
        # Cú pháp [:max_summary_chars] cắt gọn tóm tắt tránh vượt trần token đầu vào
        safe_summary = escape_xml_tags(raw_summary[:max_summary_chars].strip())
        human_content = f"<conversation_context>\n{safe_summary}\n</conversation_context>\n\n<user_query>\n{safe_query}\n</user_query>"
    else:
        human_content = f"<user_query>\n{safe_query}\n</user_query>"
    messages = [("system", load_system_prompt()), ("human", human_content)]
    max_tokens = int(model_cfg.get("max_tokens", 3072))
    retry_cap = int(model_cfg.get("max_tokens_retry_cap", 6144))
    max_items = int(limits.get("max_list_items", 5))
    max_item_chars = int(limits.get("max_item_chars", 500))
    max_user_edit_chars = int(limits.get("max_user_edit_chars", 150))

    # Bước 3: Gọi model (cho phép thử lại 1 lần nâng max_tokens lên retry_cap nếu bị cắt 'length')
    provider, model_name, used_fb = "none", "", False
    parsed: dict[str, Any] | None = None
    # Vòng lặp tối đa 2 lần gọi: lần đầu dùng max_tokens chuẩn, lần 2 nâng tối đa lên retry_cap
    for attempt in range(2):
        telemetry: dict[str, Any] = {}
        # Bắt lỗi mạng/timeout/giải mã JSON để luôn trả schema node1_meta ổn định
        try:
            res, provider, model_name, fb_flag = _goi_llm(
                messages,
                model_cfg,
                fb_cfg,
                max_tokens,
                llm_runner,
                force_fallback=used_fb,
                telemetry=telemetry,
            )
            # Phản ánh đúng trạng thái fallback của lượt gọi cuối cùng (không sinh mâu thuẫn provider/fallback)
            used_fb = fb_flag
            content, finish_reason = _lay_text_va_reason(res)
            # Nếu phản hồi bị cắt giữa chừng do hết max_tokens thì nâng trần 1 lần rồi gọi lại
            if finish_reason == "length":
                # Nếu còn lượt thử lại và chưa chạm trần retry_cap thì nhân đôi max_tokens rồi tiếp tục
                if attempt == 0 and max_tokens < retry_cap:
                    max_tokens = min(max_tokens * 2, retry_cap)
                    continue
                return _ket_qua_loi(
                    "truncated",
                    start,
                    provider,
                    model_name,
                    used_fb,
                    "Phản hồi bị cắt do thiếu max_tokens.",
                    conversation_summary_used=summary_used,
                )
            parsed = extract_json_object(content)
            break
        except Exception as err:
            # Giữ nguyên telemetry lượt gọi gần nhất ngay cả khi cả primary và fallback đều lỗi
            err_provider = str(telemetry.get("provider") or provider)
            err_model = str(telemetry.get("model") or model_name)
            # Toán tử if/else giữ cờ fallback thật từ telemetry nếu đã kích hoạt fallback
            err_fb = bool(telemetry["fallback"]) if "fallback" in telemetry else used_fb
            return _ket_qua_loi(
                "llm_error",
                start,
                err_provider,
                err_model,
                err_fb,
                str(err),
                conversation_summary_used=summary_used,
            )

    # Bước 4: Chuẩn hóa danh sách câu hỏi con (chỉ nhận chuỗi hợp lệ, khử trùng trước khi đếm/cắt trần)
    # Toán tử if/else chỉ đọc trường items khi parsed thực sự là dict
    raw_items = parsed.get("items") if isinstance(parsed, dict) else None
    # Báo lỗi schema nếu JSON phản hồi không có danh sách items
    if not isinstance(raw_items, list):
        return _ket_qua_loi(
            "llm_error",
            start,
            provider,
            model_name,
            used_fb,
            "JSON thiếu mảng 'items'.",
            conversation_summary_used=summary_used,
        )

    query_items: list[dict[str, str]] = []
    sub_queries: list[str] = []
    seen_keys: set[str] = set()
    valid_raw_count = 0
    # Duyệt từng phần tử AI sinh ra, kiểm tra đúng kiểu str, lọc rác dấu câu, khử trùng lặp và gắn intent chuẩn
    for entry in raw_items:
        raw_intent = None
        # Chỉ chấp nhận chuỗi thuần hoặc dict có khóa "text" kiểu str (không ép int/bool/list sang str)
        if isinstance(entry, dict):
            raw_text = entry.get("text")
            raw_intent = entry.get("intent")
        elif isinstance(entry, str):
            raw_text = entry
        else:
            continue
        # Bỏ qua nếu giá trị text không phải chuỗi
        if not isinstance(raw_text, str):
            continue

        text = normalize_vn_text(raw_text).strip()
        # Loại bỏ chuỗi rỗng hoặc chỉ toàn dấu câu / ký tự vô hình không mang nội dung tra cứu
        if not text or not _CO_KY_TU_HOP_LE_RE.search(text):
            continue

        # Khử trùng lặp (gộp khoảng trắng + không phân biệt chữ hoa/thường) TRƯỚC khi đếm và cắt max_items
        dedup_key = re.sub(r"\s+", " ", text).casefold()
        # Bỏ qua câu trùng ý đã xuất hiện trước đó
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        valid_raw_count += 1
        # Chỉ giữ tối đa max_items dòng trả ra UI nhưng vẫn đếm tổng để báo người dùng biết đã cắt bớt
        if len(query_items) < max_items:
            # Cú pháp [:max_item_chars] cắt từ ký tự đầu (0) đến trước vị trí max_item_chars
            text_cat = text[:max_item_chars].strip()
            item_intent = phan_loai_intent_cau_hoi(text_cat, llm_intent=raw_intent)
            query_items.append(
                {
                    "id": f"q{len(query_items) + 1}",
                    "text": text_cat,
                    "origin": "ai",
                    "intent": item_intent,
                }
            )
            sub_queries.append(text_cat)

    # Nếu không thu được câu hỏi pháp luật hợp lệ nào thì trả no_legal_query thay vì lỗi kỹ thuật
    if not query_items:
        return _ket_qua_loi(
            "no_legal_query",
            start,
            provider,
            model_name,
            used_fb,
            "Tôi chưa phân tích được câu hỏi pháp luật giáo dục cần tra cứu, vui lòng nhập rõ ràng hơn.",
            conversation_summary_used=summary_used,
        )

    raw_anchor = parsed.get("context_anchor")
    # Toán tử if/else chỉ chấp nhận context_anchor kiểu chuỗi (tránh biến list/dict thành chuỗi repr)
    context_anchor = normalize_vn_text(raw_anchor).strip() if isinstance(raw_anchor, str) else ""
    truncated_item_count = max(0, valid_raw_count - len(query_items))
    # Cú pháp :.1f làm tròn thời gian chạy còn đúng 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "context_anchor": context_anchor,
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
            "conversation_summary_used": summary_used,
        },
    }


def ap_dung_chinh_sua_nguoi_dung(
    ai_items: list[dict[str, str]],
    user_payload: dict[str, Any],
    max_items: int | None = None,
    max_item_chars: int | None = None,
    max_user_edit_chars: int | None = None,
    max_user_note_chars: int | None = None,
) -> dict[str, Any]:
    """Xử lý chỉnh sửa trực tiếp List, thêm mục, OK hoặc Hủy truy vấn từ UI theo limits trong config YAML."""
    # Bảo vệ sớm khi payload người dùng không đúng cấu trúc dict (VD: None, list, str)
    if not isinstance(user_payload, dict):
        raise ValueError("Dữ liệu phản hồi người dùng (user_payload) phải là dict hợp lệ.")

    raw_action = user_payload.get("action")
    # Kiểm tra kiểu hành động: chỉ chấp nhận None (mặc định confirm) hoặc chuỗi
    if raw_action is not None and not isinstance(raw_action, str):
        raise ValueError("Trường 'action' phải là chuỗi ('confirm' hoặc 'cancel').")
    # Toán tử 'or "confirm"' gán mặc định confirm khi action bị bỏ trống hoặc None
    action = normalize_vn_text(raw_action or "confirm").strip().lower() or "confirm"
    # Từ chối mọi hành động lạ để tránh ép nhầm 'reject'/'abort' thành confirm
    if action not in {"confirm", "cancel"}:
        raise ValueError(f"Hành động '{action}' không hợp lệ (chỉ chấp nhận 'confirm' hoặc 'cancel').")
    # Nếu người dùng bấm Hủy thì trả sạch trạng thái cancel và xóa trắng user_note
    if action == "cancel":
        return {"review_action": "cancel", "user_note": ""}

    # Đọc trực tiếp giới hạn từ config Node 1 nếu caller không truyền ghi đè
    # Toán tử 'or {}' phòng trường hợp file YAML không khai báo mục limits
    limits = load_config().get("limits") or {}
    # Gán từng giới hạn mặc định từ YAML nếu tham số truyền vào đang là None
    if max_items is None:
        max_items = int(limits.get("max_list_items", 5))
    if max_item_chars is None:
        max_item_chars = int(limits.get("max_item_chars", 500))
    if max_user_edit_chars is None:
        max_user_edit_chars = int(limits.get("max_user_edit_chars", 150))
    if max_user_note_chars is None:
        max_user_note_chars = int(limits.get("max_user_note_chars", 1000))

    # Xác thực danh sách ai_items đầu vào để tránh KeyError/AttributeError khi dữ liệu sai cấu trúc
    if not isinstance(ai_items, list):
        raise ValueError("Danh sách ai_items phải là kiểu list.")

    # Tạo dict tra cứu nhanh id -> text và id -> intent gốc của AI để đánh dấu dòng giữ nguyên, sửa hay tự thêm
    ai_map: dict[str, str] = {}
    ai_intent_map: dict[str, str] = {}
    # Duyệt kiểm tra từng phần tử gốc từ AI
    for item in ai_items:
        # Chặn phần tử không phải dict trong ai_items
        if not isinstance(item, dict):
            raise ValueError("Mỗi phần tử trong ai_items phải là dict.")
        ai_id_raw = item.get("id")
        ai_text_raw = item.get("text")
        # Chặn phần tử thiếu id hoặc text không phải chuỗi (tránh KeyError/AttributeError)
        if not isinstance(ai_id_raw, str) or not ai_id_raw.strip():
            raise ValueError("Mỗi phần tử trong ai_items phải có khóa 'id' kiểu chuỗi hợp lệ.")
        if not isinstance(ai_text_raw, str):
            raise ValueError("Mỗi phần tử trong ai_items phải có khóa 'text' kiểu chuỗi hợp lệ.")
        clean_id = ai_id_raw.strip()
        clean_text = normalize_vn_text(ai_text_raw).strip()
        ai_map[clean_id] = clean_text
        ai_intent_map[clean_id] = phan_loai_intent_cau_hoi(clean_text, llm_intent=item.get("intent"))

    # Phân biệt rõ items=None (kế thừa ai_items) với items=[] (người dùng chủ động xóa sạch list)
    payload_items = user_payload.get("items")
    # Nếu người dùng không gửi trường items thì mới kế thừa ai_items gốc
    if payload_items is None:
        raw_items = ai_items
    elif isinstance(payload_items, list):
        raw_items = payload_items
    else:
        raise ValueError("Trường 'items' trong user_payload phải là danh sách.")

    updated_items: list[dict[str, str]] = []
    sub_queries: list[str] = []
    used_ids: set[str] = set()
    auto_idx = 1

    # Duyệt từng mục người dùng xác nhận/chỉnh sửa và kiểm tra chặt giới hạn
    for entry in raw_items:
        # Kiểm tra giới hạn số lượng TRƯỚC khi xử lý/thêm (sửa lỗi off-by-one khi max_items <= 0)
        if len(updated_items) >= max_items:
            break
        # Chặn phần tử sai kiểu (VD: str hoặc None) thay vì crash AttributeError
        if not isinstance(entry, dict):
            raise ValueError("Mỗi mục trong 'items' phải là dict hợp lệ.")

        raw_text_val = entry.get("text")
        # Chỉ chấp nhận text kiểu chuỗi hoặc None (rỗng)
        if raw_text_val is not None and not isinstance(raw_text_val, str):
            raise ValueError("Trường 'text' của mỗi mục phải là chuỗi.")
        # Toán tử 'or ""' đổi None thành chuỗi rỗng trước khi chuẩn hóa
        raw_text = normalize_vn_text(raw_text_val or "").strip()
        # Bỏ qua mục rỗng sau khi làm sạch khoảng trắng
        if not raw_text:
            continue

        raw_id_val = entry.get("id")
        # Chỉ chấp nhận id kiểu chuỗi hoặc None
        if raw_id_val is not None and not isinstance(raw_id_val, str):
            raise ValueError("Trường 'id' của mỗi mục phải là chuỗi.")
        # Xóa trắng id TRƯỚC khi quyết định dùng id gốc hay cấp tự động u<n> (tránh sinh id="")
        cleaned_id = normalize_vn_text(raw_id_val or "").strip()
        # Nếu id rỗng hoặc đã bị dùng ở mục trước thì cấp mới mã u<n> chưa trùng
        if cleaned_id and cleaned_id not in used_ids:
            item_id = cleaned_id
        else:
            # Tăng dần chỉ số tự động đến khi tìm được mã u<n> chưa có trong used_ids và ai_map
            while f"u{auto_idx}" in used_ids or f"u{auto_idx}" in ai_map:
                auto_idx += 1
            item_id = f"u{auto_idx}"
            auto_idx += 1
        used_ids.add(item_id)

        # Toán tử if/else rút gọn: xác định dòng do AI giữ nguyên, user sửa hay user tự thêm
        origin = ("ai" if raw_text == ai_map[item_id] else "user_edited") if item_id in ai_map else "user_added"
        # Chống chèn prompt dài: chỉ khóa cứng max_user_edit_chars với dòng người dùng tự sửa hoặc thêm mới
        if origin != "ai" and len(raw_text) > max_user_edit_chars:
            raise ValueError(
                f"Mỗi yêu cầu tự sửa hoặc thêm mới tối đa {max_user_edit_chars} ký tự (hiện có {len(raw_text)} ký tự)."
            )
        # Cú pháp [:max_item_chars] cắt an toàn theo giới hạn câu AI tối đa
        text = raw_text[:max_item_chars]
        # Giữ intent gốc của AI nếu user không sửa chữ; ngược lại tự phân loại lại theo nội dung mới nhất
        hint_intent = ai_intent_map.get(item_id) if origin == "ai" else entry.get("intent")
        item_intent = phan_loai_intent_cau_hoi(text, llm_intent=hint_intent)
        updated_items.append({"id": item_id, "text": text, "origin": origin, "intent": item_intent})
        sub_queries.append(text)

    raw_note = user_payload.get("user_note")
    # Kiểm tra kiểu ghi chú bổ sung
    if raw_note is not None and not isinstance(raw_note, str):
        raise ValueError("Trường 'user_note' phải là chuỗi.")
    # Toán tử 'or ""' đổi None thành chuỗi rỗng trước khi chuẩn hóa
    user_note = normalize_vn_text(raw_note or "").strip()
    # Thực thi nghiêm ngặt giới hạn max_user_note_chars từ config YAML
    if len(user_note) > max_user_note_chars:
        raise ValueError(
            f"Ghi chú bổ sung tối đa {max_user_note_chars} ký tự (hiện có {len(user_note)} ký tự)."
        )
    # Yêu cầu phải có ít nhất 1 câu hỏi hoặc ghi chú khi bấm xác nhận OK
    if not updated_items and not user_note:
        raise ValueError("Cần ít nhất 1 câu hỏi hoặc ghi chú khi bấm OK.")

    return {"review_action": "confirm", "query_items": updated_items, "sub_queries": sub_queries, "user_note": user_note}


def review_list_node(state: dict[str, Any]) -> dict[str, Any]:
    """Node interrupt() tách riêng để khi người dùng bấm OK/Hủy KHÔNG gọi lại LLM ở run_node."""
    from langgraph.types import interrupt

    # Toán tử 'or {}' tránh lỗi khi node1_meta chưa tồn tại trong state
    if (state.get("node1_meta") or {}).get("status") != "ok":
        # Luôn reset user_note về rỗng để không rò rỉ ghi chú từ lượt trước trên cùng thread_id
        return {"review_action": "cancel", "user_note": ""}

    # Toán tử 'or []' đổi None thành list rỗng trước khi gửi sang UI xác nhận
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
