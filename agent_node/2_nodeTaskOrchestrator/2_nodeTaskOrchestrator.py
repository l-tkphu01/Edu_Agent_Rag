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
import json
import os
import queue
import re
import threading
import time
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo thư mục: "2_nodeTaskOrchestrator"

# Biểu thức chính quy trích số hiệu văn bản (VD: 43/2019/QH14, 238/2025/NĐ-CP, 29/2024/TT-BGDĐT)
_MA_VAN_BAN_RE = re.compile(r"\b\d+/\d{4}/[A-Za-zÀ-ỹĐđ\-]+\b")
# Biểu thức chính quy trích tham chiếu Điều/Khoản/Điểm/Mục/Chương (VD: Điều 85, Khoản 4, Điều 4a)
_DIEU_KHOAN_RE = re.compile(
    r"\b(?:điều|khoản|điểm|mục|chương|phụ\s+lục)\s+\d+[a-zA-Z]?\b",
    flags=re.IGNORECASE,
)
# Biểu thức chính quy trích con số kèm đơn vị pháp lý/thời gian/tiền tệ (VD: 02 năm, 12 tháng, 150%, 3,63 triệu)
# Không đặt \b sau dấu '%' vì '%' không phải ký tự từ (\w) nên '150% không' sẽ không khớp \b
_SO_VA_DON_VI_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?(?:\s*%|\s*(?:năm|tháng|ngày|giờ|tuần|tiết|đồng|triệu|tỷ|tỉ)\b)",
    flags=re.IGNORECASE,
)
# Biểu thức chính quy trích năm cụ thể (VD: 2024, 2025, 2026) để tránh LLM làm rơi mốc năm
_NAM_RE = re.compile(r"\b(?:19|20)\d{2}\b")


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


def _chuan_hoa_khoang_trang(van_ban: str) -> str:
    """Gộp nhiều khoảng trắng/xuống dòng thừa thành 1 dấu cách và xóa trắng 2 đầu."""
    return re.sub(r"\s+", " ", str(van_ban or "")).strip()


