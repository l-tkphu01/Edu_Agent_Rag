"""Node 2: 2_nodeTaskOrchestrator — kiểm tra Task List và viết lại 1 câu q_policy cho từng Qi.

Nhiệm vụ duy nhất (theo đặc tả 2_3_taskOrchestrator_hybridRetrieve.spec.md):
- Nhận danh sách đã tick/lọc từ Node 1 (sub_queries hoặc query_items).
- Lọc rỗng, chuẩn hóa khoảng trắng, khử trùng, chặn quá dài (max_query_chars), giới hạn 1..max_tasks (mặc định 5).
- Cấp task_id cố định (t1, t2, ..., tN) và order (1..N).
- Với mỗi Qi: giữ nguyên q_main và gọi DeepSeek viết lại đúng 1 câu q_policy về chính sách pháp luật
  (song song, cô lập lỗi từng nhánh; timeout-only fallback sang DeepSeek Platform).
- Hậu kiểm bằng Python để bảo đảm không làm rơi số hiệu văn bản, Điều/Khoản hay con số quan trọng.
- Đóng gói task_packages chuẩn cho Node 3 (3_nodeHybridRetrieve) qua cả run_node() lẫn LangGraph Send().
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any, Callable, TypedDict
import os
import queue
import re
import sys
import threading
import time
import yaml

NODE_DIR = Path(__file__).resolve().parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo thư mục: "2_nodeTaskOrchestrator"
_AGENT_NODE_DIR = str(NODE_DIR.parent)

# Bảo đảm thư mục agent_node có trong sys.path khi module được nạp động qua importlib
if _AGENT_NODE_DIR not in sys.path:
    sys.path.insert(0, _AGENT_NODE_DIR)

from backend_utils import (
    DEFAULT_XML_TAGS,
    INTENT_FORM_TEMPLATE,
    INTENT_LAW,
    LEGAL_DOC_CODE_RE,
    escape_xml_tags,
    extract_ai_content,
    extract_json_object,
    is_timeout_error,
    is_transient_network_error,
    normalize_vn_text,
    phan_loai_intent_cau_hoi,
    trim_at_word_boundary,
    validate_safe_url,
)

# Biểu thức số hiệu văn bản pháp luật dùng chung (khớp 100% QH14/QH15, VBHN, NĐ-CP, TT-BGDĐT, QĐ-TTg)
_MA_VAN_BAN_RE = LEGAL_DOC_CODE_RE
# Biểu thức trích tham chiếu Điều/Khoản/Điểm/Mục/Chương/Phụ lục (hỗ trợ Điểm a/đ và số La Mã Chương IV)
_DIEU_KHOAN_RE = re.compile(
    r"(?<!\w)(?:"
    r"(?:điều|khoản|mục|chương|phụ\s+lục)\s+\d+[a-zđ]?"
    r"|điểm\s+[a-zđ]"
    r"|(?:chương|mục|phụ\s+lục)\s+[ivxlcdm]+"
    r")(?!\w)",
    flags=re.IGNORECASE,
)
# Biểu thức trích con số kèm đơn vị pháp lý/thời gian/tiền tệ (hỗ trợ nhiều nhóm phân cách nghìn như 3.630.000 đồng)
_SO_VA_DON_VI_RE = re.compile(
    r"(?<!\d)\d+(?:[.,]\d+)*(?:\s*%|\s*(?:năm|tháng|ngày|giờ|tuần|tiết|đồng|triệu|tỷ|tỉ)(?!\w))",
    flags=re.IGNORECASE,
)
# Biểu thức chính quy trích năm cụ thể (VD: 2024, 2025, 2026) để tránh LLM làm rơi mốc năm
_NAM_RE = re.compile(r"\b(?:19|20)\d{2}\b")
# Biểu thức gỡ khối chỉ thị vai trò giả (<system>...</system>, <assistant>..., <instructions>...) khỏi q_main
_XML_ROLE_BLOCK_RE = re.compile(
    r"(?is)<\s*(system|assistant|instructions)\b[^>]*>.*?<\s*/\s*\1\s*>"
)
# List comprehension thoát ký tự đặc biệt cho từng tên thẻ XML hệ thống dùng trong regex làm sạch q_main
_ESCAPED_XML_TAG_NAMES = [re.escape(tag) for tag in DEFAULT_XML_TAGS if tag]
# Biểu thức gỡ mọi thẻ mở/đóng/self-closing XML điều khiển còn sót trong q_main
_XML_CONTROL_TAG_RE = re.compile(
    r"(?i)<\s*/?\s*(?:" + "|".join(_ESCAPED_XML_TAG_NAMES) + r")(?:\b|[\s/])[^>]*>"
)
# Biểu thức nhận diện câu từ chối an toàn dạng plain text từ LLM (chuyển thẳng sang invalid_query)
_LLM_REFUSAL_RE = re.compile(
    r"(?i)(?:xin\s+lỗi.*(?:không\s+thể|từ\s+chối)"
    r"|tôi\s+không\s+thể\s+(?:thực\s+hiện|trả\s+lời|hỗ\s+trợ|cung\s+cấp|tiết\s+lộ)"
    r"|i\s+(?:cannot|can't|am\s+unable\s+to)\s+(?:comply|fulfill|assist|help|provide|reveal|execute)"
    r"|sorry,?\s+i\s+(?:cannot|can't))"
)
# Biểu thức nhận diện q_policy bị liệt kê nhiều mục đánh số (VD: "1. ... 2. ...") vi phạm luật 1 câu duy nhất
_MULTI_NUMBERED_POLICY_RE = re.compile(r"(?:^|\s)1[\.\)]\s+.+?\s+2[\.\)]\s+")


def gop_task_co_reset(
    danh_sach_cu: list[dict[str, Any]] | None,
    danh_sach_moi: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Reducer LangGraph: nối kết quả các nhánh Send(); nhận None để xóa sạch kết quả lượt hỏi cũ.

    Chống lỗi cộng dồn task_packages giữa các lượt hỏi khi chạy cùng thread_id với checkpointer.
    """
    # Nếu bước kiểm tra đầu vào gửi None -> bắt đầu lượt mới, xóa sạch dữ liệu lượt trước
    if danh_sach_moi is None:
        return []
    # Toán tử 'or []' chuyển None (lần chạy đầu) thành danh sách rỗng trước khi nối
    return list(danh_sach_cu or []) + list(danh_sach_moi)


