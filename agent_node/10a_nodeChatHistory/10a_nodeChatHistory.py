"""Node 10a: 10a_nodeChatHistory — tóm tắt toàn bộ nội dung hội thoại và lưu vào State.

Luồng thực thi:
- Chỉ chạy SAU khi 10c_nodeDoneTaskList xác nhận `all_list_done == True` (và không phải 'cancel').
- Gộp `conversation_summary` cũ trong State + toàn bộ cặp câu hỏi / kết luận / trích dẫn lượt mới
  thành bản tóm tắt tích lũy ngắn gọn bằng OpenRouter DeepSeek (reasoning_enabled=false).
- Lưu `conversation_summary` trực tiếp vào State (được MemorySaver giữ theo thread_id)
  để khi người dùng hỏi lượt tiếp theo, `1_nodeQueryRewrite` tự động nhận ngữ cảnh nối tiếp.
- Nếu LLM lỗi/timeout: GIỮ NGUYÊN `conversation_summary` cũ (không xóa mất trí nhớ phiên) và báo lỗi trung thực.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
import json
import os
import queue
import re
import threading
import time
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo tên thư mục: "10a_nodeChatHistory"
PROJECT_ROOT = NODE_DIR.parent.parent  # Đi lên 2 cấp từ agent_node/10a_nodeChatHistory về gốc dự án
_VN_TZ = timezone(timedelta(hours=7))

# Biểu thức chính quy thoát thẻ XML nguồn giả, chặn Indirect Prompt Injection
_INJECTION_TAGS_RE = re.compile(
    r"(?i)(</?(?:previous_conversation_summary|current_turn_qa)(?:\s[^>]*)?>)"
)


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của node 10a_nodeChatHistory."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def load_system_prompt() -> str:
    """Đọc system prompt từ 10a_nodeChatHistory.prompt.md."""
    prompt_path = NODE_DIR / f"{NODE_STEM}.prompt.md"
    if not prompt_path.exists():
        raise FileNotFoundError(f"Thiếu file {prompt_path.name} trong thư mục node.")
    return prompt_path.read_text(encoding="utf-8")


def _thoat_the_xml_gia(van_ban: str) -> str:
    """Mã hóa HTML các thẻ đóng/mở giả để phòng thủ Indirect Prompt Injection."""
    return _INJECTION_TAGS_RE.sub(
        # lambda đổi dấu < > sang thực thể HTML an toàn ngay tại đoạn khớp
        lambda m: m.group(1).replace("<", "&lt;").replace(">", "&gt;"),
        str(van_ban or ""),
    )


def _goi_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy hàm gọi LLM với giới hạn thời gian cứng bằng daemon thread."""
    hop: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _chay() -> None:
        """Thực thi hàm gọi LLM trong thread riêng và đẩy kết quả/lỗi vào hàng đợi."""
        try:
            hop.put((True, fn()))
        except BaseException as err:
            hop.put((False, err))

    threading.Thread(target=_chay, daemon=True).start()
    try:
        thanh_cong, du_lieu = hop.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"Model tóm tắt hội thoại quá thời gian ({timeout_sec}s).")

    if thanh_cong:
        return du_lieu
    raise du_lieu


def _la_loi_timeout(err: BaseException) -> bool:
    """Kiểm tra lỗi có phải timeout không (chỉ fallback sang DeepSeek Platform khi True)."""
    if isinstance(err, TimeoutError):
        return True
    ten_va_msg = f"{type(err).__name__} {err}".lower()
    return "timeout" in ten_va_msg or "timed out" in ten_va_msg


def _tao_client(cfg: dict[str, Any], max_tokens: int):
    """Khởi tạo client LangChain (kiểm tra URL an toàn và hỗ trợ tắt reasoning ngầm trên OpenRouter)."""
    api_address = str(cfg.get("api_address") or "").strip()
    if not api_address.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ValueError(f"api_address không an toàn: {api_address}")

    # Toán tử 'or ""' tránh lỗi khi biến môi trường API key chưa được thiết lập
    api_key = (os.getenv(cfg.get("api_key_env") or "") or "").strip()
    if not api_key:
        raise RuntimeError(f"Thiếu biến môi trường {cfg.get('api_key_env')}.")

    timeout_sec = float(cfg.get("timeout_sec", 20))
    if cfg.get("provider") == "openrouter":
        from langchain_openrouter import ChatOpenRouter

        kwargs: dict[str, Any] = {
            "model": cfg["model_name"],
            "base_url": api_address,
            "api_key": api_key,
            "temperature": float(cfg.get("temperature", 0.0)),
            "max_tokens": int(max_tokens),
            "top_p": float(cfg.get("top_p", 1.0)),
            "timeout": int(timeout_sec * 1000),  # OpenRouter tính timeout theo mili-giây
            "max_retries": int(cfg.get("max_retries", 0)),
            "model_kwargs": {"response_format": {"type": "json_object"}},
        }
        if "reasoning_enabled" in cfg:
            kwargs["reasoning"] = {"enabled": bool(cfg["reasoning_enabled"])}
        # Unpacking **kwargs khởi tạo client với tập tham số đã cấu hình
        return ChatOpenRouter(**kwargs)

    from langchain_deepseek import ChatDeepSeek

    return ChatDeepSeek(
        model=cfg["model_name"],
        api_base=api_address,
        api_key=api_key,
        temperature=float(cfg.get("temperature", 0.0)),
        max_tokens=int(max_tokens),
        top_p=float(cfg.get("top_p", 1.0)),
        timeout=timeout_sec,  # DeepSeek Platform tính timeout theo giây
        max_retries=int(cfg.get("max_retries", 1)),
        model_kwargs={"response_format": {"type": "json_object"}},
    )