def _goi_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy hàm gọi LLM với giới hạn thời gian cứng bằng daemon thread."""
    hop_ket_qua: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _chay() -> None:
        try:
            hop_ket_qua.put((True, fn()))
        except BaseException as err:
            hop_ket_qua.put((False, err))

    threading.Thread(target=_chay, daemon=True).start()
    try:
        thanh_cong, du_lieu = hop_ket_qua.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"Model quá thời gian phản hồi ({timeout_sec}s).")

    # Nếu luồng con trả về thành công thì lấy dữ liệu, ngược lại ném lại đúng lỗi gốc
    if thanh_cong:
        return du_lieu
    raise du_lieu


def _la_loi_timeout(err: BaseException) -> bool:
    """Kiểm tra lỗi có phải timeout không (chỉ fallback sang DeepSeek khi True)."""
    if isinstance(err, TimeoutError):
        return True
    ten_va_msg = f"{type(err).__name__} {err}".lower()
    return "timeout" in ten_va_msg or "timed out" in ten_va_msg


def _tao_client(cfg: dict[str, Any], max_tokens: int):
    """Khởi tạo client LangChain theo provider YAML (OpenRouter nhận ms, DeepSeek nhận s)."""
    # Toán tử 'or ""' chuyển None thành chuỗi rỗng trước khi strip()
    api_key = (os.getenv(cfg.get("api_key_env") or "") or "").strip()
    if not api_key:
        raise RuntimeError(f"Thiếu biến môi trường {cfg.get('api_key_env')}.")

    # Kiểm tra URL an toàn theo RULES.md (chỉ cho phép https://, http://localhost, http://127.0.0.1)
    api_address = str(cfg.get("api_address") or "").strip()
    if not api_address.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ValueError(f"api_address không an toàn: {api_address}")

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
        api_base=cfg["api_address"],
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
) -> tuple[Any, str, str, bool]:
    """Gọi OpenRouter; CHỈ fallback sang DeepSeek Platform khi quá timeout_sec."""

    def _chay_mot_model(role: str, cfg: dict[str, Any]):
        if llm_runner is not None:
            return llm_runner(role, cfg, messages, max_tokens)
        return _tao_client(cfg, max_tokens).invoke(messages)

    try:
        res = _goi_co_timeout(
            # lambda bọc lời gọi hàm không tham số để đưa vào daemon thread
            lambda: _chay_mot_model("primary", model_cfg),
            float(model_cfg.get("timeout_sec", 15)),
        )
        return (res, str(model_cfg.get("provider") or "openrouter"), str(model_cfg["model_name"]), False)
    except Exception as err:
        # Không fallback nếu đang tắt fallback hoặc lỗi không phải timeout (VD: 401, lỗi JSON, thiếu key)
        if not fallback_cfg.get("enabled") or not _la_loi_timeout(err):
            raise
        res = _goi_co_timeout(
            # lambda bọc lời gọi fallback cho daemon thread
            lambda: _chay_mot_model("fallback", fallback_cfg),
            float(fallback_cfg.get("timeout_sec", 30)),
        )
        return (res, "deepseek_fallback", str(fallback_cfg["model_name"]), True)


def _lay_text_va_reason(res: Any) -> tuple[str, str]:
    """Đọc nội dung text và finish_reason từ AIMessage hoặc dict mock."""
    if isinstance(res, dict):
        meta = res.get("response_metadata") or {}
        content = str(res.get("content") or "")
        reason = str(res.get("finish_reason") or meta.get("finish_reason") or "").lower()
        return (content, reason)
    meta = getattr(res, "response_metadata", None) or {}
    return (str(getattr(res, "content", "") or ""), str(meta.get("finish_reason") or "").lower())


def _vo_hieu_hoa_the_query(van_ban: str) -> str:
    """Chặn thoát thẻ <user_query_item> để phòng thủ Indirect Prompt Injection."""
    return re.sub(
        r"(?i)(</?user_query_item>)",
        # lambda đổi dấu < > sang thực thể HTML an toàn ngay tại đoạn khớp
        lambda m: m.group(1).replace("<", "&lt;").replace(">", "&gt;"),
        van_ban,
    )


def _boc_json_an_toan(raw_text: str) -> dict[str, Any]:
    """Giải mã JSON từ phản hồi LLM (hỗ trợ cả khi model lỡ bọc trong markdown ```json ... ```)."""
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


def trich_du_kien_quan_trong(van_ban: str) -> list[str]:
    """Trích xuất số hiệu văn bản, Điều/Khoản và con số kèm đơn vị để kiểm tra bảo toàn dữ kiện."""
    cac_mau: list[str] = []
    da_thay: set[str] = set()

    # Duyệt qua 4 nhóm mẫu pháp lý quan trọng theo thứ tự ưu tiên
    for bieu_thuc in (_MA_VAN_BAN_RE, _DIEU_KHOAN_RE, _SO_VA_DON_VI_RE, _NAM_RE):
        for ket_qua in bieu_thuc.findall(van_ban):
            mau_sach = _chuan_hoa_khoang_trang(ket_qua)
            khoa = mau_sach.lower()
            if khoa not in da_thay:
                da_thay.add(khoa)
                cac_mau.append(mau_sach)
    return cac_mau


def kiem_tra_bao_toan_du_kien(q_main: str, q_policy: str) -> list[str]:
    """Trả về danh sách số hiệu / điều khoản / con số có trong q_main nhưng bị rơi khỏi q_policy."""
    du_kien_goc = trich_du_kien_quan_trong(q_main)
    if not du_kien_goc:
        return []

    policy_chuan = _chuan_hoa_khoang_trang(q_policy).lower()
    bi_thieu: list[str] = []
    for mau in du_kien_goc:
        mau_chuan = mau.lower()
        # Chuẩn hóa thêm trường hợp bỏ/giữ số 0 đứng trước ở mốc đơn vị (VD: "02 năm" vs "2 năm")
        la_so_co_0 = re.sub(r"\b0+(\d)", r"\1", mau_chuan)
        policy_bo_0 = re.sub(r"\b0+(\d)", r"\1", policy_chuan)
        if mau_chuan not in policy_chuan and la_so_co_0 not in policy_bo_0:
            bi_thieu.append(mau)
    return bi_thieu


def chuan_hoa_task_list(
    state: dict[str, Any],
    max_tasks: int = 5,
    max_query_chars: int = 500,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Kiểm tra, lọc rỗng, khử trùng, cắt trần max_tasks và gán task_id cố định (t1..tN)."""
    # Ưu tiên query_items (giữ được origin: ai / user_edited / user_added); nếu không có thì đọc sub_queries
    raw_items = state.get("query_items")
    nguon_dau_vao: list[tuple[str, str]] = []

    if isinstance(raw_items, list) and len(raw_items) > 0:
        for entry in raw_items:
            if isinstance(entry, dict):
                text = str(entry.get("text") or "")
                origin = str(entry.get("origin") or "node1").strip()
            else:
                text = str(entry or "")
                origin = "node1"
            nguon_dau_vao.append((text, origin))
    else:
        raw_sub = state.get("sub_queries")
        if isinstance(raw_sub, list):
            for entry in raw_sub:
                nguon_dau_vao.append((str(entry or ""), "node1"))

    stats = {
        "input_count": len(nguon_dau_vao),
        "dropped_empty_count": 0,
        "deduped_count": 0,
        "dropped_too_long_count": 0,
        "truncated_count": 0,
    }
    da_gap: set[str] = set()
    validated: list[dict[str, Any]] = []

    for text_tho, origin in nguon_dau_vao:
        text_sach = _chuan_hoa_khoang_trang(text_tho)
        # Bỏ qua mọi dòng rỗng hoặc chỉ toàn khoảng trắng
        if not text_sach:
            stats["dropped_empty_count"] += 1
            continue

        # Chặn dòng quá dài bất thường (bảo vệ prompt & ngân sách token)
        if len(text_sach) > max_query_chars:
            stats["dropped_too_long_count"] += 1
            continue

        # Khử trùng không phân biệt chữ hoa/chữ thường sau khi đã gộp khoảng trắng
        khoa_trung = text_sach.lower()
        if khoa_trung in da_gap:
            stats["deduped_count"] += 1
            continue
        da_gap.add(khoa_trung)

        # Cắt đúng tối đa max_tasks câu hợp lệ đầu tiên
        if len(validated) >= max_tasks:
            stats["truncated_count"] += 1
            continue

        thu_tu = len(validated) + 1
        validated.append(
            {
                "task_id": f"t{thu_tu}",
                "order": thu_tu,
                "q_main": text_sach,
                # Nếu origin rỗng thì mặc định "node1"
                "origin": origin or "node1",
            }
        )

    return (validated, stats)


