"""Node 6: 6_nodeMainAnswer — Main LLM theo từng câu + Kiểm duyệt trích dẫn (6b2) + Gate & Summarize (6c).

Tuân thủ đặc tả 6_nodeMainAnswer.spec.md và RULES.md:
- 6a_prepareAnswers: chuẩn hóa danh sách task từ Node 3, ghi expected_task_count, reset reducer đa lượt.
- 6b_answerSingleTask: mỗi câu Qi gọi OpenRouter DeepSeek ĐỘC LẬP với đúng 7 Parent Chunk của riêng câu đó
  (bỏ qua sạch 'skipped' và 'low_relevance' để không bịa luật, tiết kiệm token).
- Lớp hậu kiểm Python: khóa chunk_id trong 7 chunk đầu vào, tự điền metadata gốc 13 field từ Qdrant,
  dò chính xác quote_char_start / quote_char_end để UI ReferenceDrawer vẽ viền cam đoạn trích gốc.
- 6b2_verifyAnswer (tích hợp trong từng nhánh task độc lập): Agent Kiểm duyệt nhận nguyên văn 7 Parent Chunk
  + câu trả lời nháp từ Main LLM, trả phán quyết pass / prune (cắt bỏ ý không trích dẫn) / rewrite
  (ép Main LLM viết lại TỐI ĐA 1 LẦN; sau lần 1 vẫn sót thì ép prune, cấm lặp vô hạn).
- 6c_checkAllDoneAndSummarize: Agentic Gate Python xác nhận đủ N/N câu -> sắp xếp t1..tN -> gọi
  Summarize Model (OpenRouter DeepSeek) tổng hợp ngắn gọn (bỏ qua khi chỉ có 1 câu nếu bật config).
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Annotated, Callable, TypedDict
import json
import os
import queue
import re
import sys
import threading
import time
import unicodedata
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo thư mục: "6_nodeMainAnswer"
# Đi lên 2 cấp từ agent_node/6_nodeMainAnswer về gốc dự án
PROJECT_ROOT = NODE_DIR.parent.parent
_VN_TZ = timezone(timedelta(hours=7))

# Bảo đảm nạp được backend_utils dùng chung khi module được import động qua importlib
_AGENT_NODE_DIR = str(NODE_DIR.parent)
if _AGENT_NODE_DIR not in sys.path:
    sys.path.insert(0, _AGENT_NODE_DIR)

from backend_utils import (
    INTENT_FORM_TEMPLATE,
    INTENT_LAW,
    LEGAL_DOC_CODE_RE,
    SECRET_PATTERN,
    coerce_str_list,
    escape_xml_attr,
    escape_xml_tags,
    extract_ai_content,
    extract_json_object,
    is_timeout_error,
    is_transient_network_error,
    normalize_vn_text,
    parse_int_safe,
    safe_log_filename,
    trim_at_word_boundary,
    validate_safe_url,
)

# Dùng biểu thức số hiệu văn bản pháp luật chuẩn từ backend_utils (bao phủ 100% QH14/QH15 & VBHN)
_DOC_CODE_RE = LEGAL_DOC_CODE_RE
# Biểu thức trích số hiệu văn bản nằm trong ngoặc đơn (ưu tiên số hiệu chính ở cuối tên văn bản)
_PARENS_DOC_CODE_RE = re.compile(r"\((" + LEGAL_DOC_CODE_RE.pattern + r")\)")
# Biểu thức chính quy dò comment phân trang Markdown (VD: <!-- Trang 41 -->) trong văn bản nguồn
_PAGE_COMMENT_RE = re.compile(r"<!--.*?-->", flags=re.DOTALL)
# Biểu thức chính quy dò số lượng ký tự khoảng trắng để ánh xạ vị trí quote về nguyên văn gốc
_NON_WS_RE = re.compile(r"\S+")
# Tập ký tự vô hình / soft-hyphen thường sót lại trong PDF chuyển sang Markdown
_INVISIBLE_CHARS = frozenset("\u200b\u200c\u200d\u2060\u00ad\ufeff")
# Bảng đồng nhất dấu gạch nối và ngoặc kép/đơn về ký tự ASCII cơ bản (giữ độ dài 1-1)
_PUNCT_NORM_MAP = str.maketrans({
    "\u2013": "-",  # en-dash
    "\u2014": "-",  # em-dash
    "\u2212": "-",  # minus sign
    "\u2010": "-",  # hyphen
    "\u2011": "-",  # non-breaking hyphen
    "\u201c": '"',  # ngoặc kép mở cong
    "\u201d": '"',  # ngoặc kép đóng cong
    "\u2018": "'",  # ngoặc đơn mở cong
    "\u2019": "'",  # ngoặc đơn đóng cong
})
# Bảng đồng nhất vị trí dấu thanh kiểu cũ <-> mới tiếng Việt (2 ký tự -> 2 ký tự để giữ nguyên map_spans)
_VN_TONE_PAIRS: tuple[tuple[str, str], ...] = (
    ("oà", "òa"), ("oá", "óa"), ("oả", "ỏa"), ("oã", "õa"), ("oạ", "ọa"),
    ("oè", "òe"), ("oé", "óe"), ("oẻ", "ỏe"), ("oẽ", "õe"), ("oẹ", "ọe"),
    ("uỳ", "ùy"), ("uý", "úy"), ("uỷ", "ủy"), ("uỹ", "ũy"), ("uỵ", "ụy"),
)


def gop_answer_co_reset(
    danh_sach_cu: list[dict[str, Any]] | None,
    danh_sach_moi: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Reducer LangGraph: nối kết quả các nhánh Send(); nhận None để xóa sạch kết quả lượt hỏi trước."""
    if danh_sach_moi is None:
        return []
    # Toán tử 'or []' chuyển None (lần chạy đầu) thành danh sách rỗng trước khi nối
    return list(danh_sach_cu or []) + list(danh_sach_moi)


class Node6State(TypedDict, total=False):
    """Schema State chuẩn LangGraph cho Node 6 (raw_answer_items dùng reducer có reset chống H1)."""

    task_retrieval_results: list[dict[str, Any]]
    sub_queries: list[str]
    conversation_summary: str
    session_id: str
    turn_id: str
    expected_task_count: int
    # Reducer gom kết quả từ các nhánh Send() song song và reset khi nhận None đầu mỗi lượt hỏi
    raw_answer_items: Annotated[list[dict[str, Any]], gop_answer_co_reset]
    answer_items: list[dict[str, Any]]
    summary: dict[str, Any] | None
    node6_meta: dict[str, Any]


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của Node 6 từ file 6_nodeMainAnswer.config.yaml và chặn lộ API key."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    raw_text = config_path.read_text(encoding="utf-8")
    # Chặn tuyệt đối việc dán API key thật vào file YAML
    if SECRET_PATTERN.search(raw_text):
        raise ValueError(f"Phát hiện khả năng lộ API key trong {config_path.name}. Chỉ dùng api_key_env!")
    return yaml.safe_load(raw_text)


# Bảng ánh xạ mỗi vai trò LLM sang 1 tệp prompt độc lập (mỗi file chỉ chứa duy nhất 1 role, dễ phân biệt & bảo trì)
_PROMPT_FILES: dict[str, str] = {
    "MAIN": f"{NODE_STEM}.prompt.md",
    "VERIFIER": "6b2_verifier.prompt.md",
    "SUMMARIZE": "6c_summarize.prompt.md",
    "FORM_SELECT": "6f_formSelect.prompt.md",
}


def load_prompts() -> dict[str, str]:
    """Đọc 4 system prompt độc lập từ 4 tệp riêng (MAIN, VERIFIER, SUMMARIZE, FORM_SELECT)."""
    sections: dict[str, str] = {}
    for role_key, filename in _PROMPT_FILES.items():
        prompt_path = NODE_DIR / filename
        if not prompt_path.exists():
            raise FileNotFoundError(f"Thiếu tệp prompt riêng cho vai trò '{role_key}': {prompt_path.name}.")
        noi_dung = prompt_path.read_text(encoding="utf-8").strip()
        if not noi_dung:
            raise ValueError(f"Tệp prompt {prompt_path.name} cho vai trò '{role_key}' đang rỗng.")
        sections[role_key] = noi_dung
    return sections


def _chuan_hoa_khoang_trang(van_ban: str) -> str:
    """Gộp nhiều khoảng trắng/xuống dòng thành 1 dấu cách và xóa trắng 2 đầu."""
    return re.sub(r"\s+", " ", str(van_ban or "")).strip()


def _thoat_the_xml_gia(van_ban: str) -> str:
    """Vô hiệu hóa mọi biến thể thẻ XML nhạy cảm để phòng thủ Indirect Prompt Injection."""
    return escape_xml_tags(van_ban)