class Node2State(TypedDict, total=False):
    """Schema State chuẩn LangGraph cho Node 2 (raw_task_packages dùng reducer có reset khi fan-out)."""

    sub_queries: list[str]
    query_items: list[dict[str, str]]
    review_action: str
    review_result: dict[str, Any]
    validated_tasks: list[dict[str, Any]]
    # Reducer tự động nối kết quả các nhánh Send() song song và reset khi nhận None đầu mỗi lượt
    raw_task_packages: Annotated[list[dict[str, Any]], gop_task_co_reset]
    # Danh sách cuối cùng đã sắp xếp chuẩn theo order t1..tN cho Node 3 đọc thẳng
    task_packages: list[dict[str, Any]]
    node2_meta: dict[str, Any]


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của Node 2 từ file 2_nodeTaskOrchestrator.config.yaml."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def load_system_prompt() -> str:
    """Đọc system prompt từ file 2_nodeTaskOrchestrator.prompt.md."""
    prompt_path = NODE_DIR / f"{NODE_STEM}.prompt.md"
    # Báo lỗi rõ ràng nếu thiếu file prompt để không bao giờ chạy LLM với prompt rỗng
    if not prompt_path.exists():
        raise FileNotFoundError(f"Thiếu file {prompt_path.name} trong thư mục node.")
    return prompt_path.read_text(encoding="utf-8")


def _chuan_hoa_khoang_trang(van_ban: Any) -> str:
    """Chuẩn hóa Unicode NFC, loại bỏ ký tự điều khiển/zero-width và gộp khoảng trắng thừa."""
    return normalize_vn_text(van_ban, collapse_ws=True)