def tao_q_policy_an_toan(q_main: str) -> str:
    """Tạo câu q_policy dự phòng bảo toàn nguyên văn q_main khi LLM rơi dữ kiện hoặc trả lỗi."""
    noi_dung = _chuan_hoa_khoang_trang(q_main).rstrip("?.!;:")
    return f"Tất cả chính sách pháp luật quy định về: {noi_dung}."


def xu_ly_mot_task_policy(
    task_item: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    system_prompt: str | None = None,
    llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Viết lại đúng 1 câu q_policy cho 1 Qi — cô lập hoàn toàn lỗi để không ảnh hưởng task khác."""
    start = time.perf_counter()
    if cfg is None:
        cfg = load_config()
    if system_prompt is None:
        system_prompt = load_system_prompt()

    model_cfg = cfg["model"]
    fallback_cfg = cfg.get("fallback_model") or {}
    limits = cfg.get("limits") or {}

    task_id = str(task_item["task_id"])
    order = int(task_item["order"])
    q_main = _chuan_hoa_khoang_trang(str(task_item["q_main"]))
    origin = str(task_item.get("origin") or "node1")
    max_policy_chars = int(limits.get("max_policy_chars", 600))
    max_tokens = int(model_cfg.get("max_tokens", 512))
    retry_cap = int(model_cfg.get("max_tokens_retry_cap", 1024))

    safe_item = _vo_hieu_hoa_the_query(q_main)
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
        try:
            res, provider, model_name, fb_flag = _goi_llm(
                messages, model_cfg, fallback_cfg, max_tokens, llm_runner=llm_runner
            )
            used_fb = used_fb or fb_flag
            content, finish_reason = _lay_text_va_reason(res)

            if finish_reason == "length":
                if attempt == 0 and max_tokens < retry_cap:
                    max_tokens = min(max_tokens * 2, retry_cap)
                    continue
                raise ValueError("Phản hồi q_policy bị cắt do thiếu max_tokens.")

            parsed = _boc_json_an_toan(content)
            if "q_policy" not in parsed:
                raise ValueError("JSON thiếu khóa 'q_policy'.")

            raw_policy = _chuan_hoa_khoang_trang(str(parsed.get("q_policy") or ""))
            # Nếu LLM xác định đầu vào không phải câu tra cứu pháp luật (VD: prompt injection thuần)
            if not raw_policy:
                status = "invalid_query"
                q_policy = ""
                error_msg = "Không tạo được câu truy vấn chính sách hợp lệ từ yêu cầu này."
                break

            # Cắt an toàn theo giới hạn độ dài q_policy
            # Cú pháp [:max_policy_chars] lấy từ ký tự đầu (0) đến trước vị trí max_policy_chars
            q_policy = raw_policy[:max_policy_chars].strip()

            # Hậu kiểm bảo toàn số hiệu văn bản, Điều/Khoản và con số kèm đơn vị
            missing_facts = kiem_tra_bao_toan_du_kien(q_main, q_policy)
            if missing_facts:
                q_policy = tao_q_policy_an_toan(q_main)
                policy_fallback_used = True
                error_msg = f"LLM làm rơi dữ kiện ({', '.join(missing_facts)}); đã dùng câu chính sách giữ nguyên văn."
            break
        except Exception as err:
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
    """Tổng hợp số liệu thực thi toàn bộ Task List cho node2_meta."""
    ok_count = 0
    failed_count = 0
    fallback_count = 0
    policy_fallback_count = 0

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

    # Bước 1: Kiểm tra nếu người dùng đã bấm Hủy ở UI1 thì dừng sạch, không gọi LLM
    if str(state.get("review_action") or "").lower() == "cancel":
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
        limits = cfg.get("limits") or {}
        if str(state.get("review_action") or "").lower() == "cancel":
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
        # Ghi danh sách đã sắp xếp vào task_packages (trường thường, không dùng reducer add)
        return {"task_packages": sorted_packages, "node2_meta": meta_cuoi}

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