def _goi_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy hàm gọi LLM với giới hạn thời gian cứng bằng daemon thread."""
    hop: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _chay() -> None:
        """Thực thi lời gọi hàm trong luồng nền và đẩy kết quả hoặc ngoại lệ vào hàng đợi."""
        try:
            hop.put((True, fn()))
        except BaseException as err:
            hop.put((False, err))

    threading.Thread(target=_chay, daemon=True).start()
    try:
        thanh_cong, du_lieu = hop.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"Model quá thời gian phản hồi ({timeout_sec}s).")

    if thanh_cong:
        return du_lieu
    raise du_lieu


def _la_loi_timeout(err: BaseException) -> bool:
    """Kiểm tra lỗi timeout thật bằng bộ phân loại chuẩn dùng chung từ backend_utils."""
    return is_timeout_error(err)


def _tao_client(cfg: dict[str, Any], max_tokens: int):
    """Khởi tạo client LangChain theo provider YAML (kiểm tra api_address an toàn qua validate_safe_url)."""
    # Kiểm tra an toàn URL bằng urllib.parse chống SSRF bypass (localhost.evil.com, @, IP metadata)
    api_address = validate_safe_url(str(cfg.get("api_address") or ""), field_name="api_address")

    # Toán tử 'or ""' chuyển None thành chuỗi rỗng trước khi strip()
    api_key = (os.getenv(cfg.get("api_key_env") or "") or "").strip()
    if not api_key:
        raise RuntimeError(f"Thiếu biến môi trường {cfg.get('api_key_env')}.")

    timeout_sec = float(cfg.get("timeout_sec", 25))
    if cfg.get("provider") == "openrouter":
        from langchain_openrouter import ChatOpenRouter

        kwargs: dict[str, Any] = {
            "model": cfg["model_name"],
            "base_url": api_address,
            "api_key": api_key,
            "temperature": float(cfg.get("temperature", 0.1)),
            "max_tokens": int(max_tokens),
            "top_p": float(cfg.get("top_p", 1.0)),
            "timeout": int(timeout_sec * 1000),  # ChatOpenRouter tính timeout theo mili-giây
            "max_retries": int(cfg.get("max_retries", 0)),
            "model_kwargs": {"response_format": {"type": "json_object"}},
        }
        # Chỉ truyền reasoning khi YAML cấu hình rõ (VD: false để tắt thinking ngầm trên OpenRouter)
        if "reasoning_enabled" in cfg:
            kwargs["reasoning"] = {"enabled": bool(cfg["reasoning_enabled"])}
        # Unpacking **kwargs khởi tạo ChatOpenRouter với tập tham số đã lọc gọn
        return ChatOpenRouter(**kwargs)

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


def _lay_text_va_reason(res: Any) -> tuple[str, str]:
    """Đọc nội dung JSON và finish_reason từ AIMessage/dict mock (hỗ trợ cả content dạng list block)."""
    return extract_ai_content(res)


def _boc_json_an_toan(raw_text: str) -> dict[str, Any]:
    """Giải mã JSON object đầu tiên từ phản hồi LLM (chặn mảng/null gốc, chịu markdown fence)."""
    chuoi = normalize_vn_text(raw_text).strip()
    # Từ chối ngay chuỗi phản hồi rỗng
    if not chuoi:
        raise ValueError("Phản hồi LLM rỗng.")
    # Nếu toàn bộ chuỗi là JSON hợp lệ nhưng không phải dict (VD: null, [1, 2], [{"a": 1}]) -> từ chối
    try:
        truc_tiep = json.loads(chuoi)
    except json.JSONDecodeError:
        truc_tiep = None
    else:
        # Chỉ chấp nhận đối tượng JSON dict hợp lệ
        if isinstance(truc_tiep, dict):
            return truc_tiep
        raise ValueError("Phản hồi JSON không phải object.")
    return extract_json_object(chuoi)


def _goi_model_json(
    stage_name: str,
    model_cfg: dict[str, Any],
    fallback_cfg: dict[str, Any],
    messages: list[tuple[str, str]],
    llm_runner: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any], str, str, bool]:
    """Gọi model OpenRouter DeepSeek chế độ JSON: retry 1 lần khi đứt mạng, fallback timeout, nâng max_tokens khi 'length'."""
    max_tokens = int(model_cfg.get("max_tokens", 1536))
    retry_cap = int(model_cfg.get("max_tokens_retry_cap", max_tokens * 2))

    def _invoke(role: str, cfg_use: dict[str, Any], tok: int):
        """Thực thi lời gọi LLM thật hoặc llm_runner giả lập gắn nhãn bước _stage."""
        # Nếu caller truyền llm_runner giả lập (unit test) thì ưu tiên chạy runner đó
        if llm_runner is not None:
            # Gắn tên bước (_stage) vào bản sao cfg để test mock dễ phân biệt main/verifier/summary
            # Unpacking **cfg_use tạo bản sao mới không sửa config gốc
            return llm_runner(role, {**cfg_use, "_stage": stage_name}, messages, tok)
        return _tao_client(cfg_use, tok).invoke(messages)

    primary_timeout = float(model_cfg.get("timeout_sec", 25))
    fb_timeout = float(fallback_cfg.get("timeout_sec", 35))

    # Tối đa 2 lượt để tự nâng max_tokens 1 lần nếu gặp finish_reason == "length"
    for attempt in range(2):
        # Reset cờ provider/fallback ở đầu mỗi attempt để phản ánh chính xác lần gọi thành công cuối cùng
        used_fb = False
        # Toán tử 'or "openrouter"' dùng tên provider mặc định nếu config thiếu
        provider = str(model_cfg.get("provider") or "openrouter")
        # Toán tử 'or ""' tránh None khi đọc tên model chính
        model_name = str(model_cfg.get("model_name") or "")

        try:
            # lambda bọc lời gọi hàm không tham số cho daemon thread
            res = _goi_co_timeout(lambda: _invoke("primary", model_cfg, max_tokens), primary_timeout)
        except Exception as err:
            # Nếu gặp lỗi đứt kết nối mạng thoáng qua (RemoteProtocolError / ConnectionError) -> thử lại 1 lần sau 0.3s
            if is_transient_network_error(err):
                time.sleep(0.3)
                try:
                    # lambda bọc lượt retry nhanh trên primary khi đường truyền tự phục hồi
                    res = _goi_co_timeout(lambda: _invoke("primary", model_cfg, max_tokens), primary_timeout)
                except Exception as retry_err:
                    # Nếu lượt retry primary vẫn lỗi timeout hoặc đứt mạng và có bật fallback -> chuyển DeepSeek Platform
                    if not fallback_cfg.get("enabled") or not (
                        is_timeout_error(retry_err) or is_transient_network_error(retry_err)
                    ):
                        raise
                    # lambda bọc lời gọi fallback cho daemon thread
                    res = _goi_co_timeout(lambda: _invoke("fallback", fallback_cfg, max_tokens), fb_timeout)
                    used_fb = True
                    provider = "deepseek_fallback"
                    # Toán tử 'or "deepseek-chat"' đặt tên model dự phòng mặc định
                    model_name = str(fallback_cfg.get("model_name") or "deepseek-chat")
            elif fallback_cfg.get("enabled") and is_timeout_error(err):
                # Nếu primary quá thời gian timeout -> chuyển sang model dự phòng DeepSeek Platform
                # lambda bọc lời gọi fallback cho daemon thread
                res = _goi_co_timeout(lambda: _invoke("fallback", fallback_cfg, max_tokens), fb_timeout)
                used_fb = True
                provider = "deepseek_fallback"
                # Toán tử 'or "deepseek-chat"' đặt tên model dự phòng mặc định
                model_name = str(fallback_cfg.get("model_name") or "deepseek-chat")
            else:
                raise

        content, finish_reason = _lay_text_va_reason(res)
        # Nếu phản hồi bị cắt giữa chừng do chạm trần max_tokens -> nâng gấp đôi (tối đa retry_cap) ở lần đầu
        if finish_reason == "length":
            if attempt == 0 and max_tokens < retry_cap:
                max_tokens = min(max_tokens * 2, retry_cap)
                continue
            raise ValueError(f"Phản hồi ở bước '{stage_name}' bị cắt do thiếu max_tokens.")

        parsed = _boc_json_an_toan(content)
        return (parsed, provider, model_name, used_fb)

    raise RuntimeError(f"Không lấy được JSON hợp lệ ở bước '{stage_name}'.")


def _trich_doc_code(ten_van_ban: str) -> str:
    """Trích số hiệu chính của văn bản (khớp đủ QH14/QH15, VBHN, NĐ-CP; ưu tiên số hiệu trong ngoặc cuối tên)."""
    chuoi = normalize_vn_text(ten_van_ban).strip()
    # Ưu tiên số hiệu chính đặt trong dấu ngoặc ở cuối tên (VD: "... Thông tư 29/2024 ... (19/2026/TT-BGDĐT)")
    trong_ngoac = _PARENS_DOC_CODE_RE.findall(chuoi)
    if trong_ngoac:
        # Cú pháp [-1] lấy số hiệu cuối cùng (số hiệu chính của văn bản hiện hành)
        return trong_ngoac[-1]
    khop = LEGAL_DOC_CODE_RE.search(chuoi)
    # Toán tử if/else rút gọn: có khớp số hiệu thì trả chuỗi khớp, ngược lại trả rỗng
    return khop.group(0) if khop else ""


def _dong_nhat_dau_thanh_vn(van_ban: str) -> str:
    """Đồng nhất cách đặt dấu thanh kiểu cũ/mới tiếng Việt (2 ký tự -> 2 ký tự để giữ nguyên ánh xạ chỉ số)."""
    kq = van_ban
    # Duyệt từng cặp nguyên âm đôi (oa/oe/uy) để chuyển đồng nhất về 1 chuẩn duy nhất
    for cu, moi in _VN_TONE_PAIRS:
        if cu in kq:
            kq = kq.replace(cu, moi)
    return kq


def _tim_vi_tri_trich_dan(
    parent_text: str,
    quote_snippet: str,
    *,
    allow_end_truncation: bool = False,
) -> tuple[bool, int, int]:
    """Đối chiếu quote_snippet nguyên văn với parent_text (chịu xuống dòng, NFD, ZWSP, <!-- Trang -->, dấu gạch nối).

    Trả về `(quote_verified, quote_char_start, quote_char_end)` tính chính xác trên chuỗi `parent_text` gốc.
    """
    snippet_sach = _chuan_hoa_khoang_trang(quote_snippet)
    # Từ chối nếu quote hoặc văn bản gốc rỗng
    if not snippet_sach or not parent_text:
        return (False, -1, -1)

    # Tách các từ không chứa khoảng trắng kèm vị trí bắt đầu/kết thúc thật trong parent_text
    cac_tu_goc = list(_NON_WS_RE.finditer(parent_text))
    cac_tu_quote = snippet_sach.lower().split(" ")
    if not cac_tu_goc or not cac_tu_quote:
        return (False, -1, -1)

    so_tu_q = len(cac_tu_quote)
    dau_cau_bien = ".,;:!?()[]{}\"'“”‘’"

    # Chỉ chạy Vòng 1 và Vòng 2 khi số từ quote không vượt quá số từ trong parent_text
    if so_tu_q <= len(cac_tu_goc):
        # List comprehension lấy danh sách từ gốc chữ thường để trượt cửa sổ so khớp nhanh
        tu_goc_lower = [m.group(0).lower() for m in cac_tu_goc]
        tu_dau_q = cac_tu_quote[0]

        # Vòng 1: So khớp chính xác từng từ (giữ nguyên cả dấu câu)
        for i in range(len(tu_goc_lower) - so_tu_q + 1):
            if tu_goc_lower[i] != tu_dau_q:
                continue
            # Cú pháp [i : i + so_tu_q] lấy đúng cửa sổ số từ bằng quote_snippet
            if tu_goc_lower[i : i + so_tu_q] == cac_tu_quote:
                vi_tri_dau = cac_tu_goc[i].start()
                # Cú pháp [i + so_tu_q - 1] lấy từ cuối cùng của đoạn khớp
                vi_tri_cuoi = cac_tu_goc[i + so_tu_q - 1].end()
                return (True, vi_tri_dau, vi_tri_cuoi)

        # Vòng 2: Bỏ dấu câu ở biên từng từ (sửa lỗi 'đi học,' không khớp 'đi học' gây offset -1:-1)
        # List comprehension làm sạch dấu câu biên cho từng từ gốc
        tu_goc_sach = [t.strip(dau_cau_bien) for t in tu_goc_lower]
        # List comprehension làm sạch dấu câu biên cho từng từ quote
        tu_quote_sach = [t.strip(dau_cau_bien) for t in cac_tu_quote]
        if any(tu_quote_sach):
            for i in range(len(tu_goc_sach) - so_tu_q + 1):
                if tu_goc_sach[i] != tu_quote_sach[0]:
                    continue
                # Cú pháp [i : i + so_tu_q] trượt cửa sổ so khớp sau khi bỏ dấu câu biên
                if tu_goc_sach[i : i + so_tu_q] == tu_quote_sach:
                    token_dau = cac_tu_goc[i].group(0)
                    token_cuoi = cac_tu_goc[i + so_tu_q - 1].group(0)
                    # Tính độ dịch đầu/cuối để lát cắt parent_text[start:end] khớp sạch đúng chữ quote
                    bo_dau = len(token_dau) - len(token_dau.lstrip(dau_cau_bien))
                    bo_cuoi = len(token_cuoi) - len(token_cuoi.rstrip(dau_cau_bien))
                    vi_tri_dau = cac_tu_goc[i].start() + bo_dau
                    vi_tri_cuoi = cac_tu_goc[i + so_tu_q - 1].end() - bo_cuoi
                    # Bảo đảm giữ nguyên nếu chính quote có dấu câu biên khớp sát ký tự
                    if cac_tu_quote[0].startswith(token_dau[:bo_dau].lower()):
                        vi_tri_dau = cac_tu_goc[i].start()
                    if bo_cuoi > 0 and cac_tu_quote[-1].endswith(token_cuoi[-bo_cuoi:].lower()):  # Cú pháp [-bo_cuoi:] lấy phần dấu câu cuối
                        vi_tri_cuoi = cac_tu_goc[i + so_tu_q - 1].end()
                    if vi_tri_cuoi > vi_tri_dau:
                        return (True, vi_tri_dau, vi_tri_cuoi)

    # Vòng 3: Dự phòng chuẩn hóa Unicode NFC, bỏ <!-- Trang N -->, bỏ ZWSP/soft-hyphen, đồng nhất gạch nối/ngoặc/dấu thanh
    # Gom các đoạn comment phân trang <!-- ... --> để bỏ qua như khoảng trắng
    comment_spans: list[tuple[int, int]] = [(m.start(), m.end()) for m in _PAGE_COMMENT_RE.finditer(parent_text)]  # Danh sách cặp vị trí comment phân trang
    c_idx = 0
    chars_phang: list[str] = []
    # Lưu cặp (start, end) trên parent_text gốc cho TỪNG ký tự trong chars_phang (bất biến len 1-1 kể cả với 'İ')
    map_spans: list[tuple[int, int]] = []
    truoc_la_ws = False
    n_goc = len(parent_text)
    idx_goc = 0

    # Duyệt từng cụm ký tự (base + combining marks) của parent_text để ghép NFD -> NFC chuẩn xác
    while idx_goc < n_goc:
        # Nếu đang đứng ngay đầu một comment <!-- ... --> thì nhảy qua toàn bộ comment và xem như 1 dấu cách
        if c_idx < len(comment_spans) and idx_goc == comment_spans[c_idx][0]:
            end_c = comment_spans[c_idx][1]
            c_idx += 1
            if not truoc_la_ws and chars_phang:
                chars_phang.append(" ")
                map_spans.append((idx_goc, end_c))
            truoc_la_ws = True
            idx_goc = end_c
            continue

        ch = parent_text[idx_goc]
        # Bỏ qua ký tự vô hình (\u200b, \u00ad, \ufeff...) mà không chèn thêm khoảng trắng thừa
        if ch in _INVISIBLE_CHARS:
            idx_goc += 1
            continue

        # Gộp các khoảng trắng liên tiếp thành đúng 1 dấu cách
        if ch.isspace():
            if not truoc_la_ws and chars_phang:
                chars_phang.append(" ")
                map_spans.append((idx_goc, idx_goc + 1))
            truoc_la_ws = True
            idx_goc += 1
            continue

        # Gom ký tự gốc kèm toàn bộ dấu tổ hợp NFD đứng liền sau thành 1 cụm hoàn chỉnh
        cum_cuoi = idx_goc + 1
        while cum_cuoi < n_goc and unicodedata.combining(parent_text[cum_cuoi]) > 0:
            cum_cuoi += 1
        # Cú pháp [idx_goc:cum_cuoi] trích trọn 1 cụm ký tự gốc (kể cả chuỗi tổ hợp NFD)
        cum_nfc = unicodedata.normalize("NFC", parent_text[idx_goc:cum_cuoi])
        cum_chuan = cum_nfc.translate(_PUNCT_NORM_MAP).lower()
        # Duyệt từng ký tự sau .lower() để map_spans luôn khớp 1-1 ngay cả khi ký tự mở rộng độ dài (VD: 'İ' -> 'i\u0307')
        for ky_tu_thuong in cum_chuan:
            chars_phang.append(ky_tu_thuong)
            map_spans.append((idx_goc, cum_cuoi))
        truoc_la_ws = False
        idx_goc = cum_cuoi

    goc_phang = _dong_nhat_dau_thanh_vn("".join(chars_phang))

    # Chuẩn hóa chuỗi quote theo đúng bộ quy tắc Vòng 3 (bỏ comment, ZWSP, NFC, dấu gạch nối, dấu thanh)
    q_khong_comment = _PAGE_COMMENT_RE.sub(" ", quote_snippet)
    # Generator lọc bỏ ký tự vô hình trước khi chuẩn hóa NFC và gộp khoảng trắng
    q_khong_zw = "".join(ch for ch in q_khong_comment if ch not in _INVISIBLE_CHARS)
    q_chuan = _chuan_hoa_khoang_trang(unicodedata.normalize("NFC", q_khong_zw)).translate(_PUNCT_NORM_MAP).lower()
    # Cắt dấu câu biên rộng hơn để khớp cả trường hợp quote bắt đầu bằng gạch nối / chấm phẩy
    kim_tim = _dong_nhat_dau_thanh_vn(q_chuan.strip(dau_cau_bien + " -–—"))

    if kim_tim:
        bat_dau_tim = 0
        # Lặp quét mọi vị trí khớp để bỏ qua khớp giả bên trong số/từ (VD: '2 năm' trong '12 năm')
        while True:
            pos = goc_phang.find(kim_tim, bat_dau_tim)
            if pos < 0:
                break
            end_pos = pos + len(kim_tim) - 1
            # Kiểm tra ranh giới chữ/số ở 2 đầu để không bao giờ xác thực nhầm '2 năm' trong '12 năm' hay '10' trong '100'
            prev_ok = (pos == 0) or (not kim_tim[0].isalnum()) or (not goc_phang[pos - 1].isalnum())
            next_ok = (
                allow_end_truncation
                or (end_pos + 1 >= len(goc_phang))
                or (not kim_tim[-1].isalnum())
                or (not goc_phang[end_pos + 1].isalnum())
            )
            if prev_ok and next_ok and end_pos < len(map_spans):
                return (True, map_spans[pos][0], map_spans[end_pos][1])
            bat_dau_tim = pos + 1

    return (False, -1, -1)


def _chua_cum_tu_doc_lap(van_ban: str, cum_tu: str) -> bool:
    """Kiểm tra cụm từ xuất hiện độc lập theo ranh giới chữ/số (tránh nuốt clause='1' trong 'Điều 14')."""
    # Dùng lookbehind/lookahead phủ định \w để đảm bảo không khớp cắt ngang số hoặc từ
    mau = re.compile(rf"(?<!\w){re.escape(cum_tu)}(?!\w)", flags=re.IGNORECASE)
    return bool(mau.search(van_ban))


def _tao_short_label(article: str, clause: str, point: str, doc_code: str, fallback_title: str) -> str:
    """Tạo nhãn trích dẫn ngắn gọn chuẩn hiển thị chip UI (dùng biên từ tránh nuốt số khoản/điểm)."""
    thanh_phan: list[str] = []
    tieu_de_chinh = article if article else fallback_title  # Toán tử if/else rút gọn chọn tên điều khoản chính
    if tieu_de_chinh:
        thanh_phan.append(tieu_de_chinh)
    # Chỉ bỏ qua clause nếu clause thực sự đã xuất hiện độc lập trong tieu_de_chinh
    if clause and not _chua_cum_tu_doc_lap(tieu_de_chinh, clause):
        thanh_phan.append(clause)
    # Chỉ bỏ qua point nếu point thực sự đã xuất hiện độc lập trong tieu_de_chinh
    if point and not _chua_cum_tu_doc_lap(tieu_de_chinh, point):
        thanh_phan.append(point)
    # Chỉ ghép doc_code nếu chưa có sẵn trong các thành phần trước đó để tránh lặp 2 lần
    ghep_truoc = " ".join(thanh_phan)
    if doc_code and not _chua_cum_tu_doc_lap(ghep_truoc, doc_code):
        thanh_phan.append(doc_code)
    # Toán tử if/else rút gọn: có thành phần thì nối bằng ' · ', ngược lại dùng nhãn mặc định
    return " · ".join(thanh_phan) if thanh_phan else "Trích dẫn luật"


def kiem_chung_va_lam_giau_citations(
    task_id: str,
    raw_citations: Any,
    parent_chunks: list[dict[str, Any]],
    max_quote_chars: int = 250,
) -> tuple[list[dict[str, Any]], list[str], int]:
    """Lớp hậu kiểm Python: khóa chunk_id thật, khử trùng sau fallback article & xác thực quote_snippet."""
    # Dict comprehension tạo bảng tra cứu O(1) các chunk_id được phép trích dẫn
    allowed_map = {str(c["chunk_id"]): c for c in parent_chunks if isinstance(c, dict) and c.get("chunk_id")}
    hop_le: list[dict[str, Any]] = []
    bi_loai: list[str] = []
    da_gap: set[tuple[str, str, str, str]] = set()
    unverified_quote_count = 0

    if not isinstance(raw_citations, list):
        return ([], [], 0)

    for muc in raw_citations:
        if not isinstance(muc, dict):
            continue
        cid = str(muc.get("chunk_id") or "").strip()
        # Tuyệt đối loại bỏ mọi chunk_id không có mặt trong đúng 7 Parent Chunk truyền vào
        if not cid or cid not in allowed_map:
            bi_loai.append(cid or "<empty>")
            continue

        nguon = allowed_map[cid]
        payload = nguon.get("payload") or {}
        parent_text = str(payload.get("text") or "")
        orig_law_name = str(payload.get("original_law_name") or "")
        clause_title = _chuan_hoa_khoang_trang(str(payload.get("law_clause_title") or ""))

        article = _chuan_hoa_khoang_trang(str(muc.get("article") or ""))
        clause = _chuan_hoa_khoang_trang(str(muc.get("clause") or ""))
        point = _chuan_hoa_khoang_trang(str(muc.get("point") or ""))
        # Toán tử 'or' lấy tiêu đề điều khoản gốc nếu LLM bỏ trống article, rồi mới khử trùng
        final_article = article or clause_title
        khoa_trung = (cid, final_article.lower(), clause.lower(), point.lower())
        if khoa_trung in da_gap:
            continue
        da_gap.add(khoa_trung)

        # Toán tử 'or' ưu tiên số hiệu trích trực tiếp từ metadata gốc trước khi dùng giá trị LLM
        doc_code = _trich_doc_code(orig_law_name) or _chuan_hoa_khoang_trang(str(muc.get("doc_code") or ""))
        law_name = _chuan_hoa_khoang_trang(str(muc.get("law_name") or "")) or orig_law_name
        quote_raw_sach = _chuan_hoa_khoang_trang(str(muc.get("quote_snippet") or ""))
        # Ghi nhận nếu quote bị cắt cứng bởi max_quote_chars để Vòng 3 vẫn cho phép khớp biên cuối bị cắt giữa từ
        bi_cat_do_dai = len(quote_raw_sach) > max_quote_chars
        # Cú pháp [:max_quote_chars] cắt an toàn đoạn trích nguyên văn tối đa max_quote_chars ký tự
        quote_snippet = quote_raw_sach[:max_quote_chars]
        quote_ok, q_start, q_end = _tim_vi_tri_trich_dan(
            parent_text,
            quote_snippet,
            allow_end_truncation=bi_cat_do_dai,
        )
        if not quote_ok:
            unverified_quote_count += 1

        char_start = parse_int_safe(payload.get("char_start"), 0)
        hop_le.append(
            {
                "citation_id": f"{task_id}-c{len(hop_le) + 1}",
                "chunk_id": cid,
                "short_label": _tao_short_label(final_article, clause, point, doc_code, clause_title),
                "law_name": law_name,
                "doc_code": doc_code,
                "article": final_article,
                "clause": clause,
                "point": point,
                "original_law_name": orig_law_name,
                "law_clause_title": clause_title,
                "status": str(payload.get("status") or ""),
                "issue_date": str(payload.get("issue_date") or ""),
                "public_source_path": str(payload.get("public_source_path") or ""),
                "source_url": str(payload.get("source_url") or ""),
                "char_start": char_start,
                "char_end": char_start + len(parent_text),
                "replaced_from_chunk_id": nguon.get("replaced_from_chunk_id"),
                "source_stage": str(nguon.get("source_stage") or ""),
                "quote_snippet": quote_snippet,
                "quote_verified": quote_ok,
                "quote_char_start": q_start,
                "quote_char_end": q_end,
                "parent_text": parent_text,
            }
        )

    return (hop_le, bi_loai, unverified_quote_count)


def _dung_khung_legal_context(parent_chunks: list[dict[str, Any]], max_chunk_chars: int = 4000) -> str:
    """Đóng gói tối đa 7 Parent Chunk thành XML <legal_context> thoát sạch thuộc tính & thẻ giả."""
    dong: list[str] = ["<legal_context>"]
    for idx, muc in enumerate(parent_chunks, start=1):
        payload = muc.get("payload") or {}
        # Thoát toàn bộ giá trị thuộc tính XML bằng escape_xml_attr để chống phá dấu ngoặc kép/thẻ mở
        cid = escape_xml_attr(muc.get("chunk_id") or "")
        law = escape_xml_attr(payload.get("original_law_name") or "")
        clause = escape_xml_attr(payload.get("law_clause_title") or "")
        status = escape_xml_attr(payload.get("status") or "")
        issue_date = escape_xml_attr(payload.get("issue_date") or "")
        stage = escape_xml_attr(muc.get("source_stage") or "")
        replaced_from = muc.get("replaced_from_chunk_id")
        # Toán tử if/else rút gọn: chỉ gắn thuộc tính replaces khi chunk này thay thế bản cũ
        replaces_attr = f' replaces="{escape_xml_attr(replaced_from)}"' if replaced_from else ""

        raw_text = escape_xml_tags(payload.get("text") or "")
        if len(raw_text) > max_chunk_chars:
            # Cú pháp [:max_chunk_chars] giới hạn độ dài từng chunk trong prompt
            raw_text = raw_text[:max_chunk_chars] + "\n...[đã cắt bớt phần cuối quá dài]"

        dong.append(
            f'<law_chunk index="{idx}" chunk_id="{cid}" source_stage="{stage}" '
            f'law="{law}" clause="{clause}" status="{status}" issue_date="{issue_date}"{replaces_attr}>'
        )
        dong.append(raw_text)
        dong.append("</law_chunk>")
    dong.append("</legal_context>")
    return "\n".join(dong)


def _goi_main_llm(
    task_id: str,
    q_main: str,
    parent_chunks: list[dict[str, Any]],
    legal_xml: str,
    prompts: dict[str, str],
    cfg: dict[str, Any],
    rewrite_feedback: str = "",
    previous_draft: str = "",
    llm_runner: Callable[..., Any] | None = None,
    user_query_list: list[str] | None = None,
    conversation_summary: str = "",
) -> dict[str, Any]:
    """Bước 6b: Gọi Main LLM (OpenRouter DeepSeek) trả lời 1 câu hỏi kèm ngữ cảnh đầy đủ và hậu kiểm Python lớp 1."""
    limits = cfg.get("limits") or {}
    human_parts: list[str] = [
        f"<user_question>\n{_thoat_the_xml_gia(q_main)}\n</user_question>",
    ]
    # Đính kèm danh sách câu hỏi cùng lượt (chỉ khi có >= 2 câu) để LLM nắm mạch hỏi nhưng vẫn tập trung đúng <user_question>
    ds_cau_sach = [str(q).strip() for q in (user_query_list or []) if str(q or "").strip()]
    if len(ds_cau_sach) >= 2:
        dong_list = "\n".join(f"{i}. {_thoat_the_xml_gia(q)}" for i, q in enumerate(ds_cau_sach, start=1))
        human_parts.append(f"<user_query_list>\n{dong_list}\n</user_query_list>")
    # Đính kèm tóm tắt hội thoại lượt trước (nếu có) để không đứt ngữ cảnh đối tượng/tình huống
    tom_tat_sach = normalize_vn_text(conversation_summary).strip()
    if tom_tat_sach:
        # Cú pháp [:1800] giữ giới hạn tóm tắt gọn tránh phình ngữ cảnh
        human_parts.append(f"<conversation_context>\n{_thoat_the_xml_gia(tom_tat_sach[:1800])}\n</conversation_context>")
    human_parts.append(legal_xml)
    if rewrite_feedback:
        human_parts.append(f"<previous_draft>\n{_thoat_the_xml_gia(previous_draft)}\n</previous_draft>")
        human_parts.append(
            f"<review_feedback>\n{_thoat_the_xml_gia(rewrite_feedback)}\n</review_feedback>"
        )

    messages = [("system", prompts["MAIN"]), ("human", "\n\n".join(human_parts))]
    parsed, provider, model_name, used_fb = _goi_model_json(
        stage_name="main",
        model_cfg=cfg["model"],
        fallback_cfg=cfg.get("fallback_model") or {},
        messages=messages,
        llm_runner=llm_runner,
    )

    answer_text = str(parsed.get("answer_text") or "").strip()
    # Cấm tuyệt đối trả chuỗi rỗng từ Main LLM (tránh lọt answer_status='sufficient' với nội dung rỗng)
    if not answer_text:
        raise ValueError("Main LLM trả về answer_text rỗng.")

    raw_status = str(parsed.get("answer_status") or "sufficient").strip().lower()
    if raw_status not in ("sufficient", "partial", "insufficient"):
        raw_status = "partial"

    max_quote_chars = int(limits.get("max_quote_snippet_chars", 250))
    citations, dropped_ids, unverified_quotes = kiem_chung_va_lam_giau_citations(
        task_id=task_id,
        raw_citations=parsed.get("citations"),
        parent_chunks=parent_chunks,
        max_quote_chars=max_quote_chars,
    )

    # Nếu LLM tự tin báo 'sufficient' nhưng không còn citation hợp lệ nào (hoặc bịa toàn bộ) -> hạ 'partial'
    if raw_status == "sufficient" and len(citations) == 0:
        raw_status = "partial"

    return {
        "answer_status": raw_status,
        "answer_text": answer_text,
        "citations": citations,
        "missing_info_note": str(parsed.get("missing_info_note") or "").strip(),
        "dropped_ids": dropped_ids,
        "unverified_quotes": unverified_quotes,
        "provider": provider,
        "model": model_name,
        "fallback": used_fb,
    }


def _goi_verifier_agent(
    q_main: str,
    legal_xml: str,
    draft_result: dict[str, Any],
    allowed_ids: set[str],
    final_pass: bool,
    prompts: dict[str, str],
    cfg: dict[str, Any],
    llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Bước 6b2: Agent Kiểm duyệt đối chiếu 7 Parent Chunk + câu trả lời từ Main LLM."""
    t0 = time.perf_counter()
    # Chỉ đưa thông tin gọn cần kiểm duyệt (chunk_id, law, article, clause, quote)
    # List comprehension rút gọn danh sách citations trước khi gửi sang Agent Kiểm duyệt
    draft_cites_compact = [
        {
            "chunk_id": c["chunk_id"],
            "doc_code": c["doc_code"],
            "article": c["article"],
            "clause": c["clause"],
            "point": c["point"],
            "quote_snippet": c["quote_snippet"],
            "quote_verified": c["quote_verified"],
        }
        for c in draft_result["citations"]
    ]
    draft_payload = {
        "answer_status": draft_result["answer_status"],
        "answer_text": draft_result["answer_text"],
        "citations": draft_cites_compact,
        "dropped_hallucinated_ids": draft_result["dropped_ids"],
    }
    human_msg = (
        f"<user_question>\n{_thoat_the_xml_gia(q_main)}\n</user_question>\n\n"
        f"{legal_xml}\n\n"
        f'<draft_answer final_pass="{str(final_pass).lower()}">\n'
        f"{_thoat_the_xml_gia(json.dumps(draft_payload, ensure_ascii=False, indent=2))}\n"
        "</draft_answer>"
    )
    messages = [("system", prompts["VERIFIER"]), ("human", human_msg)]

    try:
        parsed, provider, model_name, used_fb = _goi_model_json(
            stage_name="verifier",
            model_cfg=cfg["verifier_model"],
            fallback_cfg=cfg.get("fallback_model") or {},
            messages=messages,
            llm_runner=llm_runner,
        )
        verdict = str(parsed.get("verdict") or "pass").strip().lower()
        if verdict not in ("pass", "prune", "rewrite"):
            verdict = "prune"
        # Ở lượt kiểm duyệt chốt (sau khi đã viết lại 1 lần), tuyệt đối cấm lặp 'rewrite'
        if final_pass and verdict == "rewrite":
            verdict = "prune"

        # Chuẩn hóa kept_citation_chunk_ids an toàn (chịu được cả chuỗi đơn lẫn danh sách) và khóa trong allowed_ids
        kept_ids: list[str] = []
        for cid_s in coerce_str_list(parsed.get("kept_citation_chunk_ids")):
            if cid_s in allowed_ids and cid_s not in kept_ids:
                kept_ids.append(cid_s)

        # Cú pháp :.1f làm tròn thời gian kiểm duyệt còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - t0) * 1000:.1f}")
        return {
            "ok": True,
            "verdict": verdict,
            "cleaned_answer_text": str(parsed.get("cleaned_answer_text") or "").strip(),
            "kept_citation_chunk_ids": kept_ids,
            "removed_claims": coerce_str_list(parsed.get("removed_claims")),
            "issues": coerce_str_list(parsed.get("issues")),
            "rewrite_feedback": str(parsed.get("rewrite_feedback") or "").strip(),
            "provider": provider,
            "model": model_name,
            "fallback": used_fb,
            "elapsed_ms": elapsed_ms,
            "error": "",
        }
    except Exception as err:
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - t0) * 1000:.1f}")
        return {
            "ok": False,
            "verdict": "verifier_error",
            "cleaned_answer_text": "",
            "kept_citation_chunk_ids": [],
            "removed_claims": [],
            "issues": [],
            "rewrite_feedback": "",
            "provider": "none",
            "model": "",
            "fallback": False,
            "elapsed_ms": elapsed_ms,
            "error": str(err),
        }


