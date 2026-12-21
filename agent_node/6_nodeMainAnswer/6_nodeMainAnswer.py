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
import threading
import time
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo thư mục: "6_nodeMainAnswer"
# Đi lên 2 cấp từ agent_node/6_nodeMainAnswer về gốc dự án
PROJECT_ROOT = NODE_DIR.parent.parent
_VN_TZ = timezone(timedelta(hours=7))

# Biểu thức chính quy trích số hiệu văn bản (VD: 43/2019/QH14, 238/2025/NĐ-CP, 72/VBHN-VPQH)
_DOC_CODE_RE = re.compile(r"\b\d+/(?:\d{4}/[A-Za-zÀ-ỹĐđ\-]+|VBHN-[A-Za-zÀ-ỹĐđ\-]+)\b")
# Biểu thức chính quy dò thẻ XML nguồn để thoát thẻ giả, chặn Indirect Prompt Injection
_INJECTION_TAGS_RE = re.compile(
    r"(?i)(</?(?:law_chunk|legal_context|user_question|review_feedback|previous_draft|draft_answer|verified_answers)(?:\s[^>]*)?>)"
)
# Biểu thức chính quy dò số lượng ký tự khoảng trắng để ánh xạ vị trí quote về nguyên văn gốc
_NON_WS_RE = re.compile(r"\S+")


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
    session_id: str
    turn_id: str
    expected_task_count: int
    # Reducer gom kết quả từ các nhánh Send() song song và reset khi nhận None đầu mỗi lượt hỏi
    raw_answer_items: Annotated[list[dict[str, Any]], gop_answer_co_reset]
    answer_items: list[dict[str, Any]]
    summary: dict[str, Any] | None
    node6_meta: dict[str, Any]


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của Node 6 từ file 6_nodeMainAnswer.config.yaml."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def load_prompts() -> dict[str, str]:
    """Đọc và tách 3 system prompt (MAIN, VERIFIER, SUMMARIZE) từ 6_nodeMainAnswer.prompt.md."""
    prompt_path = NODE_DIR / f"{NODE_STEM}.prompt.md"
    if not prompt_path.exists():
        raise FileNotFoundError(f"Thiếu file {prompt_path.name} trong thư mục node.")

    raw_text = prompt_path.read_text(encoding="utf-8")
    sections: dict[str, str] = {}
    # Tách theo thẻ đánh dấu <!-- SECTION:TEN --> giữ nguyên nội dung từng prompt
    parts = re.split(r"<!--\s*SECTION:([A-Z]+)\s*-->", raw_text)
    for idx in range(1, len(parts) - 1, 2):
        ten = parts[idx].strip().upper()
        noi_dung = parts[idx + 1].strip()
        sections[ten] = noi_dung

    for bat_buoc in ("MAIN", "VERIFIER", "SUMMARIZE"):
        if not sections.get(bat_buoc):
            raise ValueError(f"File prompt thiếu mục <!-- SECTION:{bat_buoc} -->.")
    return sections


def _chuan_hoa_khoang_trang(van_ban: str) -> str:
    """Gộp nhiều khoảng trắng/xuống dòng thành 1 dấu cách và xóa trắng 2 đầu."""
    return re.sub(r"\s+", " ", str(van_ban or "")).strip()


def _thoat_the_xml_gia(van_ban: str) -> str:
    """Vô hiệu hóa các thẻ XML nguồn giả để phòng thủ Indirect Prompt Injection."""
    return _INJECTION_TAGS_RE.sub(
        # lambda đổi dấu < > sang thực thể HTML an toàn ngay tại thẻ bị khớp
        lambda m: m.group(1).replace("<", "&lt;").replace(">", "&gt;"),
        str(van_ban or ""),
    )