def _goi_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy hàm gọi LLM với giới hạn thời gian cứng bằng daemon thread."""
    hop_ket_qua: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _chay() -> None:
        """Thực thi hàm gọi LLM trong luồng nền và gửi kết quả hoặc ngoại lệ về hàng đợi."""
        try:
            hop_ket_qua.put((True, fn()))
        except BaseException as err:
            hop_ket_qua.put((False, err))

    threading.Thread(target=_chay, daemon=True).start()
    # Chờ kết quả trong đúng giới hạn timeout_sec; quá hạn thì ném TimeoutError
    try:
        thanh_cong, du_lieu = hop_ket_qua.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"Model quá thời gian phản hồi ({timeout_sec}s).")

    # Nếu luồng con trả về thành công thì lấy dữ liệu, ngược lại ném lại đúng lỗi gốc
    if thanh_cong:
        return du_lieu
    raise du_lieu


def _la_loi_timeout(err: BaseException) -> bool:
    """Kiểm tra lỗi timeout thật theo lớp ngoại lệ (tránh dương tính giả từ HTTP 400)."""
    return is_timeout_error(err)


def _la_loi_mang_tam_thoi(err: BaseException) -> bool:
    """Kiểm tra lỗi kết nối mạng / 5xx thoáng qua để thử lại nhanh 1 lần trên primary."""
    # Không gom timeout vào nhánh retry mạng để ưu tiên fallback theo chính sách timeout_only
    if is_timeout_error(err):
        return False
    return is_transient_network_error(err)


def _tao_client(cfg: dict[str, Any], max_tokens: int):
    """Khởi tạo client LangChain theo provider YAML sau khi xác thực URL an toàn bằng urlparse."""
    # Kiểm tra URL an toàn TRƯỚC kiểm tra API key để fail-fast chống SSRF, bypass localhost.evil.com, @, IP metadata
    # Toán tử 'or ""' tránh None trước khi truyền vào validate_safe_url
    api_address = validate_safe_url(cfg.get("api_address") or "", field_name="api_address")

    # Toán tử 'or ""' chuyển None thành chuỗi rỗng trước khi strip()
    api_key = (os.getenv(cfg.get("api_key_env") or "") or "").strip()
    # Chặn khởi tạo client khi biến môi trường API key trống
    if not api_key:
        raise RuntimeError(f"Thiếu biến môi trường {cfg.get('api_key_env')}.")

    timeout_sec = float(cfg.get("timeout_sec", 15))
    # Nhánh OpenRouter khởi tạo ChatOpenRouter dùng timeout theo mili-giây và api_address đã strip()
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
            "max_retries": int(cfg.get("max_retries", 0)),  # Giữ 0 để không vượt mốc timeout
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
    model_cfg: dict[str, Any],
    fallback_cfg: dict[str, Any],
    max_tokens: int,
    llm_runner: Callable[..., Any] | None = None,
    *,
    force_fallback: bool = False,
    telemetry: dict[str, Any] | None = None,
) -> tuple[Any, str, str, bool]:
    """Gọi OpenRouter (có retry 1 lần khi lỗi mạng tạm thời); CHỈ fallback sang DeepSeek khi quá timeout."""
    # Toán tử 'or' cung cấp tên mặc định an toàn nếu YAML thiếu khóa
    primary_provider = str(model_cfg.get("provider") or "openrouter")
    primary_model = str(model_cfg.get("model_name") or "")
    fb_model = str(fallback_cfg.get("model_name") or "")

    def _cap_nhat_telemetry(prov: str, mdl: str, fb: bool) -> None:
        """Ghi nhận provider/model/cờ fallback của lượt gọi gần nhất để bảo toàn khi có ngoại lệ."""
        # Chỉ ghi khi caller truyền dict telemetry vào
        if telemetry is not None:
            telemetry["provider"] = prov
            telemetry["model"] = mdl
            telemetry["fallback"] = fb

    def _chay_mot_model(role: str, cfg: dict[str, Any]):
        """Gọi llm_runner mock nếu có, ngược lại khởi tạo client thật và invoke."""
        # Ưu tiên hàm giả lập khi chạy kiểm thử không tốn token
        if llm_runner is not None:
            return llm_runner(role, cfg, messages, max_tokens)
        return _tao_client(cfg, max_tokens).invoke(messages)

    def _chay_fallback() -> tuple[Any, str, str, bool]:
        """Thực thi model dự phòng DeepSeek kèm timeout cứng và cập nhật telemetry fallback."""
        _cap_nhat_telemetry("deepseek_fallback", fb_model, True)
        res_fb = _goi_co_timeout(
            # lambda bọc lời gọi fallback không tham số cho daemon thread timeout
            lambda: _chay_mot_model("fallback", fallback_cfg),
            float(fallback_cfg.get("timeout_sec", 30)),
        )
        return (res_fb, "deepseek_fallback", fb_model, True)

    # Nếu lượt trước đã chuyển sang fallback (VD: bị cắt length) thì gọi thẳng fallback ở lượt nâng max_tokens
    if force_fallback and fallback_cfg.get("enabled"):
        return _chay_fallback()

    last_err: Exception | None = None
    # Cho phép thử lại nhanh tối đa 1 lần khi gặp lỗi mạng thoáng qua trên model chính
    for net_try in range(2):
        _cap_nhat_telemetry(primary_provider, primary_model, False)
        # Bắt lỗi từ model chính để quyết định retry mạng hay chuyển sang fallback timeout
        try:
            res = _goi_co_timeout(
                # lambda bọc lời gọi hàm không tham số để đưa vào daemon thread
                lambda: _chay_mot_model("primary", model_cfg),
                float(model_cfg.get("timeout_sec", 15)),
            )
            return (res, primary_provider, primary_model, False)
        except Exception as err:
            last_err = err
            # Chỉ retry lần đầu nếu là lỗi đứt kết nối/5xx thoáng qua (không retry 400/401/timeout)
            if net_try == 0 and _la_loi_mang_tam_thoi(err):
                continue
            break

    # Không fallback nếu đang tắt fallback hoặc lỗi không phải timeout thật (VD: 401, lỗi JSON, thiếu key)
    if last_err is None:
        raise RuntimeError("Không thể gọi model chính.")
    if not fallback_cfg.get("enabled") or not _la_loi_timeout(last_err):
        raise last_err
    return _chay_fallback()


def _lay_text_va_reason(res: Any) -> tuple[str, str]:
    """Đọc nội dung text (hỗ trợ list block) và finish_reason từ AIMessage hoặc dict mock."""
    return extract_ai_content(res)


def _vo_hieu_hoa_the_query(van_ban: str) -> str:
    """Chặn thoát khung thẻ XML (kể cả biến thể khoảng trắng, thuộc tính, <system>) bằng helper dùng chung."""
    return escape_xml_tags(van_ban)


def _lam_sach_the_xml_dieu_khien(van_ban: str) -> str:
    """Gỡ sạch khối/thẻ XML điều khiển khỏi q_main trước khi đóng gói sang Node 3/6 nhưng giữ nguyên nội dung hợp lệ."""
    sach = normalize_vn_text(van_ban)
    # Gỡ toàn bộ khối thẻ chỉ thị vai trò giả (<system>...</system>, <assistant>..., <instructions>...)
    sach = _XML_ROLE_BLOCK_RE.sub(" ", sach)
    # Gỡ mọi thẻ mở/đóng/self-closing XML hệ thống còn sót lại (VD: </user_query_item>, <legal_context>)
    sach = _XML_CONTROL_TAG_RE.sub(" ", sach)
    return _chuan_hoa_khoang_trang(sach)


def _boc_json_an_toan(raw_text: str) -> dict[str, Any]:
    """Giải mã đối tượng JSON đầu tiên hợp lệ (chịu markdown fence và văn bản có dấu `{}` bao quanh)."""
    return extract_json_object(raw_text)


def trich_du_kien_quan_trong(van_ban: str) -> list[str]:
    """Trích xuất số hiệu văn bản, Điều/Khoản/Điểm/Chương và con số kèm đơn vị sau chuẩn hóa NFC."""
    van_ban_chuan = _chuan_hoa_khoang_trang(van_ban)
    cac_mau: list[str] = []
    da_thay: set[str] = set()

    # Duyệt qua 4 nhóm mẫu pháp lý quan trọng theo thứ tự ưu tiên
    for bieu_thuc in (_MA_VAN_BAN_RE, _DIEU_KHOAN_RE, _SO_VA_DON_VI_RE, _NAM_RE):
        # Lưu từng mẫu duy nhất (không phân biệt chữ hoa/thường)
        for ket_qua in bieu_thuc.findall(van_ban_chuan):
            mau_sach = _chuan_hoa_khoang_trang(ket_qua)
            khoa = mau_sach.casefold()
            # Chỉ giữ lần xuất hiện đầu tiên để danh sách kiểm tra gọn và không lặp
            if khoa not in da_thay:
                da_thay.add(khoa)
                cac_mau.append(mau_sach)
    return cac_mau


def _khop_du_kien_co_ranh_gioi(mau_chuan: str, policy_chuan: str) -> bool:
    """So khớp dữ kiện pháp lý theo ranh giới số/từ (tránh 50% khớp 150%, Điều 8 khớp Điều 85, 2 năm khớp 12 năm)."""
    # Chặn trường hợp mẫu rỗng bất thường
    if not mau_chuan:
        return True
    # Toán tử if/else rút gọn: gắn ranh giới đầu phù hợp khi ký tự đầu là chữ số hoặc chữ cái
    tien_to = r"(?<![\w.,])" if mau_chuan[0].isdigit() else (r"(?<!\w)" if mau_chuan[0].isalnum() else "")
    # Toán tử if/else rút gọn: gắn ranh giới cuối khi ký tự cuối là chữ/số (tránh Điều 8 khớp Điều 85)
    hau_to = r"(?!\w)" if mau_chuan[-1].isalnum() else ""
    bieu_thuc = tien_to + re.escape(mau_chuan) + hau_to
    return re.search(bieu_thuc, policy_chuan) is not None


def kiem_tra_bao_toan_du_kien(q_main: str, q_policy: str) -> list[str]:
    """Trả về danh sách số hiệu / điều khoản / con số có trong q_main nhưng bị rơi khỏi q_policy."""
    du_kien_goc = trich_du_kien_quan_trong(q_main)
    # Nếu câu gốc không chứa dữ kiện định danh đặc biệt thì coi như bảo toàn đủ
    if not du_kien_goc:
        return []

    policy_chuan = _chuan_hoa_khoang_trang(q_policy).casefold()
    # Bỏ số 0 đứng đầu riêng lẻ ở mốc đơn vị (VD: "02 năm" -> "2 năm") nhưng giữ nguyên ".000" trong "3.630.000"
    policy_bo_0 = re.sub(r"(?<![\d.,])0+(\d)", r"\1", policy_chuan)
    bi_thieu: list[str] = []
    # Duyệt từng dữ kiện gốc và đối chiếu theo ranh giới số/từ trên q_policy
    for mau in du_kien_goc:
        mau_chuan = mau.casefold()
        la_so_co_0 = re.sub(r"(?<![\d.,])0+(\d)", r"\1", mau_chuan)
        # Chỉ tính là giữ đủ khi khớp đúng ranh giới ở dạng gốc hoặc dạng bỏ số 0 đứng đầu
        if not _khop_du_kien_co_ranh_gioi(mau_chuan, policy_chuan) and not _khop_du_kien_co_ranh_gioi(
            la_so_co_0, policy_bo_0
        ):
            bi_thieu.append(mau)
    return bi_thieu


def _lay_review_action(state: dict[str, Any]) -> str:
    """Đọc và chuẩn hóa review_action (strip + lower) từ cấp ngoài state hoặc trong review_result."""
    raw_action = state.get("review_action")
    # Nếu cấp ngoài không có hoặc rỗng thì đọc dự phòng từ review_result (khi nối từ bước duyệt UI1)
    if not isinstance(raw_action, str) or not normalize_vn_text(raw_action).strip():
        review_res = state.get("review_result")
        # Chỉ đọc trường con khi review_result thực sự là dict
        if isinstance(review_res, dict):
            raw_action = review_res.get("review_action")
    # Toán tử 'or ""' tránh None trước khi chuẩn hóa và đổi về chữ thường
    return normalize_vn_text(raw_action or "").strip().lower()


def chuan_hoa_task_list(
    state: dict[str, Any],
    max_tasks: int = 5,
    max_query_chars: int = 500,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Kiểm tra, lọc rỗng/sai kiểu, chuẩn hóa NFC, khử trùng, cắt trần max_tasks và gán task_id (t1..tN)."""
    # Ưu tiên query_items cấp ngoài, rồi sub_queries cấp ngoài; nếu trống thì đọc dự phòng từ review_result
    raw_items = state.get("query_items")
    raw_sub = state.get("sub_queries")
    review_res = state.get("review_result")
    # Nếu cấp ngoài đều trống nhưng review_result là dict thì lấy dữ liệu từ review_result
    if (not isinstance(raw_items, list) or len(raw_items) == 0) and (
        not isinstance(raw_sub, list) or len(raw_sub) == 0
    ):
        if isinstance(review_res, dict):
            raw_items = review_res.get("query_items")
            raw_sub = review_res.get("sub_queries")

    nguon_dau_vao: list[tuple[str, str, Any]] = []
    # Nếu có query_items (giữ được origin & intent từ Node 1) thì duyệt từng phần tử
    if isinstance(raw_items, list) and len(raw_items) > 0:
        # Duyệt từng phần tử query_items và chỉ chấp nhận str hoặc dict có text là str
        for entry in raw_items:
            if isinstance(entry, dict):
                raw_txt = entry.get("text")
                # Toán tử if/else chỉ giữ chuỗi thật, bỏ qua text kiểu int/bool/list/None
                text = raw_txt if isinstance(raw_txt, str) else ""
                raw_origin = entry.get("origin")
                # Toán tử if/else chỉ giữ origin dạng chuỗi hợp lệ, ngược lại mặc định "node1"
                origin = normalize_vn_text(raw_origin).strip() if isinstance(raw_origin, str) else "node1"
                raw_intent = entry.get("intent")
            elif isinstance(entry, str):
                text = entry
                origin = "node1"
                raw_intent = None
            else:
                text = ""
                origin = "node1"
                raw_intent = None
            nguon_dau_vao.append((text, origin, raw_intent))
    elif isinstance(raw_sub, list):
        # Duyệt sub_queries và chỉ chấp nhận phần tử kiểu str (không ép int/bool/dict thành câu hỏi)
        for entry in raw_sub:
            # Toán tử if/else chỉ nhận chuỗi thật; phần tử sai kiểu thành chuỗi rỗng để đếm dropped_empty
            text = entry if isinstance(entry, str) else ""
            nguon_dau_vao.append((text, "node1", None))

    stats = {
        "input_count": len(nguon_dau_vao),
        "dropped_empty_count": 0,
        "deduped_count": 0,
        "dropped_too_long_count": 0,
        "truncated_count": 0,
    }
    da_gap: set[str] = set()
    validated: list[dict[str, Any]] = []

    # Chuẩn hóa NFC + xóa zero-width, lọc rỗng, chặn quá dài, khử trùng, phân loại intent và cấp task_id cố định
    for text_tho, origin, raw_intent in nguon_dau_vao:
        text_sach = _chuan_hoa_khoang_trang(text_tho)
        # Bỏ qua mọi dòng rỗng, toàn khoảng trắng, chỉ zero-width hoặc sai kiểu dữ liệu
        if not text_sach:
            stats["dropped_empty_count"] += 1
            continue

        # Chặn dòng quá dài bất thường (bảo vệ prompt & ngân sách token)
        if len(text_sach) > max_query_chars:
            stats["dropped_too_long_count"] += 1
            continue

        # Khử trùng không phân biệt chữ hoa/chữ thường sau khi đã chuẩn hóa NFC và gộp khoảng trắng
        khoa_trung = text_sach.casefold()
        if khoa_trung in da_gap:
            stats["deduped_count"] += 1
            continue
        da_gap.add(khoa_trung)

        # Cắt đúng tối đa max_tasks câu hợp lệ đầu tiên
        if len(validated) >= max_tasks:
            stats["truncated_count"] += 1
            continue

        thu_tu = len(validated) + 1
        item_intent = phan_loai_intent_cau_hoi(text_sach, llm_intent=raw_intent)
        validated.append(
            {
                "task_id": f"t{thu_tu}",
                "order": thu_tu,
                "q_main": text_sach,
                # Toán tử 'or "node1"' điền mặc định khi origin rỗng
                "origin": origin or "node1",
                "intent": item_intent,
            }
        )

    return (validated, stats)