def _ap_dung_cat_bo_kiem_duyet(
    draft_result: dict[str, Any],
    verifier_res: dict[str, Any],
) -> tuple[str, list[dict[str, Any]], str, bool]:
    """Áp dụng phán quyết 'prune': giữ duy nhất phần nội dung & citation đã được xác thực căn cứ."""
    kept_set = set(coerce_str_list(verifier_res.get("kept_citation_chunk_ids")))
    if kept_set:
        # List comprehension chỉ giữ lại các citation có chunk_id được Verifier xác nhận
        kept_cites = [c for c in draft_result["citations"] if c["chunk_id"] in kept_set]
    else:
        kept_cites = []

    cleaned_text = str(verifier_res.get("cleaned_answer_text") or "").strip()
    # Nếu cắt bỏ hết dẫn đến không còn trích dẫn hay nội dung hợp lệ -> hạ insufficient & đề xuất Web Search
    if not kept_cites or not cleaned_text:
        return (
            "Chưa tìm thấy đủ căn cứ pháp lý kèm trích dẫn xác thực trong kho văn bản hiện có để trả lời câu hỏi này.",
            [],
            "insufficient",
            True,
        )

    ans_status = draft_result["answer_status"]
    draft_text = str(draft_result.get("answer_text") or "").strip()
    # Nếu prune loại bỏ claim, giảm số citation hoặc sửa nội dung bản nháp -> hạ sufficient xuống partial
    da_cat_noi_dung = (
        bool(verifier_res.get("removed_claims"))
        or len(kept_cites) < len(draft_result["citations"])
        or cleaned_text != draft_text
    )
    if ans_status == "sufficient" and da_cat_noi_dung:
        ans_status = "partial"
    # Toán tử if/else rút gọn: chỉ cần web search nếu không còn đủ ý trả lời trọn vẹn
    needs_web = ans_status != "sufficient"
    return (cleaned_text, kept_cites, ans_status, needs_web)