def _lay_text_va_reason(res: Any) -> tuple[str, str]:
    """Đọc nội dung JSON và finish_reason từ AIMessage hoặc dict mock."""
    if isinstance(res, dict):
        meta = res.get("response_metadata") or {}
        return (str(res.get("content") or ""), str(res.get("finish_reason") or meta.get("finish_reason") or "").lower())
    meta = getattr(res, "response_metadata", None) or {}
    return (str(getattr(res, "content", "") or ""), str(meta.get("finish_reason") or "").lower())


def _boc_json_an_toan(raw_text: str) -> dict[str, Any]:
    """Giải mã JSON từ phản hồi LLM (xử lý cả khi bọc markdown ```json ... ```)."""
    chuoi = str(raw_text or "").strip()
    if not chuoi:
        raise ValueError("Phản hồi tóm tắt hội thoại rỗng.")
    try:
        du_lieu = json.loads(chuoi)
    except json.JSONDecodeError:
        khop = re.search(r"\{.*\}", chuoi, flags=re.DOTALL)
        if not khop:
            raise
        du_lieu = json.loads(khop.group(0))
    if not isinstance(du_lieu, dict):
        raise ValueError("JSON tóm tắt hội thoại không phải object.")
    return du_lieu


def run_node(state: dict[str, Any], llm_runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph: tóm tắt toàn bộ hội thoại & lưu conversation_summary vào State."""
    start = time.perf_counter()
    cfg = load_config()
    model_cfg = cfg["model"]
    fallback_cfg = cfg.get("fallback_model") or {}
    limits = cfg.get("limits") or {}
    max_summary_chars = int(limits.get("max_summary_chars", 1800))
    max_history_turns = max(1, int(limits.get("max_history_turns", 12)))

    prev_summary = str(state.get("conversation_summary") or "").strip()
    prev_history = list(state.get("conversation_history") or [])

    # Nếu hủy truy vấn hoặc Checklist chưa hoàn tất -> giữ nguyên bản tóm tắt cũ trong State
    if str(state.get("review_action") or "").lower() == "cancel":
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "conversation_summary": prev_summary,
            "history_saved": False,
            "conversation_summary_meta": {"status": "skipped_cancelled", "elapsed_ms": elapsed_ms},
        }

    if "all_list_done" in state and not state.get("all_list_done"):
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "conversation_summary": prev_summary,
            "history_saved": False,
            "conversation_summary_meta": {"status": "skipped_not_done", "elapsed_ms": elapsed_ms},
        }

    answer_items = list(state.get("answer_items") or [])
    # List comprehension lọc bỏ các câu skipped (injection/không hợp lệ) khỏi bản tóm tắt hội thoại
    active_answers = [a for a in answer_items if a.get("status") != "skipped"]
    if not active_answers:
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "conversation_summary": prev_summary,
            "history_saved": False,
            "conversation_summary_meta": {"status": "skipped_empty", "elapsed_ms": elapsed_ms},
        }

    # Rút gọn dữ liệu lượt hiện tại trước khi gửi cho model tóm tắt (tiết kiệm token & bám đúng trích dẫn)
    # List comprehension giữ câu hỏi, trạng thái, bản rút gọn trả lời và danh sách nhãn trích dẫn đã xác thực
    compact_turn = [
        {
            "task_id": a.get("task_id"),
            "question": a.get("q_main"),
            "answer_status": a.get("answer_status"),
            "needs_web_search": bool(a.get("needs_web_search", False)),
            "answer_excerpt": re.sub(r"\s+", " ", str(a.get("answer_text") or "")).strip()[:450],  # Cắt gọn 450 ký tự đầu
            "citations": [str(c.get("short_label") or c.get("chunk_id") or "") for c in (a.get("citations") or [])],  # Lấy nhãn trích dẫn
        }
        for a in active_answers
    ]
    human_msg = (
        f"<previous_conversation_summary>\n{_thoat_the_xml_gia(prev_summary or '(Chưa có lịch sử — đây là lượt hỏi đầu tiên)')}\n</previous_conversation_summary>\n\n"
        f"<current_turn_qa>\n{_thoat_the_xml_gia(json.dumps(compact_turn, ensure_ascii=False, indent=2))}\n</current_turn_qa>"
    )
    messages = [("system", load_system_prompt()), ("human", human_msg)]

    max_tokens = int(model_cfg.get("max_tokens", 1024))
    retry_cap = int(model_cfg.get("max_tokens_retry_cap", 2048))
    provider = str(model_cfg.get("provider") or "openrouter")
    model_name = str(model_cfg.get("model_name") or "")
    used_fb = False
    new_summary = prev_summary
    status = "ok"
    error_msg = ""

    def _invoke(role: str, cfg_use: dict[str, Any], tok: int):
        """Gọi llm_runner mock nếu có, ngược lại khởi tạo client thật và invoke."""
        if llm_runner is not None:
            return llm_runner(role, cfg_use, messages, tok)
        return _tao_client(cfg_use, tok).invoke(messages)

    try:
        for attempt in range(2):
            try:
                # lambda bọc lời gọi hàm không tham số cho daemon thread timeout
                res = _goi_co_timeout(lambda: _invoke("primary", model_cfg, max_tokens), float(model_cfg.get("timeout_sec", 20)))
            except Exception as err:
                if not fallback_cfg.get("enabled") or not _la_loi_timeout(err):
                    raise
                # lambda bọc lời gọi fallback cho daemon thread timeout
                res = _goi_co_timeout(lambda: _invoke("fallback", fallback_cfg, max_tokens), float(fallback_cfg.get("timeout_sec", 30)))
                used_fb = True
                provider = "deepseek_fallback"
                model_name = str(fallback_cfg.get("model_name") or "deepseek-chat")

            content, finish_reason = _lay_text_va_reason(res)
            if finish_reason == "length":
                if attempt == 0 and max_tokens < retry_cap:
                    max_tokens = min(max_tokens * 2, retry_cap)
                    continue
                raise ValueError("Phản hồi tóm tắt hội thoại bị cắt do thiếu max_tokens.")

            parsed = _boc_json_an_toan(content)
            raw_sum = re.sub(r"\s+", " ", str(parsed.get("conversation_summary") or "")).strip()
            if not raw_sum:
                raise ValueError("JSON thiếu nội dung 'conversation_summary'.")
            # Cú pháp [:max_summary_chars] cắt an toàn tránh phình bộ nhớ ngữ cảnh ở các lượt sau
            new_summary = raw_sum[:max_summary_chars].strip()
            break
    except Exception as err:
        # Không làm mất bản tóm tắt cũ nếu gọi LLM bị lỗi
        status = "error"
        error_msg = str(err)
        new_summary = prev_summary

    # Cập nhật lịch sử phiên (giới hạn max_history_turns lượt gần nhất)
    turn_record = {
        "saved_at": datetime.now(_VN_TZ).isoformat(timespec="seconds"),
        "user_query": str(state.get("user_query") or ""),
        "task_count": len(active_answers),
        "questions": [str(a.get("q_main") or "") for a in active_answers],  # Lấy danh sách câu hỏi lượt hiện tại
        "status": "completed",
    }
    new_history = prev_history + [turn_record]
    if len(new_history) > max_history_turns:
        # Cú pháp [-max_history_turns:] chỉ giữ đúng N lượt hội thoại gần nhất
        new_history = new_history[-max_history_turns:]

    # Tùy chọn lưu nối tiếp ra file JSONL khi bật save_history_file trong config
    if limits.get("save_history_file") and state.get("session_id"):
        safe_sid = re.sub(r"[^A-Za-z0-9_\-]", "_", str(state["session_id"]).strip())
        if safe_sid:
            log_dir = PROJECT_ROOT / str(limits.get("history_log_dir") or "ingestion_chunk/output/chat_history")
            log_dir.mkdir(parents=True, exist_ok=True)
            with (log_dir / f"{safe_sid}.jsonl").open("a", encoding="utf-8") as tep:
                tep.write(json.dumps({**turn_record, "conversation_summary": new_summary}, ensure_ascii=False) + "\n")  # Unpacking thêm bản tóm tắt

    # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "conversation_summary": new_summary,
        "conversation_history": new_history,
        "history_saved": status == "ok",
        "conversation_summary_meta": {
            "status": status,
            "provider": provider,
            "model": model_name,
            "fallback": used_fb,
            "summary_chars": len(new_summary),
            "history_turns_kept": len(new_history),
            "elapsed_ms": elapsed_ms,
            "error": error_msg,
        },
    }