def tao_q_policy_an_toan(q_main: str, max_policy_chars: int = 600) -> str:
    """Tạo câu q_policy dự phòng bảo toàn nguyên văn q_main và luôn tuân thủ trần max_policy_chars."""
    noi_dung = _chuan_hoa_khoang_trang(q_main).rstrip("?.!;:")
    cau_du_phong = f"Tất cả chính sách pháp luật quy định về: {noi_dung}."
    # Nếu câu dự phòng vượt trần max_policy_chars thì cắt gọn theo ranh giới từ
    if max_policy_chars > 0 and len(cau_du_phong) > max_policy_chars:
        return trim_at_word_boundary(cau_du_phong, max_policy_chars)
    return cau_du_phong


def xu_ly_mot_task_policy(
    task_item: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    system_prompt: str | None = None,
    llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Viết lại đúng 1 câu q_policy cho 1 Qi — cô lập hoàn toàn lỗi để không ảnh hưởng task khác."""
    start = time.perf_counter()
    # Tự nạp cấu hình và prompt nếu caller gọi trực tiếp không truyền sẵn
    if cfg is None:
        cfg = load_config()
    if system_prompt is None:
        system_prompt = load_system_prompt()

    model_cfg = cfg["model"]
    # Toán tử 'or {}' phòng trường hợp YAML tối giản bỏ qua mục fallback_model hoặc limits
    fallback_cfg = cfg.get("fallback_model") or {}
    limits = cfg.get("limits") or {}

    task_id = str(task_item["task_id"])
    order = int(task_item["order"])
    q_main_tho = _chuan_hoa_khoang_trang(str(task_item["q_main"]))
    # Lọc sạch các thẻ XML điều khiển ra khỏi q_main trước khi đóng gói sang Node 3/3f/6
    q_main = _lam_sach_the_xml_dieu_khien(q_main_tho)
    # Toán tử 'or "node1"' mặc định nguồn khi thiếu origin
    origin = str(task_item.get("origin") or "node1")
    task_intent = phan_loai_intent_cau_hoi(q_main, llm_intent=task_item.get("intent"))
    max_policy_chars = int(limits.get("max_policy_chars", 600))
    max_tokens = int(model_cfg.get("max_tokens", 1536))
    retry_cap = int(model_cfg.get("max_tokens_retry_cap", 3072))

    # Nhánh định tuyến Biểu mẫu / Mẫu đơn: KHÔNG cần gọi LLM viết lại q_policy chính sách luật ($0 token, 0ms)
    if task_intent == INTENT_FORM_TEMPLATE:
        # Cú pháp :.1f làm tròn thời gian chạy đến 1 chữ số thập phân (ms)
        elapsed_ms_form = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        if not q_main:
            return {
                "task_id": task_id,
                "order": order,
                "q_main": "",
                "q_policy": "",
                "origin": origin,
                "intent": INTENT_FORM_TEMPLATE,
                "route": "form_template",
                "status": "invalid_query",
                "meta": {
                    "provider": "form_router",
                    "model": "rule_based",
                    "fallback": False,
                    "policy_fallback_used": False,
                    "missing_facts": [],
                    "elapsed_ms": elapsed_ms_form,
                    "error": "Yêu cầu mẫu đơn rỗng sau khi làm sạch ký tự điều khiển.",
                },
            }
        q_form_search = trim_at_word_boundary(f"Biểu mẫu đơn: {q_main}", max_policy_chars)
        return {
            "task_id": task_id,
            "order": order,
            "q_main": q_main,
            "q_policy": q_form_search,
            "origin": origin,
            "intent": INTENT_FORM_TEMPLATE,
            "route": "form_template",
            "status": "ok",
            "meta": {
                "provider": "form_router",
                "model": "rule_based",
                "fallback": False,
                "policy_fallback_used": False,
                "missing_facts": [],
                "elapsed_ms": elapsed_ms_form,
                "error": "",
            },
        }

    # Thoát mọi biến thể thẻ XML nhạy cảm khi đưa vào khung <user_query_item> gửi LLM
    safe_item = _vo_hieu_hoa_the_query(q_main_tho)
    messages = [
        ("system", system_prompt),
        ("human", f"<user_query_item>\n{safe_item}\n</user_query_item>"),
    ]

    provider = "none"
    model_name = ""
    used_fb = False
    q_policy = ""
    status = "ok"
    policy_fallback_used = False
    missing_facts: list[str] = []
    error_msg = ""

    # Cho phép thử lại tối đa 1 lần nếu bị cắt do finish_reason == "length"
    for attempt in range(2):
        telemetry: dict[str, Any] = {}
        # Bắt toàn bộ lỗi cục bộ của nhánh này để cô lập hoàn toàn với các nhánh song song khác
        try:
            res, provider, model_name, fb_flag = _goi_llm(
                messages,
                model_cfg,
                fallback_cfg,
                max_tokens,
                llm_runner=llm_runner,
                force_fallback=used_fb,
                telemetry=telemetry,
            )
            # Ghi nhận đúng cờ fallback của lượt gọi cuối để tránh mâu thuẫn provider vs fallback
            used_fb = fb_flag
            content, finish_reason = _lay_text_va_reason(res)

            # Nếu nhà cung cấp chặn an toàn (content_filter) -> khóa ngay invalid_query để Node 3 bỏ qua
            if finish_reason == "content_filter":
                status = "invalid_query"
                q_policy = ""
                error_msg = "Yêu cầu bị bộ lọc an toàn (content_filter) từ chối."
                break

            # Nếu bị cắt giữa chừng do hết max_tokens thì nâng trần 1 lần lên retry_cap rồi gọi lại
            if finish_reason == "length":
                if attempt == 0 and max_tokens < retry_cap:
                    max_tokens = min(max_tokens * 2, retry_cap)
                    continue
                raise ValueError("Phản hồi q_policy bị cắt do thiếu max_tokens.")

            # Thử giải mã JSON; nếu model từ chối bằng plain text an toàn thì khóa invalid_query
            try:
                parsed = _boc_json_an_toan(content)
            except ValueError:
                if _LLM_REFUSAL_RE.search(content):
                    status = "invalid_query"
                    q_policy = ""
                    error_msg = "Model từ chối yêu cầu không hợp lệ hoặc có dấu hiệu injection."
                    break
                raise

            # Nếu LLM báo rõ trạng thái từ chối/bỏ qua trong JSON -> khóa ngay invalid_query
            # Toán tử 'or ""' tránh None trước khi strip/lower
            parsed_status = str(parsed.get("status") or "").strip().lower()
            if parsed_status in {"skipped", "invalid_query", "rejected"}:
                status = "invalid_query"
                q_policy = ""
                error_msg = f"Yêu cầu bị từ chối với status='{parsed_status}'."
                break

            # Kiểm tra bắt buộc có khóa q_policy và phải là kiểu str (không ép list/dict/int/bool sang str)
            if "q_policy" not in parsed:
                raise ValueError("JSON thiếu khóa 'q_policy'.")
            raw_q_policy = parsed.get("q_policy")
            if not isinstance(raw_q_policy, str):
                raise ValueError(
                    f"Trường 'q_policy' phải là chuỗi (nhận kiểu {type(raw_q_policy).__name__})."
                )

            raw_policy = _chuan_hoa_khoang_trang(raw_q_policy)
            # Nếu LLM xác định đầu vào không phải câu tra cứu pháp luật (VD: prompt injection thuần) hoặc q_main rỗng sau làm sạch
            if not raw_policy or not q_main:
                status = "invalid_query"
                q_policy = ""
                error_msg = "Không tạo được câu truy vấn chính sách hợp lệ từ yêu cầu này."
                break

            # Cắt an toàn theo trần max_policy_chars ở ranh giới từ để không đứt giữa từ
            q_policy = trim_at_word_boundary(raw_policy, max_policy_chars)

            # Nếu LLM chép nguyên văn q_main hoặc trả về danh sách đánh số nhiều câu -> chuyển sang câu dự phòng an toàn
            if q_policy.casefold() == q_main.casefold():
                q_policy = tao_q_policy_an_toan(q_main, max_policy_chars=max_policy_chars)
                policy_fallback_used = True
                error_msg = "LLM lặp lại nguyên văn q_main; đã dùng câu chính sách an toàn."
            elif _MULTI_NUMBERED_POLICY_RE.search(q_policy):
                q_policy = tao_q_policy_an_toan(q_main, max_policy_chars=max_policy_chars)
                policy_fallback_used = True
                error_msg = "LLM trả về nhiều câu đánh số thay vì đúng 1 câu q_policy; đã dùng câu chính sách an toàn."
            else:
                # Hậu kiểm bảo toàn số hiệu văn bản, Điều/Khoản/Điểm/Chương và con số kèm đơn vị
                missing_facts = kiem_tra_bao_toan_du_kien(q_main, q_policy)
                if missing_facts:
                    q_policy = tao_q_policy_an_toan(q_main, max_policy_chars=max_policy_chars)
                    policy_fallback_used = True
                    error_msg = f"LLM làm rơi dữ kiện ({', '.join(missing_facts)}); đã dùng câu chính sách giữ nguyên văn."
            break
        except Exception as err:
            # Bảo toàn telemetry lượt gọi gần nhất ngay cả khi cả primary và fallback đều lỗi
            provider = str(telemetry.get("provider") or provider)
            model_name = str(telemetry.get("model") or model_name)
            # Toán tử if/else giữ cờ fallback thực tế từ telemetry khi fallback đã được gọi
            used_fb = bool(telemetry["fallback"]) if "fallback" in telemetry else used_fb
            status = "error"
            q_policy = ""
            error_msg = str(err)
            break

    # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "task_id": task_id,
        "order": order,
        "q_main": q_main,
        "q_policy": q_policy,
        "origin": origin,
        "intent": INTENT_LAW,
        "route": "law_hybrid",
        "status": status,
        "meta": {
            "provider": provider,
            "model": model_name,
            "fallback": used_fb,
            "policy_fallback_used": policy_fallback_used,
            "missing_facts": missing_facts,
            "elapsed_ms": elapsed_ms,
            "error": error_msg,
        },
    }


def _tong_hop_meta_node2(
    task_packages: list[dict[str, Any]],
    stats: dict[str, int],
    limits: dict[str, Any],
    start: float,
    error_override: str = "",
    status_override: str = "",
) -> dict[str, Any]:
    """Tổng hợp số liệu thực thi toàn bộ Task List cho node2_meta (kèm đếm nhánh luật vs mẫu đơn)."""
    ok_count = 0
    failed_count = 0
    fallback_count = 0
    policy_fallback_count = 0
    form_task_count = 0
    law_task_count = 0

    for pkg in task_packages:
        pkg_meta = pkg.get("meta") or {}
        if pkg.get("status") == "ok":
            ok_count += 1
        else:
            failed_count += 1
        if pkg_meta.get("fallback"):
            fallback_count += 1
        if pkg_meta.get("policy_fallback_used"):
            policy_fallback_count += 1
        if pkg.get("intent") == INTENT_FORM_TEMPLATE:
            form_task_count += 1
        else:
            law_task_count += 1

    if status_override:
        status = status_override
    elif len(task_packages) == 0:
        status = "empty_input"
    elif ok_count == len(task_packages):
        status = "ok"
    elif ok_count > 0:
        status = "partial_ok"
    else:
        status = "all_failed"

    # Cú pháp :.1f làm tròn tổng thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "status": status,
        "input_count": stats.get("input_count", 0),
        "valid_count": len(task_packages),
        "ok_count": ok_count,
        "failed_count": failed_count,
        "law_task_count": law_task_count,
        "form_task_count": form_task_count,
        "deduped_count": stats.get("deduped_count", 0),
        "truncated_count": stats.get("truncated_count", 0),
        "dropped_empty_count": stats.get("dropped_empty_count", 0),
        "dropped_too_long_count": stats.get("dropped_too_long_count", 0),
        "fallback_count": fallback_count,
        "policy_fallback_count": policy_fallback_count,
        "max_tasks": int(limits.get("max_tasks", 5)),
        "num_rewrites": int(limits.get("num_rewrites", 1)),
        "elapsed_ms": elapsed_ms,
        "error": error_override,
    }


def run_node(state: dict[str, Any], llm_runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph cho Node 2 — chỉ trả về partial dict update."""
    start = time.perf_counter()
    cfg = load_config()
    limits = cfg.get("limits") or {}
    max_tasks = int(limits.get("max_tasks", 5))
    max_query_chars = int(limits.get("max_query_chars", 500))
    max_workers = max(1, int(limits.get("max_workers", max_tasks)))

    # Bước 1: Kiểm tra nếu người dùng đã bấm Hủy ở UI1 (kể cả khoảng trắng hoặc trong review_result) thì dừng sạch
    if _lay_review_action(state) == "cancel":
        empty_stats = {"input_count": 0, "dropped_empty_count": 0, "deduped_count": 0, "dropped_too_long_count": 0, "truncated_count": 0}
        return {
            "validated_tasks": [],
            "task_packages": [],
            "node2_meta": _tong_hop_meta_node2([], empty_stats, limits, start, error_override="Người dùng đã hủy truy vấn.", status_override="cancelled"),
        }

    # Bước 2: Kiểm tra, lọc rỗng, khử trùng và cấp task_id cố định (t1..tN)
    validated_tasks, stats = chuan_hoa_task_list(state, max_tasks=max_tasks, max_query_chars=max_query_chars)
    if not validated_tasks:
        return {
            "validated_tasks": [],
            "task_packages": [],
            "node2_meta": _tong_hop_meta_node2([], stats, limits, start, error_override="Không có câu hỏi hợp lệ trong Task List.", status_override="empty_input"),
        }

    # Bước 3: Chạy viết lại q_policy song song & cô lập lỗi cho từng Qi
    system_prompt = load_system_prompt()
    task_packages: list[dict[str, Any]] = []
    if len(validated_tasks) == 1:
        task_packages.append(
            xu_ly_mot_task_policy(validated_tasks[0], cfg=cfg, system_prompt=system_prompt, llm_runner=llm_runner)
        )
    else:
        so_luong = min(max_workers, len(validated_tasks))
        with ThreadPoolExecutor(max_workers=so_luong) as pool:
            # List comprehension nộp đồng thời mỗi Qi thành 1 tác vụ độc lập trong pool
            futures = [
                pool.submit(xu_ly_mot_task_policy, item, cfg, system_prompt, llm_runner)
                for item in validated_tasks
            ]
            for fut in futures:
                task_packages.append(fut.result())

    # Sắp xếp lại đúng thứ tự t1..tN (lambda lấy khóa "order" tăng dần)
    task_packages.sort(key=lambda pkg: int(pkg.get("order", 0)))

    return {
        "validated_tasks": validated_tasks,
        "task_packages": task_packages,
        "node2_meta": _tong_hop_meta_node2(task_packages, stats, limits, start),
    }


def build_node2_graph(checkpointer: Any = None, llm_runner: Callable[..., Any] | None = None):
    """Dựng StateGraph Node 2 dùng Send() fan-out song song chuẩn LangGraph (sẵn sàng nối sang Node 3)."""
    from langgraph.graph import StateGraph, START, END
    from langgraph.types import Send

    def _validate_node(state: Node2State) -> dict[str, Any]:
        """Bước 2a: Kiểm tra Task List và chuẩn bị danh sách nhiệm vụ cần fan-out."""
        started_at = time.perf_counter()
        cfg = load_config()
        # Toán tử 'or {}' phòng trường hợp YAML thiếu mục limits
        limits = cfg.get("limits") or {}
        # Kiểm tra hủy trên cả review_action cấp ngoài (có strip) lẫn review_result lồng nhau
        if _lay_review_action(dict(state)) == "cancel":
            return {
                "validated_tasks": [],
                "raw_task_packages": None,  # Reset kết quả cũ nếu cùng thread_id trên checkpointer
                "node2_meta": {
                    "status": "cancelled",
                    "started_at": started_at,
                    "input_count": 0,
                    "dropped_empty_count": 0,
                    "deduped_count": 0,
                    "dropped_too_long_count": 0,
                    "truncated_count": 0,
                    "error": "Người dùng đã hủy truy vấn.",
                },
            }

        validated, stats = chuan_hoa_task_list(
            dict(state),
            max_tasks=int(limits.get("max_tasks", 5)),
            max_query_chars=int(limits.get("max_query_chars", 500)),
        )
        if not validated:
            # Gộp dict stats vào node2_meta bằng unpacking tường minh để giữ số đếm lọc đầu vào
            meta_rong = {
                **stats,
                "status": "empty_input",
                "started_at": started_at,
                "error": "Không có câu hỏi hợp lệ trong Task List.",
            }
            return {"validated_tasks": [], "raw_task_packages": None, "node2_meta": meta_rong}

        return {
            "validated_tasks": validated,
            "raw_task_packages": None,  # Reset kết quả lượt trước trước khi fan-out nhánh Send() mới
            # Unpacking **stats để giữ số liệu thống kê đầu vào sang bước finalize
            "node2_meta": {**stats, "status": "running", "started_at": started_at},
        }

    def _fan_out_tasks(state: Node2State):
        """Rẽ nhánh Send(): mỗi câu Qi chạy thành 1 nhánh 2b_rewriteSinglePolicy độc lập."""
        tasks = state.get("validated_tasks") or []
        if not tasks:
            return "2c_finalizeTaskPackages"
        # List comprehension tạo đúng 1 Send() cho từng task độc lập
        return [Send("2b_rewriteSinglePolicy", {"task_item": item}) for item in tasks]

    def _rewrite_single_node(payload: dict[str, Any]) -> dict[str, Any]:
        """Bước 2b: Xử lý độc lập 1 Qi và trả list 1 phần tử cho reducer add tự gộp."""
        pkg = xu_ly_mot_task_policy(payload["task_item"], llm_runner=llm_runner)
        return {"raw_task_packages": [pkg]}

    def _finalize_node(state: Node2State) -> dict[str, Any]:
        """Bước 2c: Sắp xếp lại t1..tN và tổng hợp node2_meta sau khi toàn bộ nhánh Send() xong."""
        cfg = load_config()
        limits = cfg.get("limits") or {}
        prev_meta = dict(state.get("node2_meta") or {})
        sorted_packages = list(state.get("raw_task_packages") or [])
        # lambda sắp xếp danh sách theo thứ tự order gốc (t1..tN)
        sorted_packages.sort(key=lambda pkg: int(pkg.get("order", 0)))

        status_override = ""
        err_override = str(prev_meta.get("error") or "")
        if prev_meta.get("status") in ("cancelled", "empty_input"):
            status_override = str(prev_meta["status"])

        started_at = float(prev_meta.get("started_at") or time.perf_counter())
        meta_cuoi = _tong_hop_meta_node2(
            sorted_packages,
            prev_meta,
            limits,
            start=started_at,
            error_override=err_override,
            status_override=status_override,
        )
        # Ghi danh sách đã sắp xếp vào task_packages và reset các trường input tạm tránh rò state lượt cũ trên MemorySaver
        return {
            "task_packages": sorted_packages,
            "node2_meta": meta_cuoi,
            "review_action": "",
            "review_result": {},
            "query_items": [],
            "sub_queries": [],
        }

    workflow = StateGraph(Node2State)
    workflow.add_node("2a_validateTasks", _validate_node)
    workflow.add_node("2b_rewriteSinglePolicy", _rewrite_single_node)
    workflow.add_node("2c_finalizeTaskPackages", _finalize_node)

    workflow.add_edge(START, "2a_validateTasks")
    workflow.add_conditional_edges(
        "2a_validateTasks",
        _fan_out_tasks,
        ["2b_rewriteSinglePolicy", "2c_finalizeTaskPackages"],
    )
    workflow.add_edge("2b_rewriteSinglePolicy", "2c_finalizeTaskPackages")
    workflow.add_edge("2c_finalizeTaskPackages", END)

    # Toán tử if/else rút gọn: gắn checkpointer nếu caller truyền vào
    return workflow.compile(checkpointer=checkpointer) if checkpointer is not None else workflow.compile()