def _tao_answer_khong_goi_llm(
    task_res: Any,
    status: str,
    answer_status: str,
    answer_text: str,
    needs_web_search: bool,
    low_relevance: bool,
    verify_status: str,
    start: float,
    error_msg: str = "",
    input_chunk_count: int | None = None,
) -> dict[str, Any]:
    """Tạo JSON chuẩn cho các ca skipped, low_relevance hoặc lỗi nhánh riêng (chịu được task_res sai kiểu)."""
    # Toán tử if/else phòng thủ nếu task_res không phải dict
    safe_task = task_res if isinstance(task_res, dict) else {}
    # Nếu caller không truyền số chunk đã cắt thì tính an toàn từ parent_chunks của task_res
    if input_chunk_count is None:
        raw_chunks = safe_task.get("parent_chunks")
        chunk_count = len(raw_chunks) if isinstance(raw_chunks, list) else 0  # Đếm số chunk gốc nếu là list
    else:
        chunk_count = input_chunk_count
    # Bảo toàn intent/route cho cả nhánh luật lẫn nhánh mẫu đơn (kể cả khi low_relevance/skipped/error)
    is_form = (
        str(safe_task.get("intent") or "").strip().lower() == INTENT_FORM_TEMPLATE
        or str(safe_task.get("route") or "").strip().lower() == "form_template"
    )
    intent_val = INTENT_FORM_TEMPLATE if is_form else INTENT_LAW
    route_val = "form_template" if is_form else "law_hybrid"
    # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "task_id": str(safe_task.get("task_id") or "t1"),
        "order": parse_int_safe(safe_task.get("order"), 1),
        "q_main": str(safe_task.get("q_main") or ""),
        "q_policy": str(safe_task.get("q_policy") or ""),
        "intent": intent_val,
        "route": route_val,
        "status": status,
        "answer_status": answer_status,
        "answer_text": answer_text,
        "needs_web_search": needs_web_search,
        "missing_info_note": error_msg,
        "citations": [],
        "verification": {
            "status": verify_status,
            "rewrite_attempts": 0,
            "initial_verdict": verify_status,
            "removed_claims": [],
            "issues": [],
            "provider": "none",
            "model": "",
            "fallback": False,
            "elapsed_ms": 0.0,
            "error": "",
        },
        "meta": {
            "provider": "none",
            "model": "",
            "fallback": False,
            "low_relevance": low_relevance,
            "input_chunk_count": chunk_count,
            "valid_citation_count": 0,
            "dropped_hallucinated_citations": [],
            "unverified_quote_count": 0,
            "elapsed_ms": elapsed_ms,
            "error": error_msg,
        },
    }