def _goi_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy hàm gọi LLM với giới hạn thời gian cứng bằng daemon thread."""
    hop: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _chay() -> None:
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
    """Kiểm tra lỗi có phải timeout không (chỉ fallback sang DeepSeek Platform khi True)."""
    if isinstance(err, TimeoutError):
        return True
    ten_va_msg = f"{type(err).__name__} {err}".lower()
    return "timeout" in ten_va_msg or "timed out" in ten_va_msg


def _tao_client(cfg: dict[str, Any], max_tokens: int):
    """Khởi tạo client LangChain theo provider YAML (có kiểm tra api_address an toàn theo RULES.md)."""
    api_address = str(cfg.get("api_address") or "").strip()
    if not api_address.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ValueError(f"api_address không an toàn: {api_address}")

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
    """Đọc nội dung JSON và finish_reason từ AIMessage hoặc dict mock."""
    if isinstance(res, dict):
        meta = res.get("response_metadata") or {}
        content = str(res.get("content") or "")
        reason = str(res.get("finish_reason") or meta.get("finish_reason") or "").lower()
        return (content, reason)
    meta = getattr(res, "response_metadata", None) or {}
    return (str(getattr(res, "content", "") or ""), str(meta.get("finish_reason") or "").lower())


def _boc_json_an_toan(raw_text: str) -> dict[str, Any]:
    """Giải mã JSON từ phản hồi LLM (xử lý an toàn cả khi model bọc markdown ```json ... ```)."""
    chuoi = str(raw_text or "").strip()
    if not chuoi:
        raise ValueError("Phản hồi LLM rỗng.")
    try:
        du_lieu = json.loads(chuoi)
    except json.JSONDecodeError:
        khop = re.search(r"\{.*\}", chuoi, flags=re.DOTALL)
        if not khop:
            raise
        du_lieu = json.loads(khop.group(0))
    if not isinstance(du_lieu, dict):
        raise ValueError("Phản hồi JSON không phải object.")
    return du_lieu


def _goi_model_json(
    stage_name: str,
    model_cfg: dict[str, Any],
    fallback_cfg: dict[str, Any],
    messages: list[tuple[str, str]],
    llm_runner: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any], str, str, bool]:
    """Gọi model OpenRouter DeepSeek chế độ JSON, tự nâng max_tokens 1 lần nếu 'length', fallback timeout-only."""
    max_tokens = int(model_cfg.get("max_tokens", 1536))
    retry_cap = int(model_cfg.get("max_tokens_retry_cap", max_tokens * 2))

    def _invoke(role: str, cfg_use: dict[str, Any], tok: int):
        if llm_runner is not None:
            # Gắn tên bước (_stage) vào bản sao cfg để test mock dễ phân biệt main/verifier/summary
            # Unpacking **cfg_use tạo bản sao mới không sửa config gốc
            return llm_runner(role, {**cfg_use, "_stage": stage_name}, messages, tok)
        return _tao_client(cfg_use, tok).invoke(messages)

    used_fb = False
    provider = str(model_cfg.get("provider") or "openrouter")
    model_name = str(model_cfg.get("model_name") or "")

    for attempt in range(2):
        try:
            # lambda bọc lời gọi hàm không tham số cho daemon thread
            res = _goi_co_timeout(lambda: _invoke("primary", model_cfg, max_tokens), float(model_cfg.get("timeout_sec", 25)))
        except Exception as err:
            if not fallback_cfg.get("enabled") or not _la_loi_timeout(err):
                raise
            # lambda bọc lời gọi fallback cho daemon thread
            res = _goi_co_timeout(lambda: _invoke("fallback", fallback_cfg, max_tokens), float(fallback_cfg.get("timeout_sec", 35)))
            used_fb = True
            provider = "deepseek_fallback"
            model_name = str(fallback_cfg.get("model_name") or "deepseek-chat")

        content, finish_reason = _lay_text_va_reason(res)
        if finish_reason == "length":
            if attempt == 0 and max_tokens < retry_cap:
                max_tokens = min(max_tokens * 2, retry_cap)
                continue
            raise ValueError(f"Phản hồi ở bước '{stage_name}' bị cắt do thiếu max_tokens.")

        parsed = _boc_json_an_toan(content)
        return (parsed, provider, model_name, used_fb)

    raise RuntimeError(f"Không lấy được JSON hợp lệ ở bước '{stage_name}'.")


def _trich_doc_code(ten_van_ban: str) -> str:
    """Trích số hiệu chính của văn bản (ưu tiên số hiệu trong ngoặc cuối tên để tránh nhầm văn bản bị sửa đổi)."""
    chuoi = str(ten_van_ban or "").strip()
    # Ưu tiên số hiệu chính đặt trong dấu ngoặc ở cuối tên (VD: "... Thông tư 29/2024 ... (19/2026/TT-BGDĐT)")
    trong_ngoac = re.findall(r"\((\d+/(?:\d{4}/[A-Za-zÀ-ỹĐđ\-]+|VBHN-[A-Za-zÀ-ỹĐđ\-]+))\)", chuoi)
    if trong_ngoac:
        # Cú pháp [-1] lấy số hiệu cuối cùng (số hiệu chính của văn bản hiện hành)
        return trong_ngoac[-1]
    khop = _DOC_CODE_RE.search(chuoi)
    # Toán tử if/else rút gọn: có khớp số hiệu thì trả chuỗi khớp, ngược lại trả rỗng
    return khop.group(0) if khop else ""


def _tim_vi_tri_trich_dan(parent_text: str, quote_snippet: str) -> tuple[bool, int, int]:
    """Đối chiếu quote_snippet nguyên văn với parent_text (chấp nhận khác biệt khoảng trắng/xuống dòng).

    Trả về `(quote_verified, quote_char_start, quote_char_end)` tính trên chuỗi `parent_text` gốc.
    """
    snippet_sach = _chuan_hoa_khoang_trang(quote_snippet)
    if not snippet_sach or not parent_text:
        return (False, -1, -1)

    # Tách các từ không chứa khoảng trắng kèm vị trí bắt đầu/kết thúc thật trong parent_text
    cac_tu_goc = list(_NON_WS_RE.finditer(parent_text))
    cac_tu_quote = snippet_sach.lower().split(" ")
    if not cac_tu_goc or not cac_tu_quote or len(cac_tu_quote) > len(cac_tu_goc):
        return (False, -1, -1)

    # List comprehension lấy danh sách từ gốc chữ thường để trượt cửa sổ so khớp nhanh
    tu_goc_lower = [m.group(0).lower() for m in cac_tu_goc]
    so_tu_q = len(cac_tu_quote)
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
    dau_cau_bien = ".,;:!?()[]{}\"'“”‘’"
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

    # Vòng 3: Dự phòng cuối — chuẩn hóa khoảng trắng toàn văn KÈM bảng ánh xạ vị trí về parent_text gốc
    chars_phang: list[str] = []
    map_idx: list[int] = []
    truoc_la_ws = False
    for idx_goc, ch in enumerate(parent_text):
        if ch.isspace():
            if not truoc_la_ws and chars_phang:
                chars_phang.append(" ")
                map_idx.append(idx_goc)
            truoc_la_ws = True
        else:
            chars_phang.append(ch.lower())
            map_idx.append(idx_goc)
            truoc_la_ws = False
    goc_phang = "".join(chars_phang)
    # Cắt dấu câu biên rộng hơn để khớp cả trường hợp quote bắt đầu bằng gạch nối / chấm phẩy
    kim_tim = snippet_sach.lower().strip(dau_cau_bien + " -–—")
    if kim_tim:
        pos = goc_phang.find(kim_tim)
        if pos >= 0:
            end_pos = pos + len(kim_tim) - 1
            if end_pos < len(map_idx):
                return (True, map_idx[pos], map_idx[end_pos] + 1)
    return (False, -1, -1)


def _tao_short_label(article: str, clause: str, point: str, doc_code: str, fallback_title: str) -> str:
    """Tạo nhãn trích dẫn ngắn gọn chuẩn hiển thị chip UI (không lặp doc_code nếu đã có sẵn)."""
    thanh_phan: list[str] = []
    tieu_de_chinh = article if article else fallback_title  # Toán tử if/else rút gọn chọn tên điều khoản chính
    if tieu_de_chinh:
        thanh_phan.append(tieu_de_chinh)
    if clause and clause.lower() not in tieu_de_chinh.lower():
        thanh_phan.append(clause)
    if point and point.lower() not in tieu_de_chinh.lower():
        thanh_phan.append(point)
    # Chỉ ghép doc_code nếu chưa có sẵn trong các thành phần trước đó để tránh lặp 2 lần
    ghep_truoc = " ".join(thanh_phan).lower()
    if doc_code and doc_code.lower() not in ghep_truoc:
        thanh_phan.append(doc_code)
    # Toán tử if/else rút gọn: có thành phần thì nối bằng ' · ', ngược lại dùng nhãn mặc định
    return " · ".join(thanh_phan) if thanh_phan else "Trích dẫn luật"


def kiem_chung_va_lam_giau_citations(
    task_id: str,
    raw_citations: Any,
    parent_chunks: list[dict[str, Any]],
    max_quote_chars: int = 250,
) -> tuple[list[dict[str, Any]], list[str], int]:
    """Lớp hậu kiểm Python: khóa chunk_id thật, điền metadata 13 field từ Qdrant & xác thực quote_snippet."""
    # Dict comprehension tạo bảng tra cứu O(1) các chunk_id được phép trích dẫn
    allowed_map = {str(c["chunk_id"]): c for c in parent_chunks if c.get("chunk_id")}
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

        article = _chuan_hoa_khoang_trang(str(muc.get("article") or ""))
        clause = _chuan_hoa_khoang_trang(str(muc.get("clause") or ""))
        point = _chuan_hoa_khoang_trang(str(muc.get("point") or ""))
        khoa_trung = (cid, article.lower(), clause.lower(), point.lower())
        if khoa_trung in da_gap:
            continue
        da_gap.add(khoa_trung)

        nguon = allowed_map[cid]
        payload = nguon.get("payload") or {}
        parent_text = str(payload.get("text") or "")
        orig_law_name = str(payload.get("original_law_name") or "")
        clause_title = str(payload.get("law_clause_title") or "")
        # Toán tử 'or' ưu tiên số hiệu trích trực tiếp từ metadata gốc trước khi dùng giá trị LLM
        doc_code = _trich_doc_code(orig_law_name) or _chuan_hoa_khoang_trang(str(muc.get("doc_code") or ""))
        law_name = _chuan_hoa_khoang_trang(str(muc.get("law_name") or "")) or orig_law_name
        # Cú pháp [:max_quote_chars] cắt an toàn đoạn trích nguyên văn tối đa max_quote_chars ký tự
        quote_snippet = _chuan_hoa_khoang_trang(str(muc.get("quote_snippet") or ""))[:max_quote_chars]
        quote_ok, q_start, q_end = _tim_vi_tri_trich_dan(parent_text, quote_snippet)
        if not quote_ok:
            unverified_quote_count += 1

        char_start = int(payload.get("char_start") or 0)
        hop_le.append(
            {
                "citation_id": f"{task_id}-c{len(hop_le) + 1}",
                "chunk_id": cid,
                "short_label": _tao_short_label(article, clause, point, doc_code, clause_title),
                "law_name": law_name,
                "doc_code": doc_code,
                # Toán tử 'or' lấy tiêu đề điều khoản gốc nếu LLM bỏ trống article
                "article": article or clause_title,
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
    """Đóng gói tối đa 7 Parent Chunk thành XML <legal_context> an toàn chống Prompt Injection."""
    dong: list[str] = ["<legal_context>"]
    for idx, muc in enumerate(parent_chunks, start=1):
        payload = muc.get("payload") or {}
        cid = _thoat_the_xml_gia(str(muc.get("chunk_id") or ""))
        law = _thoat_the_xml_gia(str(payload.get("original_law_name") or ""))
        clause = _thoat_the_xml_gia(str(payload.get("law_clause_title") or ""))
        status = _thoat_the_xml_gia(str(payload.get("status") or ""))
        issue_date = _thoat_the_xml_gia(str(payload.get("issue_date") or ""))
        stage = _thoat_the_xml_gia(str(muc.get("source_stage") or ""))
        replaced_from = muc.get("replaced_from_chunk_id")
        # Toán tử if/else rút gọn: chỉ gắn thuộc tính replaces khi chunk này thay thế bản cũ
        replaces_attr = f' replaces="{_thoat_the_xml_gia(str(replaced_from))}"' if replaced_from else ""

        raw_text = _thoat_the_xml_gia(str(payload.get("text") or ""))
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
) -> dict[str, Any]:
    """Bước 6b: Gọi Main LLM (OpenRouter DeepSeek) trả lời 1 câu hỏi và hậu kiểm Python lớp 1."""
    limits = cfg.get("limits") or {}
    human_parts = [
        f"<user_question>\n{_thoat_the_xml_gia(q_main)}\n</user_question>",
        legal_xml,
    ]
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

        raw_kept = parsed.get("kept_citation_chunk_ids")
        kept_ids: list[str] = []
        if isinstance(raw_kept, list):
            for cid in raw_kept:
                cid_s = str(cid or "").strip()
                if cid_s in allowed_ids and cid_s not in kept_ids:
                    kept_ids.append(cid_s)

        # Cú pháp :.1f làm tròn thời gian kiểm duyệt còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - t0) * 1000:.1f}")
        return {
            "ok": True,
            "verdict": verdict,
            "cleaned_answer_text": str(parsed.get("cleaned_answer_text") or "").strip(),
            "kept_citation_chunk_ids": kept_ids,
            "removed_claims": [str(x).strip() for x in (parsed.get("removed_claims") or []) if str(x).strip()],  # Lọc các ý đã bị loại
            "issues": [str(x).strip() for x in (parsed.get("issues") or []) if str(x).strip()],  # Lọc danh sách vấn đề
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
    kept_set = set(verifier_res.get("kept_citation_chunk_ids") or [])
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
    if ans_status == "sufficient" and verifier_res.get("removed_claims"):
        ans_status = "partial"
    # Toán tử if/else rút gọn: chỉ cần web search nếu không còn đủ ý trả lời trọn vẹn
    needs_web = ans_status != "sufficient"
    return (cleaned_text, kept_cites, ans_status, needs_web)


def _tao_answer_khong_goi_llm(
    task_res: dict[str, Any],
    status: str,
    answer_status: str,
    answer_text: str,
    needs_web_search: bool,
    low_relevance: bool,
    verify_status: str,
    start: float,
    error_msg: str = "",
) -> dict[str, Any]:
    """Tạo JSON chuẩn cho các ca skipped, low_relevance hoặc lỗi nhánh riêng."""
    # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "task_id": str(task_res.get("task_id") or "t1"),
        "order": int(task_res.get("order") or 1),
        "q_main": str(task_res.get("q_main") or ""),
        "q_policy": str(task_res.get("q_policy") or ""),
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
            "input_chunk_count": len(task_res.get("parent_chunks") or []),
            "valid_citation_count": 0,
            "dropped_hallucinated_citations": [],
            "unverified_quote_count": 0,
            "elapsed_ms": elapsed_ms,
            "error": error_msg,
        },
    }


def tra_loi_va_kiem_duyet_mot_task(
    task_res: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    prompts: dict[str, str] | None = None,
    llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Chạy độc lập Main LLM (6b) -> Hậu kiểm Python -> Kiểm duyệt (6b2) (+ viết lại tối đa 1 lần) cho 1 Qi."""
    start = time.perf_counter()
    if cfg is None:
        cfg = load_config()
    if prompts is None:
        prompts = load_prompts()

    limits = cfg.get("limits") or {}
    task_id = str(task_res.get("task_id") or "t1")
    order = int(task_res.get("order") or 1)
    q_main = str(task_res.get("q_main") or "").strip()
    q_policy = str(task_res.get("q_policy") or "")
    t_status = str(task_res.get("status") or "ok")
    t_meta = task_res.get("meta") or {}
    low_rel = bool(t_meta.get("low_relevance", False))

    # Cắt tối đa 7 Parent Chunk của riêng task này
    max_chunks = int(limits.get("max_chunks_per_task", 7))
    # Cú pháp [:max_chunks] giữ đúng tối đa max_chunks (7) Parent đầu vào
    parent_chunks = list(task_res.get("parent_chunks") or [])[:max_chunks]

    # Nhánh 1: task bị chặn từ Node 2/3 -> bỏ qua sạch, 0 tốn token
    if t_status == "skipped" or not q_main:
        return _tao_answer_khong_goi_llm(
            task_res, "skipped", "skipped", "", False, low_rel, "skipped", start
        )

    # Nhánh 2: Node 3 gắn lỗi kết nối hoặc không có chunk -> cô lập lỗi riêng câu này
    if t_status == "error" or not parent_chunks:
        return _tao_answer_khong_goi_llm(
            task_res, "error", "error",
            "Không truy xuất được văn bản luật cho câu hỏi này, vui lòng thử lại hoặc chọn Tra cứu sâu Internet.",
            True, low_rel, "skipped_error", start,
            error_msg=str(t_meta.get("error") or "Không có Parent Chunk nào từ Node 3."),
        )

    # Nhánh 3: Câu hỏi ngoài phạm vi kho luật (Cosine < 0.55) -> không ép Main LLM bịa luật
    if low_rel:
        return _tao_answer_khong_goi_llm(
            task_res, "ok", "insufficient",
            "Chưa tìm thấy căn cứ pháp lý phù hợp trong kho văn bản Luật Giáo dục hiện có. Bạn có thể chọn Tra cứu sâu Internet cho câu hỏi này.",
            True, True, "skipped_low_relevance", start,
            error_msg="Độ tương đồng Cosine thấp hơn ngưỡng liên quan.",
        )

    legal_xml = _dung_khung_legal_context(
        parent_chunks, max_chunk_chars=int(limits.get("max_chunk_chars_in_prompt", 4000))
    )
    # Set comprehension khóa tập chunk_id thật để hậu kiểm cả Main lẫn Verifier
    allowed_ids = {str(c["chunk_id"]) for c in parent_chunks if c.get("chunk_id")}
    max_rewrites = max(0, int(limits.get("max_rewrite_attempts", 1)))
    verifier_enabled = bool((cfg.get("verifier_model") or {}).get("enabled", True))

    try:
        # Bước 6b: Gọi Main LLM lần đầu
        draft = _goi_main_llm(
            task_id, q_main, parent_chunks, legal_xml, prompts, cfg, llm_runner=llm_runner
        )
        all_dropped = list(draft["dropped_ids"])
        unverified_quotes = draft["unverified_quotes"]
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
                verify_info["status"] = "verifier_error"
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
                )
                all_dropped.extend(draft_2["dropped_ids"])
                unverified_quotes = draft_2["unverified_quotes"]
                main_fallback = main_fallback or draft_2["fallback"]
                draft = draft_2
                final_text = draft_2["answer_text"]
                final_cites = draft_2["citations"]
                final_status = draft_2["answer_status"]
                needs_web = final_status != "sufficient"

                # Vòng kiểm duyệt chốt cuối (final_pass=True -> cấm gọi viết lại lần 2)
                v2 = _goi_verifier_agent(
                    q_main, legal_xml, draft_2, allowed_ids,
                    final_pass=True,
                    prompts=prompts, cfg=cfg, llm_runner=llm_runner,
                )
                verify_info["rewrite_attempts"] = rewrite_attempts
                verify_info["elapsed_ms"] = float(f"{verify_info['elapsed_ms'] + v2['elapsed_ms']:.1f}")  # Cộng tổng thời gian 2 lần kiểm duyệt
                verify_info["provider"] = v2["provider"]
                verify_info["model"] = v2["model"]
                verify_info["fallback"] = verify_info["fallback"] or v2["fallback"]
                verify_info["removed_claims"] = list(v2["removed_claims"])
                verify_info["issues"] = list(v2["issues"])
                verify_info["error"] = v2["error"]

                if not v2["ok"]:
                    verify_info["status"] = "verifier_error"
                elif v2["verdict"] == "pass":
                    verify_info["status"] = "pass_after_rewrite"
                else:
                    final_text, final_cites, final_status, needs_web = _ap_dung_cat_bo_kiem_duyet(draft_2, v2)
                    verify_info["status"] = "pruned_after_rewrite"

        # Bảo đảm cuối: không bao giờ để 'sufficient' khi không có bất kỳ citation hợp lệ nào
        if final_status == "sufficient" and not final_cites:
            final_status = "partial"
            needs_web = True

        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_policy,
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

    # Tùy chọn bỏ qua gọi thêm LLM khi chỉ có 1 câu (tiết kiệm 1–2s và token)
    skip_single = bool((cfg.get("limits") or {}).get("skip_summarize_when_single_task", True))
    summary_cfg = cfg.get("summary_model") or {}
    if not summary_cfg.get("enabled", True) or (skip_single and len(active_items) == 1):
        # List comprehension tạo điểm chính trực tiếp từ kết quả đã kiểm duyệt
        key_points = [
            {
                "task_id": str(a["task_id"]),
                "headline": _chuan_hoa_khoang_trang(str(a.get("answer_text") or ""))[:160],  # Cắt gọn 160 ký tự đầu
                "status": str(a.get("answer_status") or ""),
                "citation_chunk_ids": [str(c["chunk_id"]) for c in (a.get("citations") or [])],  # Lấy đúng chunk_id gốc
            }
            for a in active_items
        ]
        return {
            "status": "skipped_single" if len(active_items) == 1 else "disabled",
            "overview_text": key_points[0]["headline"] if len(key_points) == 1 else "",  # Giữ tóm tắt dòng đầu khi chỉ có 1 câu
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
        key_points: list[dict[str, Any]] = []
        for kp in (parsed.get("key_points") or []):
            if not isinstance(kp, dict):
                continue
            tid = str(kp.get("task_id") or "").strip()
            if tid not in allowed_by_task:
                continue
            # List comprehension chỉ giữ các chunk_id có thật trong câu trả lời đã kiểm duyệt
            safe_ids = [str(cid) for cid in (kp.get("citation_chunk_ids") or []) if str(cid) in allowed_by_task[tid]]
            key_points.append({
                "task_id": tid,
                "headline": _chuan_hoa_khoang_trang(str(kp.get("headline") or "")),
                "status": str(kp.get("status") or ""),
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
    # List comprehension gom danh sách task_id kỳ vọng từ Node 3
    expected_ids = [str(t.get("task_id") or "") for t in expected_tasks if t.get("task_id")]
    # Set comprehension gom các task_id duy nhất đã có câu trả lời
    completed_ids = {str(a.get("task_id") or "") for a in answer_items if a.get("task_id")}
    # List comprehension tìm bất kỳ task_id nào còn thiếu
    pending_ids = [tid for tid in expected_ids if tid not in completed_ids]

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
        total_cites += int(m.get("valid_citation_count") or 0)
        total_dropped += len(m.get("dropped_hallucinated_citations") or [])

    if not expected_ids:
        status = "empty_input"
    elif skip == len(answer_items):
        status = "all_skipped"
    elif err == 0 and not pending_ids:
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
        "all_tasks_done": len(pending_ids) == 0 and len(completed_ids) == len(expected_ids),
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
    """Lưu JSON kết quả từng câu & summary theo phiên (khử ký tự nguy hiểm chống path traversal)."""
    if cfg is None:
        cfg = load_config()
    limits = cfg.get("limits") or {}
    if not limits.get("save_json_log", True):
        return None

    safe_sid = re.sub(r"[^A-Za-z0-9_\-]", "_", str(session_id or "").strip())
    if not safe_sid:
        return None
    log_dir = PROJECT_ROOT / str(limits.get("json_log_dir") or "ingestion_chunk/output/answer_sessions")
    log_dir.mkdir(parents=True, exist_ok=True)
    tep = log_dir / f"{safe_sid}.json"
    record = {
        "session_id": safe_sid,
        # Toán tử 'or' dùng timestamp giờ VN làm turn_id mặc định nếu caller không truyền
        "turn_id": str(turn_id or datetime.now(_VN_TZ).strftime("turn-%Y%m%d%H%M%S")),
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
    if not tasks:
        return {
            "answer_items": [],
            "summary": None,
            "node6_meta": _kiem_tra_gate_va_meta([], [], start),
        }

    max_workers = max(1, int((cfg.get("limits") or {}).get("max_workers", 5)))
    ket_qua: list[dict[str, Any]] = []
    if len(tasks) == 1:
        ket_qua.append(tra_loi_va_kiem_duyet_mot_task(tasks[0], cfg=cfg, prompts=prompts, llm_runner=llm_runner))
    else:
        so_luong = min(max_workers, len(tasks))
        with ThreadPoolExecutor(max_workers=so_luong) as pool:
            # List comprehension chạy song song từng cặp Main + Kiểm duyệt cho mỗi câu Qi
            futures = [pool.submit(tra_loi_va_kiem_duyet_mot_task, t, cfg, prompts, llm_runner) for t in tasks]
            for fut in futures:
                ket_qua.append(fut.result())

    # Sắp xếp đúng thứ tự t1..tN (lambda lấy khóa "order")
    ket_qua.sort(key=lambda muc: int(muc.get("order", 0)))
    summary = _tao_summary(ket_qua, cfg=cfg, prompts=prompts, llm_runner=llm_runner)
    meta = _kiem_tra_gate_va_meta(tasks, ket_qua, start)
    out = {"answer_items": ket_qua, "summary": summary, "node6_meta": meta}

    session_id = str(state.get("session_id") or "").strip()
    if session_id:
        saved = luu_ket_qua_json(out, session_id=session_id, turn_id=str(state.get("turn_id") or ""), cfg=cfg)
        if saved is not None:
            meta["saved_json_path"] = str(saved)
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
        # List comprehension tạo đúng 1 nhánh Send() cho từng câu hỏi
        return [Send("6b_answerAndVerifyTask", {"task_res": t}) for t in tasks]

    def _answer_and_verify_node(payload: dict[str, Any]) -> dict[str, Any]:
        """Bước 6b + 6b2: Trả lời và kiểm duyệt độc lập đúng 1 câu Qi."""
        kq = tra_loi_va_kiem_duyet_mot_task(payload["task_res"], llm_runner=llm_runner)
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
        sorted_items.sort(key=lambda muc: int(muc.get("order", 0)))

        summary = _tao_summary(sorted_items, cfg=cfg, prompts=prompts, llm_runner=llm_runner)
        meta = _kiem_tra_gate_va_meta(tasks, sorted_items, started_at)
        out = {"answer_items": sorted_items, "summary": summary, "node6_meta": meta}

        session_id = str(state.get("session_id") or "").strip()
        if session_id:
            saved = luu_ket_qua_json(out, session_id=session_id, turn_id=str(state.get("turn_id") or ""), cfg=cfg)
            if saved is not None:
                meta["saved_json_path"] = str(saved)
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