def _tao_citation_bieu_mau(task_id: str, thu_tu: int, cand: dict[str, Any]) -> dict[str, Any]:
    """Đóng gói 1 citation Biểu mẫu chứa NGUYÊN VẸN toàn văn mẫu đơn để ReferenceDrawer hiển thị trọn vẹn."""
    payload = cand.get("payload") or {}
    cid = str(cand.get("chunk_id") or payload.get("chunk_id") or "")
    form_title = _chuan_hoa_khoang_trang(
        str(payload.get("form_title") or payload.get("law_clause_title") or cid)
    )
    orig_law_name = str(payload.get("original_law_name") or "").strip()
    doc_code = _trich_doc_code(orig_law_name)
    full_form_text = str(payload.get("text") or "")
    char_start = parse_int_safe(payload.get("char_start"), 0)

    # Nhãn pill ngắn gọn: ưu tiên tên biểu mẫu cắt gọn <= 54 ký tự theo ranh giới từ
    nhan_ngan = trim_at_word_boundary(form_title, 54)
    if doc_code and doc_code.lower() not in nhan_ngan.lower():
        short_label = f"{nhan_ngan} · {doc_code}"
    else:
        short_label = nhan_ngan

    return {
        "citation_id": f"{task_id}-f{thu_tu}",
        "chunk_id": cid,
        "short_label": short_label,
        "law_name": orig_law_name or form_title,
        "doc_code": doc_code,
        "article": form_title,
        "clause": "",
        "point": "",
        "original_law_name": orig_law_name or form_title,
        "law_clause_title": form_title,
        "status": str(payload.get("status") or "active"),
        "issue_date": str(payload.get("issue_date") or ""),
        "public_source_path": str(payload.get("public_source_path") or ""),
        "source_url": str(payload.get("source_url") or ""),
        "char_start": char_start,
        "char_end": char_start + len(full_form_text),
        "replaced_from_chunk_id": None,
        "source_stage": "form_template",
        # Để quote_snippet rỗng & quote_verified=False để ReferenceDrawer hiển thị NGUYÊN VẸN toàn bộ mẫu đơn
        "quote_snippet": "",
        "quote_verified": False,
        "quote_char_start": -1,
        "quote_char_end": -1,
        "parent_text": full_form_text,
        "is_form_template": True,
        "form_code": str(payload.get("form_code") or ""),
        "extracted_form_path": str(payload.get("extracted_form_path") or ""),
    }


def _dung_khung_form_candidates(form_chunks: list[dict[str, Any]], max_preview_chars: int = 700) -> str:
    """Đóng gói tối đa 5 ứng viên biểu mẫu từ `edu_form_templates_bge_m3` thành XML an toàn gửi DeepSeek đối chiếu."""
    dong: list[str] = ["<form_candidates>"]
    for idx, muc in enumerate(form_chunks, start=1):
        payload = muc.get("payload") or {}
        cid = escape_xml_attr(muc.get("chunk_id") or "")
        code = escape_xml_attr(payload.get("form_code") or "")
        title = escape_xml_attr(payload.get("form_title") or payload.get("law_clause_title") or "")
        law = escape_xml_attr(payload.get("original_law_name") or "")
        summary = escape_xml_attr(payload.get("form_summary") or "")
        cos_sc = float(muc.get("cosine_score_q_main") or 0.0)
        # Cú pháp [:max_preview_chars] chỉ lấy đoạn mở đầu biểu mẫu để đối chiếu nhanh, không tốn token thừa
        preview = escape_xml_tags(str(payload.get("text") or "")[:max_preview_chars])
        dong.append(
            f'<form_candidate index="{idx}" chunk_id="{cid}" form_code="{code}" '
            f'form_title="{title}" source_doc="{law}" cosine="{cos_sc:.3f}" summary="{summary}">'
        )
        dong.append(preview)
        dong.append("</form_candidate>")
    dong.append("</form_candidates>")
    return "\n".join(dong)


def _tra_loi_task_mau_don(
    task_res: dict[str, Any],
    cfg: dict[str, Any],
    prompts: dict[str, str],
    llm_runner: Callable[..., Any] | None,
    start: float,
) -> dict[str, Any]:
    """Xử lý riêng 1 task có intent == 'form_template': trích nguyên mẫu đơn vào reference hoặc báo chưa tìm được."""
    task_id = str(task_res.get("task_id") or "t1")
    order = parse_int_safe(task_res.get("order"), 1)
    q_main = str(task_res.get("q_main") or "").strip()
    q_policy = str(task_res.get("q_policy") or "")
    t_status = str(task_res.get("status") or "ok")
    t_meta = task_res.get("meta") if isinstance(task_res.get("meta"), dict) else {}
    low_rel = bool(t_meta.get("low_relevance", False))
    raw_chunks = task_res.get("parent_chunks") or []
    # Cú pháp [:5] lấy tối đa 5 ứng viên biểu mẫu từ Node 3f
    form_candidates = list(raw_chunks)[:5] if isinstance(raw_chunks, list) else []

    thong_bao_khong_thay = (
        "Hiện tại hệ thống chưa tìm được mẫu đơn này trong kho dữ liệu. "
        "Bạn có thể mô tả rõ hơn tên biểu mẫu hoặc chọn Tra cứu sâu Internet."
    )

    # Nhánh 1: Bỏ qua nếu task bị chặn từ Node 2/3f hoặc rỗng
    if t_status == "skipped" or not q_main:
        return _tao_answer_khong_goi_llm(
            task_res, "skipped", "skipped", "", False, low_rel, "skipped", start,
            input_chunk_count=len(form_candidates),
        )

    # Nhánh 2: Lỗi kết nối khi truy xuất kho biểu mẫu
    if t_status == "error":
        return _tao_answer_khong_goi_llm(
            task_res, "error", "error",
            "Không truy xuất được kho biểu mẫu cho yêu cầu này, vui lòng thử lại hoặc chọn Tra cứu sâu Internet.",
            True, low_rel, "skipped_error", start,
            error_msg=str(t_meta.get("error") or "Lỗi truy xuất kho biểu mẫu từ Node 3f."),
            input_chunk_count=len(form_candidates),
        )

    # Nhánh 3: Không có ứng viên biểu mẫu nào đạt ngưỡng tối thiểu -> báo thẳng chưa tìm được (0 token LLM)
    if low_rel or not form_candidates:
        return _tao_answer_khong_goi_llm(
            task_res, "ok", "insufficient",
            thong_bao_khong_thay,
            True, True, "form_not_found", start,
            error_msg="Chưa tìm thấy biểu mẫu phù hợp trong kho biểu mẫu hiện có.",
            input_chunk_count=len(form_candidates),
        )

    # Nhánh 4: Gọi DeepSeek đối chiếu nghiêm ngặt chọn ĐÚNG mẫu đơn (chống chọn nhầm mẫu gần giống)
    form_xml = _dung_khung_form_candidates(form_candidates)
    sys_prompt = prompts.get("FORM_SELECT") or (
        "Đối chiếu yêu cầu tìm mẫu đơn trong <user_form_request> với <form_candidates>. "
        'Chỉ trả JSON: {"matched": bool, "matched_chunk_ids": [...], "answer_text": "...", "missing_info_note": ""}.'
    )
    human_msg = f"<user_form_request>\n{_thoat_the_xml_gia(q_main)}\n</user_form_request>\n\n{form_xml}"
    parsed, provider, model_name, used_fb = _goi_model_json(
        stage_name="form_select",
        model_cfg=cfg["model"],
        fallback_cfg=cfg.get("fallback_model") or {},
        messages=[("system", sys_prompt), ("human", human_msg)],
        llm_runner=llm_runner,
    )

    allowed_map = {str(c["chunk_id"]): c for c in form_candidates if isinstance(c, dict) and c.get("chunk_id")}
    matched_flag = bool(parsed.get("matched", False))
    raw_matched_ids = coerce_str_list(parsed.get("matched_chunk_ids"))
    # Khóa chặt chunk_id hợp lệ nằm trong tập ứng viên từ edu_form_templates_bge_m3 (tối đa 3 mẫu)
    valid_cands: list[dict[str, Any]] = []
    dropped_ids: list[str] = []
    seen_ids: set[str] = set()
    for cid in raw_matched_ids:
        if cid in allowed_map and cid not in seen_ids:
            seen_ids.add(cid)
            valid_cands.append(allowed_map[cid])
            if len(valid_cands) >= 3:
                break
        elif cid not in allowed_map:
            dropped_ids.append(cid)

    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")

    # Nếu AI đối chiếu kết luận KHÔNG có mẫu đơn khớp đúng yêu cầu -> báo rõ chưa tìm được mẫu đơn này!
    if not matched_flag or not valid_cands:
        ly_do_thieu = str(parsed.get("missing_info_note") or "").strip()
        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_policy,
            "intent": INTENT_FORM_TEMPLATE,
            "route": "form_template",
            "status": "ok",
            "answer_status": "insufficient",
            "answer_text": thong_bao_khong_thay,
            "needs_web_search": True,
            "missing_info_note": ly_do_thieu or "Hiện tại chưa tìm được mẫu đơn khớp chính xác trong kho biểu mẫu.",
            "citations": [],
            "verification": {
                "status": "form_not_found",
                "rewrite_attempts": 0,
                "initial_verdict": "form_not_found",
                "removed_claims": [],
                "issues": [],
                "provider": provider,
                "model": model_name,
                "fallback": used_fb,
                "elapsed_ms": elapsed_ms,
                "error": "",
            },
            "meta": {
                "provider": provider,
                "model": model_name,
                "fallback": used_fb,
                "low_relevance": True,
                "input_chunk_count": len(form_candidates),
                "valid_citation_count": 0,
                "dropped_hallucinated_citations": dropped_ids,
                "unverified_quote_count": 0,
                "elapsed_ms": elapsed_ms,
                "error": "",
            },
        }

    # Đóng gói citation chứa NGUYÊN VẸN toàn bộ mẫu đơn đã trích xuất cho từng mẫu khớp
    citations = [_tao_citation_bieu_mau(task_id, idx, cand) for idx, cand in enumerate(valid_cands, start=1)]

    # Bảo đảm answer_text luôn nêu đích danh tên mẫu đơn & số hiệu để InlineCitation gắn pill bấm mở nguyên đơn
    ans_llm = str(parsed.get("answer_text") or "").strip()
    cac_ten_mau = [
        f"**{c['article']}**" + (f" ({c['doc_code']})" if c.get("doc_code") else "")
        for c in citations
    ]
    can_dinh_dang_lai = not ans_llm or not any(
        c["article"].lower() in ans_llm.lower() or (c["doc_code"] and c["doc_code"].lower() in ans_llm.lower())
        for c in citations
    )
    if can_dinh_dang_lai:
        if len(cac_ten_mau) == 1:
            final_answer = (
                f"Đã tìm thấy mẫu đơn phù hợp trong kho biểu mẫu: {cac_ten_mau[0]}. "
                "Bạn bấm vào thẻ trích dẫn đi kèm để xem toàn văn mẫu đơn và sao chép sử dụng."
            )
        else:
            ds_noi = "; ".join(cac_ten_mau)
            final_answer = (
                f"Đã tìm thấy {len(cac_ten_mau)} biểu mẫu phù hợp: {ds_noi}. "
                "Bạn bấm vào từng thẻ trích dẫn đi kèm để xem toàn văn mẫu đơn và sao chép sử dụng."
            )
    else:
        final_answer = ans_llm

    return {
        "task_id": task_id,
        "order": order,
        "q_main": q_main,
        "q_policy": q_policy,
        "intent": INTENT_FORM_TEMPLATE,
        "route": "form_template",
        "status": "ok",
        "answer_status": "sufficient",
        "answer_text": final_answer,
        "needs_web_search": False,
        "missing_info_note": str(parsed.get("missing_info_note") or "").strip(),
        "citations": citations,
        "verification": {
            "status": "pass_form_template",
            "rewrite_attempts": 0,
            "initial_verdict": "pass_form_template",
            "removed_claims": [],
            "issues": [],
            "provider": provider,
            "model": model_name,
            "fallback": used_fb,
            "elapsed_ms": elapsed_ms,
            "error": "",
        },
        "meta": {
            "provider": provider,
            "model": model_name,
            "fallback": used_fb,
            "low_relevance": False,
            "input_chunk_count": len(form_candidates),
            "valid_citation_count": len(citations),
            "dropped_hallucinated_citations": dropped_ids,
            "unverified_quote_count": 0,
            "elapsed_ms": elapsed_ms,
            "error": "",
        },
    }


def tra_loi_va_kiem_duyet_mot_task(
    task_res: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    prompts: dict[str, str] | None = None,
    llm_runner: Callable[..., Any] | None = None,
    user_query_list: list[str] | None = None,
    conversation_summary: str = "",
) -> dict[str, Any]:
    """Chạy độc lập nhánh Biểu mẫu (nếu intent=='form_template') hoặc Main LLM + Kiểm duyệt 6b2 (luật) cho 1 Qi."""
    start = time.perf_counter()
    try:
        if cfg is None:
            cfg = load_config()
        if prompts is None:
            prompts = load_prompts()

        # Kiểm tra task_res đúng kiểu dict trước khi đọc trường để cô lập hoàn toàn lỗi dữ liệu xấu
        if not isinstance(task_res, dict):
            raise TypeError(f"task_res phải là dict, nhận được {type(task_res).__name__}.")

        # Nhánh riêng Biểu mẫu / Mẫu đơn: trích nguyên văn mẫu đơn vào reference hoặc báo chưa tìm được mẫu đơn này
        if (
            str(task_res.get("intent") or "").strip().lower() == INTENT_FORM_TEMPLATE
            or str(task_res.get("route") or "").strip().lower() == "form_template"
        ):
            return _tra_loi_task_mau_don(task_res, cfg=cfg, prompts=prompts, llm_runner=llm_runner, start=start)

        limits = cfg.get("limits") or {}
        task_id = str(task_res.get("task_id") or "t1")
        order = parse_int_safe(task_res.get("order"), 1)
        q_main = str(task_res.get("q_main") or "").strip()
        q_policy = str(task_res.get("q_policy") or "")
        t_status = str(task_res.get("status") or "ok")
        raw_meta = task_res.get("meta")
        # Toán tử if/else phòng thủ nếu trường meta không phải dict
        t_meta = raw_meta if isinstance(raw_meta, dict) else {}
        low_rel = bool(t_meta.get("low_relevance", False))

        # Cắt tối đa 7 Parent Chunk của riêng task này
        max_chunks = max(1, parse_int_safe(limits.get("max_chunks_per_task"), 7))
        raw_chunks = task_res.get("parent_chunks") or []
        # Cú pháp [:max_chunks] giữ đúng tối đa max_chunks (7) Parent đầu vào
        parent_chunks = list(raw_chunks)[:max_chunks] if isinstance(raw_chunks, list) else []

        # Nhánh 1: task bị chặn từ Node 2/3 hoặc câu hỏi rỗng -> bỏ qua sạch, 0 tốn token
        if t_status == "skipped" or not q_main:
            return _tao_answer_khong_goi_llm(
                task_res, "skipped", "skipped", "", False, low_rel, "skipped", start,
                input_chunk_count=len(parent_chunks),
            )

        # Nhánh 2: Node 3 gắn lỗi kết nối -> cô lập lỗi riêng câu này
        if t_status == "error":
            return _tao_answer_khong_goi_llm(
                task_res, "error", "error",
                "Không truy xuất được văn bản luật cho câu hỏi này, vui lòng thử lại hoặc chọn Tra cứu sâu Internet.",
                True, low_rel, "skipped_error", start,
                error_msg=str(t_meta.get("error") or "Lỗi truy xuất từ Node 3."),
                input_chunk_count=len(parent_chunks),
            )

        # Nhánh 3: Câu hỏi ngoài phạm vi kho luật (Cosine < 0.55) -> kiểm tra trước parent_chunks rỗng để không báo nhầm error
        if low_rel:
            return _tao_answer_khong_goi_llm(
                task_res, "ok", "insufficient",
                "Chưa tìm thấy căn cứ pháp lý phù hợp trong kho văn bản Luật Giáo dục hiện có. Bạn có thể chọn Tra cứu sâu Internet cho câu hỏi này.",
                True, True, "skipped_low_relevance", start,
                error_msg="Độ tương đồng Cosine thấp hơn ngưỡng liên quan.",
                input_chunk_count=len(parent_chunks),
            )

        # Nhánh 4: Không có Parent Chunk nào từ Node 3 -> cô lập lỗi riêng câu này
        if not parent_chunks:
            return _tao_answer_khong_goi_llm(
                task_res, "error", "error",
                "Không truy xuất được văn bản luật cho câu hỏi này, vui lòng thử lại hoặc chọn Tra cứu sâu Internet.",
                True, low_rel, "skipped_error", start,
                error_msg=str(t_meta.get("error") or "Không có Parent Chunk nào từ Node 3."),
                input_chunk_count=0,
            )

        legal_xml = _dung_khung_legal_context(
            parent_chunks, max_chunk_chars=parse_int_safe(limits.get("max_chunk_chars_in_prompt"), 4000)
        )
        # Set comprehension khóa tập chunk_id thật để hậu kiểm cả Main lẫn Verifier
        allowed_ids = {str(c["chunk_id"]) for c in parent_chunks if isinstance(c, dict) and c.get("chunk_id")}
        max_rewrites = max(0, parse_int_safe(limits.get("max_rewrite_attempts"), 1))
        verifier_enabled = bool((cfg.get("verifier_model") or {}).get("enabled", True))

        # Bước 6b: Gọi Main LLM lần đầu (truyền đầy đủ <user_question>, <user_query_list>, <conversation_context> & <legal_context>)
        draft = _goi_main_llm(
            task_id,
            q_main,
            parent_chunks,
            legal_xml,
            prompts,
            cfg,
            llm_runner=llm_runner,
            user_query_list=user_query_list,
            conversation_summary=conversation_summary,
        )
        all_dropped = list(draft["dropped_ids"])
        main_fallback = draft["fallback"]

        final_text = draft["answer_text"]
        final_cites = draft["citations"]
        final_status = draft["answer_status"]
        needs_web = final_status != "sufficient"
        rewrite_attempts = 0
        verify_info: dict[str, Any] = {
            "status": "disabled",
            "rewrite_attempts": 0,
            "initial_verdict": "disabled",
            "removed_claims": [],
            "issues": [],
            "provider": "none",
            "model": "",
            "fallback": False,
            "elapsed_ms": 0.0,
            "error": "",
        }

        # Nếu Main LLM đã trung thực trả 'insufficient' không kèm citation -> không ép kiểm duyệt/rewrite vô ích
        if final_status == "insufficient" and not final_cites:
            verify_info["status"] = "skipped_insufficient"
            verify_info["initial_verdict"] = "skipped_insufficient"
            needs_web = True
        elif verifier_enabled:
            # Bước 6b2 (vòng kiểm duyệt đầu tiên)
            v1 = _goi_verifier_agent(
                q_main, legal_xml, draft, allowed_ids,
                final_pass=(max_rewrites == 0),
                prompts=prompts, cfg=cfg, llm_runner=llm_runner,
            )
            verify_info.update({
                "initial_verdict": v1["verdict"],
                "removed_claims": list(v1["removed_claims"]),
                "issues": list(v1["issues"]),
                "provider": v1["provider"],
                "model": v1["model"],
                "fallback": v1["fallback"],
                "elapsed_ms": v1["elapsed_ms"],
                "error": v1["error"],
            })

            if not v1["ok"]:
                # Khi Verifier v1 lỗi -> fail-safe hạ sufficient xuống partial và bật đề xuất tra cứu web
                verify_info["status"] = "verifier_error"
                if final_status == "sufficient":
                    final_status = "partial"
                needs_web = True
            elif v1["verdict"] == "pass":
                verify_info["status"] = "pass"
            elif v1["verdict"] == "prune":
                final_text, final_cites, final_status, needs_web = _ap_dung_cat_bo_kiem_duyet(draft, v1)
                verify_info["status"] = "pruned"
            elif v1["verdict"] == "rewrite" and rewrite_attempts < max_rewrites:
                # Ép Main LLM viết lại ĐÚNG 1 LẦN kèm phản hồi từ Agent Kiểm duyệt
                rewrite_attempts += 1
                feedback_txt = v1["rewrite_feedback"] or "; ".join(v1["issues"]) or "Hãy bổ sung trích dẫn đầy đủ từ các chunk."
                draft_2 = _goi_main_llm(
                    task_id, q_main, parent_chunks, legal_xml, prompts, cfg,
                    rewrite_feedback=feedback_txt,
                    previous_draft=draft["answer_text"],
                    llm_runner=llm_runner,
                    user_query_list=user_query_list,
                    conversation_summary=conversation_summary,
                )
                all_dropped.extend(draft_2["dropped_ids"])
                main_fallback = main_fallback or draft_2["fallback"]
                draft = draft_2
                final_text = draft_2["answer_text"]
                final_cites = draft_2["citations"]
                final_status = draft_2["answer_status"]
                needs_web = final_status != "sufficient"
                verify_info["rewrite_attempts"] = rewrite_attempts

                # Nếu bản viết lại đã trung thực báo insufficient không kèm citation -> bỏ qua gọi Verifier v2
                if final_status == "insufficient" and not final_cites:
                    verify_info["status"] = "skipped_insufficient_after_rewrite"
                    needs_web = True
                else:
                    # Vòng kiểm duyệt chốt cuối (final_pass=True -> cấm gọi viết lại lần 2)
                    v2 = _goi_verifier_agent(
                        q_main, legal_xml, draft_2, allowed_ids,
                        final_pass=True,
                        prompts=prompts, cfg=cfg, llm_runner=llm_runner,
                    )
                    verify_info["elapsed_ms"] = float(f"{verify_info['elapsed_ms'] + v2['elapsed_ms']:.1f}")  # Cộng tổng thời gian 2 lần kiểm duyệt
                    verify_info["provider"] = v2["provider"]
                    verify_info["model"] = v2["model"]
                    verify_info["fallback"] = verify_info["fallback"] or v2["fallback"]
                    verify_info["error"] = v2["error"]

                    if not v2["ok"]:
                        # Khi v2 lỗi: giữ nguyên issues của v1 (không ghi đè thành []), hạ sufficient -> partial & bật web search
                        verify_info["status"] = "verifier_error"
                        if final_status == "sufficient":
                            final_status = "partial"
                        needs_web = True
                    elif v2["verdict"] == "pass":
                        verify_info["removed_claims"] = list(v2["removed_claims"])
                        verify_info["issues"] = list(v2["issues"])
                        verify_info["status"] = "pass_after_rewrite"
                    else:
                        verify_info["removed_claims"] = list(v2["removed_claims"])
                        verify_info["issues"] = list(v2["issues"])
                        final_text, final_cites, final_status, needs_web = _ap_dung_cat_bo_kiem_duyet(draft_2, v2)
                        verify_info["status"] = "pruned_after_rewrite"

        # Bảo đảm cuối: không bao giờ để 'sufficient' khi không có bất kỳ citation hợp lệ nào
        if final_status == "sufficient" and not final_cites:
            final_status = "partial"
            needs_web = True

        # Tính lại số trích dẫn chưa khớp nguyên văn từ danh sách final_cites thực tế sau khi prune
        unverified_quotes = sum(1 for c in final_cites if not c.get("quote_verified"))
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_policy,
            "intent": INTENT_LAW,
            "route": "law_hybrid",
            "status": "ok",
            "answer_status": final_status,
            "answer_text": final_text,
            "needs_web_search": needs_web,
            "missing_info_note": draft["missing_info_note"],
            "citations": final_cites,
            "verification": verify_info,
            "meta": {
                "provider": draft["provider"],
                "model": draft["model"],
                "fallback": main_fallback,
                "low_relevance": False,
                "input_chunk_count": len(parent_chunks),
                "valid_citation_count": len(final_cites),
                "dropped_hallucinated_citations": all_dropped,
                "unverified_quote_count": unverified_quotes,
                "elapsed_ms": elapsed_ms,
                "error": "",
            },
        }
    except Exception as err:
        return _tao_answer_khong_goi_llm(
            task_res, "error", "error",
            "Đã xảy ra lỗi khi sinh câu trả lời cho câu hỏi này. Các câu khác vẫn hoạt động bình thường.",
            True, False, "skipped_error", start,
            error_msg=str(err),
        )


def _tao_summary(
    answer_items: list[dict[str, Any]],
    cfg: dict[str, Any],
    prompts: dict[str, str],
    llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Bước 6c: Tổng hợp ngắn gọn từ các câu trả lời đã qua kiểm duyệt (không thêm điều luật mới)."""
    start = time.perf_counter()
    # List comprehension gom danh sách các câu đã xử lý (bỏ qua 'skipped' do prompt injection)
    active_items = [a for a in answer_items if a.get("status") != "skipped"]
    # List comprehension gom danh sách task_id cần đề xuất Tra cứu sâu Internet
    needs_web_ids = [str(a["task_id"]) for a in active_items if a.get("needs_web_search")]

    if not active_items:
        return {
            "status": "skipped",
            "overview_text": "",
            "key_points": [],
            "needs_web_search_task_ids": [],
            "provider": "none",
            "model": "",
            "fallback": False,
            "elapsed_ms": 0.0,
            "error": "",
        }

    # Tùy chọn bỏ qua gọi thêm LLM khi chỉ có 1 câu hoặc khi tắt summary_model (tránh Summarize kép với Node 10a)
    skip_single = bool((cfg.get("limits") or {}).get("skip_summarize_when_single_task", True))
    summary_cfg = cfg.get("summary_model") or {}
    if not summary_cfg.get("enabled", True) or (skip_single and len(active_items) == 1):
        # List comprehension tạo điểm chính trực tiếp từ kết quả đã kiểm duyệt, cắt gọn theo ranh giới từ
        key_points = [
            {
                "task_id": str(a["task_id"]),
                "headline": trim_at_word_boundary(_chuan_hoa_khoang_trang(str(a.get("answer_text") or "")), 160),
                "status": str(a.get("answer_status") or ""),
                "citation_chunk_ids": [str(c["chunk_id"]) for c in (a.get("citations") or [])],  # Lấy đúng chunk_id gốc
            }
            for a in active_items
        ]
        # Tạo overview_text tất định theo ranh giới từ (tối đa 220 ký tự, không cắt đứt giữa từ)
        if len(active_items) == 1:
            overview_raw = _chuan_hoa_khoang_trang(str(active_items[0].get("answer_text") or ""))
        else:
            # Generator nối các tiêu đề ngắn không rỗng của từng ý đã trả lời
            overview_raw = " ".join(kp["headline"] for kp in key_points if kp["headline"])
        overview_text = trim_at_word_boundary(overview_raw, 220)
        return {
            # Toán tử if/else phân biệt nhánh skipped_single (1 câu) và nhánh disabled (tắt LLM Summarize)
            "status": "skipped_single" if len(active_items) == 1 else "disabled",
            "overview_text": overview_text,
            "key_points": key_points,
            "needs_web_search_task_ids": needs_web_ids,
            "provider": "none",
            "model": "",
            "fallback": False,
            "elapsed_ms": 0.0,
            "error": "",
        }

    # List comprehension rút gọn dữ liệu đầu vào cho Summarize (cấm gửi toàn văn luật thừa)
    compact_items = [
        {
            "task_id": a["task_id"],
            "question": a["q_main"],
            "answer_status": a["answer_status"],
            "answer_text": a["answer_text"],
            "needs_web_search": a["needs_web_search"],
            "citation_chunk_ids": [str(c["chunk_id"]) for c in (a.get("citations") or [])],  # Chỉ gửi chunk_id đã xác thực
        }
        for a in active_items
    ]
    human_msg = f"<verified_answers>\n{_thoat_the_xml_gia(json.dumps(compact_items, ensure_ascii=False, indent=2))}\n</verified_answers>"
    messages = [("system", prompts["SUMMARIZE"]), ("human", human_msg)]

    try:
        parsed, provider, model_name, used_fb = _goi_model_json(
            stage_name="summary",
            model_cfg=summary_cfg,
            fallback_cfg=cfg.get("fallback_model") or {},
            messages=messages,
            llm_runner=llm_runner,
        )
        # Dict comprehension đối chiếu để khóa citation_chunk_ids của Summarize không được bịa mới
        allowed_by_task = {
            # Set comprehension gom tập chunk_id hợp lệ riêng cho từng câu hỏi
            str(a["task_id"]): {str(c["chunk_id"]) for c in (a.get("citations") or [])}
            for a in active_items
        }
        # Dict comprehension khóa trạng thái gốc của từng task để Summarize LLM không ghi đè insufficient -> sufficient
        status_by_task = {str(a["task_id"]): str(a.get("answer_status") or "") for a in active_items}

        key_points: list[dict[str, Any]] = []
        raw_kps = parsed.get("key_points")
        # Chỉ duyệt khi key_points trả về là danh sách hợp lệ
        if isinstance(raw_kps, list):
            for kp in raw_kps:
                if not isinstance(kp, dict):
                    continue
                tid = str(kp.get("task_id") or "").strip()
                if tid not in allowed_by_task:
                    continue
                # Chuẩn hóa citation_chunk_ids an toàn (chịu cả str đơn) và chỉ giữ ID có thật
                raw_cids = coerce_str_list(kp.get("citation_chunk_ids"))
                # List comprehension giữ đúng các chunk_id đã được kiểm duyệt của task này
                safe_ids = [cid for cid in raw_cids if cid in allowed_by_task[tid]]
                key_points.append({
                    "task_id": tid,
                    "headline": _chuan_hoa_khoang_trang(str(kp.get("headline") or "")),
                    "status": status_by_task[tid],
                    "citation_chunk_ids": safe_ids,
                })

        # Cú pháp :.1f làm tròn thời gian Summarize còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "status": "ok",
            "overview_text": _chuan_hoa_khoang_trang(str(parsed.get("overview_text") or "")),
            "key_points": key_points,
            "needs_web_search_task_ids": needs_web_ids,
            "provider": provider,
            "model": model_name,
            "fallback": used_fb,
            "elapsed_ms": elapsed_ms,
            "error": "",
        }
    except Exception as err:
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "status": "error",
            "overview_text": "",
            "key_points": [],
            "needs_web_search_task_ids": needs_web_ids,
            "provider": "none",
            "model": "",
            "fallback": False,
            "elapsed_ms": elapsed_ms,
            "error": str(err),
        }


def _kiem_tra_gate_va_meta(
    expected_tasks: list[dict[str, Any]],
    answer_items: list[dict[str, Any]],
    start: float,
) -> dict[str, Any]:
    """Agentic Gate tất định (0 token): xác nhận đủ N/N câu trong List đã xong và tổng hợp node6_meta."""
    # Chuẩn hóa danh sách task_id kỳ vọng (tự điền mặc định 't{order}' nếu task thiếu task_id khớp tra_loi_va_kiem_duyet_mot_task)
    expected_ids: list[str] = []
    for idx, t in enumerate(expected_tasks, start=1):
        if isinstance(t, dict):
            raw_tid = str(t.get("task_id") or "").strip()
            # Toán tử if/else tự sinh task_id dự phòng giống hệt tra_loi_va_kiem_duyet_mot_task
            tid = raw_tid if raw_tid else f"t{parse_int_safe(t.get('order'), idx)}"
            expected_ids.append(tid)
        else:
            expected_ids.append(f"t{idx}")

    # Loại trùng expected_ids nhưng giữ nguyên thứ tự để tính pending_ids rõ ràng
    unique_expected_ids: list[str] = []
    for tid in expected_ids:
        if tid not in unique_expected_ids:
            unique_expected_ids.append(tid)

    # Set comprehension gom các task_id duy nhất đã có câu trả lời
    completed_ids = {str(a.get("task_id") or "") for a in answer_items if isinstance(a, dict) and a.get("task_id")}
    # List comprehension tìm bất kỳ task_id kỳ vọng nào còn thiếu
    pending_ids = [tid for tid in unique_expected_ids if tid not in completed_ids]

    suff = part = insuff = skip = err = web_n = total_cites = total_dropped = 0
    for a in answer_items:
        st = a.get("status")
        ast = a.get("answer_status")
        if st == "skipped":
            skip += 1
        elif st == "error":
            err += 1
        elif ast == "sufficient":
            suff += 1
        elif ast == "partial":
            part += 1
        else:
            insuff += 1
        if a.get("needs_web_search"):
            web_n += 1
        m = a.get("meta") or {}
        total_cites += parse_int_safe(m.get("valid_citation_count"), 0)
        total_dropped += len(m.get("dropped_hallucinated_citations") or [])

    # Xác định hoàn tất toàn bộ chỉ khi không thiếu task_id nào VÀ đủ tổng số bản ghi kỳ vọng (kể cả ca trùng task_id)
    all_done = (
        len(pending_ids) == 0
        and len(completed_ids & set(unique_expected_ids)) == len(unique_expected_ids)
        and len(answer_items) >= len(expected_ids)
    )

    if not expected_ids:
        status = "empty_input"
    elif answer_items and skip == len(answer_items) and all_done:
        status = "all_skipped"
    elif err == 0 and all_done:
        status = "ok"
    elif (suff + part + insuff) > 0:
        status = "partial_ok"
    else:
        status = "all_failed"

    # Cú pháp :.1f làm tròn tổng thời gian chạy Node 6 còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "status": status,
        "expected_task_count": len(expected_ids),
        "completed_task_count": len(completed_ids),
        "all_tasks_done": all_done,
        "pending_task_ids": pending_ids,
        "sufficient_count": suff,
        "partial_count": part,
        "insufficient_count": insuff,
        "skipped_count": skip,
        "error_count": err,
        "needs_web_search_count": web_n,
        "total_valid_citations": total_cites,
        "total_dropped_hallucinated_citations": total_dropped,
        "elapsed_ms": elapsed_ms,
    }


def luu_ket_qua_json(
    output: dict[str, Any],
    session_id: str,
    turn_id: str = "",
    cfg: dict[str, Any] | None = None,
) -> Path | None:
    """Lưu JSON kết quả từng câu & summary theo phiên+lượt (chống path traversal, tên dài >255, va chạm và bỏ qua guest-)."""
    if cfg is None:
        cfg = load_config()
    limits = cfg.get("limits") or {}
    if not limits.get("save_json_log", True):
        return None

    raw_sid = normalize_vn_text(session_id).strip()
    # Bỏ qua ghi log đĩa khi session_id rỗng hoặc phiên Khách (guest-)
    if not raw_sid or raw_sid.lower().startswith("guest-"):
        return None

    # Toán tử 'or' dùng timestamp giờ VN làm turn_id mặc định nếu caller không truyền
    resolved_turn = normalize_vn_text(turn_id).strip() or datetime.now(_VN_TZ).strftime("turn-%Y%m%d%H%M%S")
    # Tạo tên tệp an toàn kèm turn_id và hash 8 ký tự chống tên dài >255, va chạm '../a' vs '..\a' và ghi đè lượt 1
    ten_tep = safe_log_filename(f"{raw_sid}__{resolved_turn}", suffix=".json", max_prefix=64)

    raw_log_dir = str(limits.get("json_log_dir") or "ingestion_chunk/output/answer_sessions")
    log_dir_path = Path(raw_log_dir)
    # Toán tử if/else giữ nguyên đường dẫn tuyệt đối (VD: tempdir khi test), nối PROJECT_ROOT với đường dẫn tương đối
    log_dir = log_dir_path if log_dir_path.is_absolute() else (PROJECT_ROOT / log_dir_path)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_dir_resolved = log_dir.resolve()
    tep = log_dir / ten_tep
    # Xác nhận tuyệt đối tệp đích nằm bên trong thư mục log_dir (chống path traversal)
    if not tep.resolve().is_relative_to(log_dir_resolved):
        raise ValueError(f"Đường dẫn tệp log nằm ngoài thư mục cho phép: {tep}")

    safe_sid_label = re.sub(r"[^A-Za-z0-9_\-]", "_", raw_sid)[:64] or "session"  # Cắt gọn nhãn session_id trong bản ghi
    record = {
        "session_id": safe_sid_label,
        "turn_id": resolved_turn,
        "saved_at": datetime.now(_VN_TZ).isoformat(timespec="seconds"),
        "answer_items": output.get("answer_items") or [],
        "summary": output.get("summary"),
        "node6_meta": output.get("node6_meta") or {},
    }
    tep.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return tep


def run_node(state: dict[str, Any], llm_runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph của Node 6 — chạy độc lập 6b -> 6b2 từng câu, Gate + Summarize 6c."""
    start = time.perf_counter()
    cfg = load_config()
    prompts = load_prompts()
    tasks = list(state.get("task_retrieval_results") or [])
    # Thống nhất contract summary khi đầu vào rỗng giống build_node6_graph
    if not tasks:
        return {
            "answer_items": [],
            "summary": _tao_summary([], cfg=cfg, prompts=prompts, llm_runner=llm_runner),
            "node6_meta": _kiem_tra_gate_va_meta([], [], start),
        }

    # Trích danh sách câu hỏi cùng lượt (chỉ khi state truyền sub_queries từ Node 1/UI1) và tóm tắt hội thoại
    raw_subs = state.get("sub_queries") or []
    user_query_list = [str(q).strip() for q in raw_subs if str(q or "").strip()]
    conv_summary = str(state.get("conversation_summary") or "").strip()

    max_workers = max(1, parse_int_safe((cfg.get("limits") or {}).get("max_workers"), 5))
    ket_qua: list[dict[str, Any]] = []
    if len(tasks) == 1:
        ket_qua.append(
            tra_loi_va_kiem_duyet_mot_task(
                tasks[0],
                cfg=cfg,
                prompts=prompts,
                llm_runner=llm_runner,
                user_query_list=user_query_list,
                conversation_summary=conv_summary,
            )
        )
    else:
        so_luong = min(max_workers, len(tasks))
        with ThreadPoolExecutor(max_workers=so_luong) as pool:
            # List comprehension chạy song song từng cặp Main + Kiểm duyệt cho mỗi câu Qi
            futures = [
                pool.submit(
                    tra_loi_va_kiem_duyet_mot_task,
                    t,
                    cfg,
                    prompts,
                    llm_runner,
                    user_query_list,
                    conv_summary,
                )
                for t in tasks
            ]
            for fut in futures:
                ket_qua.append(fut.result())

    # Sắp xếp đúng thứ tự t1..tN (lambda dùng parse_int_safe cho khóa "order")
    ket_qua.sort(key=lambda muc: parse_int_safe(muc.get("order"), 0))
    summary = _tao_summary(ket_qua, cfg=cfg, prompts=prompts, llm_runner=llm_runner)
    meta = _kiem_tra_gate_va_meta(tasks, ket_qua, start)
    out = {"answer_items": ket_qua, "summary": summary, "node6_meta": meta}

    session_id = str(state.get("session_id") or "").strip()
    if session_id:
        # Bọc try/except OSError để lỗi ghi log đĩa không bao giờ làm crash phản hồi sau khi đã tốn token LLM
        try:
            saved = luu_ket_qua_json(out, session_id=session_id, turn_id=str(state.get("turn_id") or ""), cfg=cfg)
            if saved is not None:
                meta["saved_json_path"] = str(saved)
        except OSError as log_err:
            meta["json_log_error"] = str(log_err)
    return out


def build_node6_graph(checkpointer: Any = None, llm_runner: Callable[..., Any] | None = None):
    """Dựng StateGraph Node 6 dùng LangGraph Send() (6a -> 6b+6b2 song song -> 6c Gate & Summarize)."""
    from langgraph.graph import StateGraph, START, END
    from langgraph.types import Send

    def _prepare_node(state: Node6State) -> dict[str, Any]:
        """Bước 6a: Chốt expected_task_count và reset raw_answer_items = None chống cộng dồn đa lượt."""
        tasks = list(state.get("task_retrieval_results") or [])
        return {
            "task_retrieval_results": tasks,
            "expected_task_count": len(tasks),
            "raw_answer_items": None,  # Reset sạch kết quả của lượt hỏi trước trên cùng thread_id
            "node6_meta": {"started_at": time.perf_counter()},
        }

    def _fan_out_tasks(state: Node6State):
        """Rẽ nhánh Send(): mỗi câu Qi chạy độc lập chuỗi Main (6b) -> Kiểm duyệt (6b2)."""
        tasks = state.get("task_retrieval_results") or []
        if not tasks:
            return "6c_checkAllDoneAndSummarize"
        raw_subs = state.get("sub_queries") or []
        user_query_list = [str(q).strip() for q in raw_subs if str(q or "").strip()]
        conv_summary = str(state.get("conversation_summary") or "").strip()
        # List comprehension tạo đúng 1 nhánh Send() cho từng câu hỏi kèm ngữ cảnh danh sách và hội thoại
        return [
            Send(
                "6b_answerAndVerifyTask",
                {
                    "task_res": t,
                    "user_query_list": user_query_list,
                    "conversation_summary": conv_summary,
                },
            )
            for t in tasks
        ]

    def _answer_and_verify_node(payload: dict[str, Any]) -> dict[str, Any]:
        """Bước 6b + 6b2: Trả lời và kiểm duyệt độc lập đúng 1 câu Qi."""
        kq = tra_loi_va_kiem_duyet_mot_task(
            payload["task_res"],
            llm_runner=llm_runner,
            user_query_list=payload.get("user_query_list"),
            conversation_summary=str(payload.get("conversation_summary") or ""),
        )
        return {"raw_answer_items": [kq]}

    def _gate_and_summarize_node(state: Node6State) -> dict[str, Any]:
        """Bước 6c: Agentic Gate xác nhận xong N/N câu -> sắp xếp t1..tN -> Summarize -> lưu JSON (nếu có session_id)."""
        cfg = load_config()
        prompts = load_prompts()
        prev_meta = dict(state.get("node6_meta") or {})
        started_at = float(prev_meta.get("started_at") or time.perf_counter())
        tasks = list(state.get("task_retrieval_results") or [])
        sorted_items = list(state.get("raw_answer_items") or [])
        # lambda sắp xếp danh sách câu trả lời theo đúng thứ tự order ban đầu
        sorted_items.sort(key=lambda muc: parse_int_safe(muc.get("order"), 0))

        summary = _tao_summary(sorted_items, cfg=cfg, prompts=prompts, llm_runner=llm_runner)
        meta = _kiem_tra_gate_va_meta(tasks, sorted_items, started_at)
        out = {"answer_items": sorted_items, "summary": summary, "node6_meta": meta}

        session_id = str(state.get("session_id") or "").strip()
        if session_id:
            # Bọc try/except OSError để lỗi ghi log đĩa không bao giờ làm crash graph sau khi đã tốn token LLM
            try:
                saved = luu_ket_qua_json(out, session_id=session_id, turn_id=str(state.get("turn_id") or ""), cfg=cfg)
                if saved is not None:
                    meta["saved_json_path"] = str(saved)
            except OSError as log_err:
                meta["json_log_error"] = str(log_err)
        return out

    workflow = StateGraph(Node6State)
    workflow.add_node("6a_prepareAnswers", _prepare_node)
    workflow.add_node("6b_answerAndVerifyTask", _answer_and_verify_node)
    workflow.add_node("6c_checkAllDoneAndSummarize", _gate_and_summarize_node)

    workflow.add_edge(START, "6a_prepareAnswers")
    workflow.add_conditional_edges(
        "6a_prepareAnswers",
        _fan_out_tasks,
        ["6b_answerAndVerifyTask", "6c_checkAllDoneAndSummarize"],
    )
    workflow.add_edge("6b_answerAndVerifyTask", "6c_checkAllDoneAndSummarize")
    workflow.add_edge("6c_checkAllDoneAndSummarize", END)

    # Toán tử if/else rút gọn: gắn checkpointer nếu caller truyền vào
    return workflow.compile(checkpointer=checkpointer) if checkpointer is not None else workflow.compile()
