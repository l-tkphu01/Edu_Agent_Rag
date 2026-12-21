"""Pipeline LangGraph thống nhất nối toàn luồng Edu_Agent_Rag:

START
  -> 1_nodeQueryRewrite (đọc conversation_summary từ State để nối ngữ cảnh lượt trước)
  -> [nếu cancel hoặc lỗi/rỗng] -> END (giữ nguyên conversation_summary cũ)
  -> 2_nodeTaskOrchestrator (chuẩn hóa + viết lại q_policy cho từng Qi)
  -> 3_nodeHybridRetrieve (RRF 5 Parent + Cosine BGE-M3 +2 Parent = 7 Parent / Qi)
  -> 6_nodeMainAnswer (Main LLM + Verifier 6b2 + Summarize tóm tắt lượt hiện tại)
  -> 10c_nodeDoneTaskList (Agent Checklist tất định xác nhận all_list_done cho t1..tN)
  -> [chỉ khi all_list_done == True] -> 10a_nodeChatHistory (lưu conversation_summary vào State)
  -> END

Checkpointer mặc định là MemorySaver: khi gọi lượt hỏi tiếp theo trên cùng thread_id,
conversation_summary từ lượt trước được truyền thẳng lên 1_nodeQueryRewrite.
"""

from pathlib import Path
from typing import Any, Callable, TypedDict
import importlib.util
import sys
import threading

AGENT_NODE_DIR = Path(__file__).resolve().parent
# Đưa thư mục agent_node vào sys.path để import backend_utils khi file được nạp qua importlib
if str(AGENT_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_NODE_DIR))

from backend_utils import INTENT_FORM_TEMPLATE, normalize_vn_text, trim_at_word_boundary

# Bộ nhớ đệm singleton cho các module node (giúp dùng chung _EMBEDDING_BUFFER và tránh nạp lại mỗi request)
_MODULE_CACHE: dict[str, Any] = {}
# Khóa luồng bảo đảm nạp module thread-safe khi nhiều request đồng thời gọi lần đầu
_MODULE_CACHE_LOCK = threading.Lock()


class EduRagState(TypedDict, total=False):
    """State chung chuẩn LangGraph xuyên suốt các node 1 -> 2 -> 3 -> 6 -> 10c -> 10a."""

    # Định danh phiên và lượt hỏi
    session_id: str
    turn_id: str

    # Dữ liệu đầu vào & đầu ra Node 1
    user_query: str
    review_action: str
    context_anchor: str
    query_items: list[dict[str, str]]
    sub_queries: list[str]
    user_note: str
    node1_meta: dict[str, Any]

    # Dữ liệu Node 2
    validated_tasks: list[dict[str, Any]]
    task_packages: list[dict[str, Any]]
    node2_meta: dict[str, Any]

    # Dữ liệu Node 3 (truy xuất luật) & Node 3f (truy xuất mẫu đơn riêng)
    task_retrieval_results: list[dict[str, Any]]
    node3_meta: dict[str, Any]
    node3f_meta: dict[str, Any]

    # Dữ liệu Node 6
    answer_items: list[dict[str, Any]]
    summary: dict[str, Any] | None
    node6_meta: dict[str, Any]

    # Dữ liệu Agent Checklist (10c_nodeDoneTaskList)
    checklist_items: list[dict[str, Any]]
    completed_tasks: list[str]
    all_list_done: bool
    checklist_meta: dict[str, Any]

    # Trí nhớ tóm tắt toàn bộ hội thoại (10a_nodeChatHistory -> truyền lại lên Node 1 ở lượt sau)
    conversation_summary: str
    conversation_history: list[dict[str, Any]]
    history_saved: bool
    conversation_summary_meta: dict[str, Any]


def _nap_module_node(node_folder: str):
    """Nạp và cache module Python thật của 1 node bằng importlib (thread-safe, đăng ký sys.modules)."""
    # Kiểm tra nhanh ngoài khóa nếu module đã nạp trước đó (double-checked locking)
    cached = _MODULE_CACHE.get(node_folder)
    if cached is not None:
        return cached

    # Dùng khóa luồng bảo đảm nhiều request đồng thời chỉ nạp đúng 1 bản thể duy nhất của node
    with _MODULE_CACHE_LOCK:
        # Kiểm tra lại bên trong khóa phòng trường hợp luồng khác vừa nạp xong
        cached = _MODULE_CACHE.get(node_folder)
        if cached is not None:
            return cached

        duong_dan = AGENT_NODE_DIR / node_folder / f"{node_folder}.py"
        # Báo lỗi rõ ràng nếu thiếu file code node thay vì lỗi khó hiểu ở runtime
        if not duong_dan.exists():
            raise FileNotFoundError(f"Không tìm thấy node: {duong_dan}")

        ten_module = f"edu_rag_{node_folder}"
        spec = importlib.util.spec_from_file_location(ten_module, duong_dan)
        if spec is None or spec.loader is None:
            raise ImportError(f"Không thể tạo spec nạp module cho node: {node_folder}")

        module = importlib.util.module_from_spec(spec)
        # Đăng ký vào sys.modules trước khi chạy exec_module để tương thích typing/dataclass
        sys.modules[ten_module] = module
        # Nếu quá trình khởi tạo module gặp lỗi thì gỡ khỏi sys.modules tránh trạng thái hỏng
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(ten_module, None)
            raise

        _MODULE_CACHE[node_folder] = module
        return module


def load_node_module(node_folder: str):
    """Hàm công khai nạp 1 module node theo tên thư mục (tái dùng cache singleton của pipeline)."""
    return _nap_module_node(node_folder)


def load_pipeline_modules() -> dict[str, Any]:
    """Nạp đồng bộ toàn bộ 7 module node thật của pipeline (dùng chung cache & _EMBEDDING_BUFFER)."""
    return {
        "node1": _nap_module_node("1_nodeQueryRewrite"),
        "node2": _nap_module_node("2_nodeTaskOrchestrator"),
        "node3": _nap_module_node("3_nodeHybridRetrieve"),
        "node3f": _nap_module_node("3f_nodeFormRetrieve"),
        "node6": _nap_module_node("6_nodeMainAnswer"),
        "node10c": _nap_module_node("10c_nodeDoneTaskList"),
        "node10a": _nap_module_node("10a_nodeChatHistory"),
    }


def _dinh_tuyen_sau_node1(state: EduRagState) -> str:
    """Rẽ nhánh sau Node 1: dừng ngay khi hủy, lỗi hoặc không tách được câu hỏi hợp lệ."""
    # Toán tử 'or ""' tránh lỗi khi review_action chưa được set (None)
    if str(state.get("review_action") or "").strip().lower() == "cancel":
        return "dung_luong"
    # Toán tử 'or {}' tránh lỗi khi node1_meta chưa có trong state
    meta1 = state.get("node1_meta") or {}
    if meta1.get("status") != "ok":
        return "dung_luong"
    # Nếu không có câu hỏi con hợp lệ thì không gọi các node phía sau để tránh lãng phí token
    if not (state.get("sub_queries") or []):
        return "dung_luong"
    return "tiep_tuc_node2"


def _dinh_tuyen_sau_node2(state: EduRagState) -> str:
    """Router sau Node 2: dừng khi hủy/rỗng; rẽ thẳng nhánh mẫu đơn nếu 100% form_template; ngược lại qua Node 3."""
    # Toán tử 'or ""' tránh lỗi khi review_action chưa được set (None)
    if str(state.get("review_action") or "").strip().lower() == "cancel":
        return "dung_luong"
    # Toán tử 'or {}' tránh lỗi khi node2_meta chưa có trong state
    meta2 = state.get("node2_meta") or {}
    # Dừng sớm nếu Node 2 đã hủy hoặc báo không có câu hỏi hợp lệ để không chạy thừa Node 3/3f/6/10c
    if str(meta2.get("status") or "").strip().lower() in ("cancelled", "empty_input"):
        return "dung_luong"
    packages = state.get("task_packages") or []
    # Nếu không tạo được task_packages hợp lệ thì kết thúc sớm
    if not packages:
        return "dung_luong"
    # Kiểm tra xem có bất kỳ câu hỏi tra cứu luật nào không; nếu 100% là mẫu đơn -> đi thẳng 3f_nodeFormRetrieve
    co_task_luat = any(
        isinstance(pkg, dict) and pkg.get("intent") != INTENT_FORM_TEMPLATE
        for pkg in packages
    )
    if not co_task_luat:
        return "nhanh_mau_don"
    return "tiep_tuc_node3"


def _dinh_tuyen_sau_node3(state: EduRagState) -> str:
    """Router sau Node 3: nếu danh sách hỗn hợp còn task mẫu đơn -> sang 3f_nodeFormRetrieve; ngược lại sang Node 6."""
    packages = state.get("task_packages") or []
    co_task_mau_don = any(
        isinstance(pkg, dict) and pkg.get("intent") == INTENT_FORM_TEMPLATE
        for pkg in packages
    )
    if co_task_mau_don:
        return "nhanh_mau_don"
    return "tiep_tuc_node6"


def _dinh_tuyen_sau_checklist(state: EduRagState) -> str:
    """Cổng sau 10c_nodeDoneTaskList: chỉ chạy 10a_nodeChatHistory khi toàn bộ List đã hoàn tất."""
    if bool(state.get("all_list_done", False)):
        return "tom_tat_hoi_thoai"
    return "ket_thuc"


def _gan_ghi_chu_vao_cau_hoi(cau_goc: str, ghi_chu: str, tran_ky_tu: int = 480) -> str:
    """Gắn gọn ghi chú UI1 vào cuối 1 câu hỏi trong ngưỡng độ dài cho phép của Node 2."""
    cau_sach = normalize_vn_text(cau_goc, collapse_ws=True)
    # Nếu câu gốc đã rỗng hoặc đã chứa sẵn nội dung ghi chú thì giữ nguyên không nhân đôi
    if not cau_sach or ghi_chu.lower() in cau_sach.lower():
        return cau_sach
    hau_to_khung = " (Lưu ý: )"
    ngan_sach_ghi_chu = tran_ky_tu - len(cau_sach) - len(hau_to_khung)
    # Chỉ gắn ghi chú nếu còn đủ chỗ tối thiểu 12 ký tự để tránh vượt trần max_query_chars=500 của Node 2
    if ngan_sach_ghi_chu < 12:
        return cau_sach
    ghi_chu_gon = trim_at_word_boundary(ghi_chu, min(150, ngan_sach_ghi_chu))
    return f"{cau_sach} (Lưu ý: {ghi_chu_gon})"


def _ap_dung_user_note(
    user_query: str,
    raw_query_items: list[Any],
    raw_sub_queries: list[Any],
    user_note: str,
    review_action: str,
) -> tuple[list[dict[str, str]], list[str]]:
    """Tích hợp user_note từ UI1 vào query_items/sub_queries để không bị bỏ rơi im lặng ở downstream."""
    # Sao chép nông từng phần tử để tuyệt đối không sửa trực tiếp dữ liệu đầu vào của caller
    query_items: list[dict[str, str]] = []
    # Duyệt danh sách query_items đầu vào để chuẩn hóa sang cấu trúc dict an toàn
    for item in raw_query_items:
        if isinstance(item, dict):
            # Unpacking **item tạo bản sao dict mới tránh mutate object gốc
            query_items.append({**item})
        elif isinstance(item, str) and item.strip():
            query_items.append({"id": "", "text": item.strip(), "origin": "node1"})

    # List comprehension chuẩn hóa danh sách sub_queries thành list chuỗi sạch
    sub_queries: list[str] = [str(q or "").strip() for q in raw_sub_queries if str(q or "").strip()]
    note_clean = normalize_vn_text(user_note, collapse_ws=True)

    # Nếu không có ghi chú hoặc người dùng đã hủy thì giữ nguyên danh sách câu hỏi
    if not note_clean or review_action != "confirm":
        return (query_items, sub_queries)

    # Kiểm tra xem có ít nhất 1 câu hỏi hợp lệ trong query_items hoặc sub_queries hay không
    co_query_item = any(str(it.get("text") or "").strip() for it in query_items)
    co_cau_hoi = co_query_item or bool(sub_queries)

    # Trường hợp 1: người dùng chỉ gửi user_note (đã xóa hết danh sách gợi ý) -> biến thành 1 câu hỏi hoàn chỉnh
    if not co_cau_hoi:
        goc_clean = normalize_vn_text(user_query, collapse_ws=True)
        # Nếu có câu hỏi gốc và khác nội dung ghi chú thì ghép gọn để giữ trọn chủ thể câu hỏi
        if goc_clean and note_clean.lower() not in goc_clean.lower():
            cau_tu_note = trim_at_word_boundary(f"{goc_clean} (Lưu ý: {note_clean})", 450)
        else:
            cau_tu_note = trim_at_word_boundary(note_clean, 450)
        return (
            [{"id": "note_1", "text": cau_tu_note, "origin": "user_note"}],
            [cau_tu_note],
        )

    # Trường hợp 2: có cả câu hỏi lẫn user_note -> gắn gọn ghi chú vào cuối câu hỏi để Node 2/3/6 đều thấy
    updated_items: list[dict[str, str]] = []
    # Duyệt từng query_item để gắn gọn user_note mà không vượt trần ký tự Node 2
    for it in query_items:
        text_goc = str(it.get("text") or "").strip()
        if text_goc:
            # Unpacking **it giữ nguyên id/origin và cập nhật text đã gắn ghi chú
            updated_items.append({**it, "text": _gan_ghi_chu_vao_cau_hoi(text_goc, note_clean)})
        else:
            updated_items.append(it)

    # List comprehension gắn gọn user_note cho từng câu trong sub_queries
    updated_subs = [_gan_ghi_chu_vao_cau_hoi(q, note_clean) for q in sub_queries]
    return (updated_items, updated_subs)


def build_edu_rag_graph(
    checkpointer: Any = None,
    use_default_memory: bool = True,
    node1_llm_runner: Callable[..., Any] | None = None,
    node2_llm_runner: Callable[..., Any] | None = None,
    node3_qdrant_client: Any = None,
    node3_embed_fn: Callable[..., Any] | None = None,
    node3f_qdrant_client: Any = None,
    node3f_embed_fn: Callable[..., Any] | None = None,
    node6_llm_runner: Callable[..., Any] | None = None,
    node10a_llm_runner: Callable[..., Any] | None = None,
):
    """Dựng và compile StateGraph toàn luồng 1 -> 2 -> Router(3 luật / 3f mẫu đơn) -> 6 -> 10c -> 10a kèm MemorySaver."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    mods = load_pipeline_modules()

    def _node1_step(state: EduRagState) -> dict[str, Any]:
        """Bước 1: Chặn sớm nếu cancel; ngược lại gọi Node 1 kèm conversation_summary hiện có trong State."""
        if str(state.get("review_action") or "").strip().lower() == "cancel":
            # Partial dict update: chỉ cập nhật kết quả lượt hiện tại, giữ nguyên conversation_summary cũ
            return {
                "context_anchor": "",
                "query_items": [],
                "sub_queries": [],
                "node1_meta": {
                    "status": "cancelled",
                    "provider": "none",
                    "model": "",
                    "fallback": False,
                    "elapsed_ms": 0.0,
                    "error": "Người dùng đã hủy truy vấn.",
                    "conversation_summary_used": False,
                },
            }
        return mods["node1"].run_node(dict(state), llm_runner=node1_llm_runner)

    def _node2_step(state: EduRagState) -> dict[str, Any]:
        """Bước 2: Chuẩn hóa Task List, phân loại intent (law / form_template) và viết lại q_policy cho task luật."""
        kq2 = mods["node2"].run_node(dict(state), llm_runner=node2_llm_runner)
        # Reset kết quả truy xuất lượt trước ngay tại Node 2 chống rò rỉ dữ liệu cũ khi chạy nhánh thuần mẫu đơn
        return {**kq2, "task_retrieval_results": [], "node3_meta": {}, "node3f_meta": {}}

    def _node3_step(state: EduRagState) -> dict[str, Any]:
        """Bước 3 (Nhánh Luật): Chỉ truy xuất kho luật `edu_law_bge_m3` cho các task có intent != 'form_template'."""
        # List comprehension lọc đúng các câu hỏi quy phạm pháp luật
        law_tasks = [
            pkg
            for pkg in (state.get("task_packages") or [])
            if isinstance(pkg, dict) and pkg.get("intent") != INTENT_FORM_TEMPLATE
        ]
        return mods["node3"].run_node(
            {"task_packages": law_tasks},
            qdrant_client=node3_qdrant_client,
            embed_fn=node3_embed_fn,
        )

    def _node3f_step(state: EduRagState) -> dict[str, Any]:
        """Bước 3f (Nhánh Biểu mẫu): Chỉ truy xuất kho mẫu đơn riêng `edu_form_templates_bge_m3` cho task mẫu đơn."""
        form_client = node3f_qdrant_client if node3f_qdrant_client is not None else node3_qdrant_client
        form_embed = node3f_embed_fn if node3f_embed_fn is not None else node3_embed_fn
        return mods["node3f"].run_node(
            dict(state),
            qdrant_client=form_client,
            embed_fn=form_embed,
        )

    def _node6_step(state: EduRagState) -> dict[str, Any]:
        """Bước 6: Main LLM + Kiểm duyệt 6b2 cho luật và Trích xuất nguyên mẫu đơn cho form_template."""
        return mods["node6"].run_node(dict(state), llm_runner=node6_llm_runner)

    def _node10c_step(state: EduRagState) -> dict[str, Any]:
        """Bước 10c: Agent Checklist xác nhận 100% câu trong List đã hoàn tất."""
        return mods["node10c"].run_node(dict(state))

    def _node10a_step(state: EduRagState) -> dict[str, Any]:
        """Bước 10a: Tóm tắt toàn bộ hội thoại và lưu conversation_summary vào State."""
        return mods["node10a"].run_node(dict(state), llm_runner=node10a_llm_runner)

    workflow = StateGraph(EduRagState)
    workflow.add_node("1_nodeQueryRewrite", _node1_step)
    workflow.add_node("2_nodeTaskOrchestrator", _node2_step)
    workflow.add_node("3_nodeHybridRetrieve", _node3_step)
    workflow.add_node("3f_nodeFormRetrieve", _node3f_step)
    workflow.add_node("6_nodeMainAnswer", _node6_step)
    workflow.add_node("10c_nodeDoneTaskList", _node10c_step)
    workflow.add_node("10a_nodeChatHistory", _node10a_step)

    workflow.add_edge(START, "1_nodeQueryRewrite")
    workflow.add_conditional_edges(
        "1_nodeQueryRewrite",
        _dinh_tuyen_sau_node1,
        {
            "dung_luong": END,
            "tiep_tuc_node2": "2_nodeTaskOrchestrator",
        },
    )
    workflow.add_conditional_edges(
        "2_nodeTaskOrchestrator",
        _dinh_tuyen_sau_node2,
        {
            "dung_luong": END,
            "nhanh_mau_don": "3f_nodeFormRetrieve",
            "tiep_tuc_node3": "3_nodeHybridRetrieve",
        },
    )
    workflow.add_conditional_edges(
        "3_nodeHybridRetrieve",
        _dinh_tuyen_sau_node3,
        {
            "nhanh_mau_don": "3f_nodeFormRetrieve",
            "tiep_tuc_node6": "6_nodeMainAnswer",
        },
    )
    workflow.add_edge("3f_nodeFormRetrieve", "6_nodeMainAnswer")
    workflow.add_edge("6_nodeMainAnswer", "10c_nodeDoneTaskList")
    workflow.add_conditional_edges(
        "10c_nodeDoneTaskList",
        _dinh_tuyen_sau_checklist,
        {
            "tom_tat_hoi_thoai": "10a_nodeChatHistory",
            "ket_thuc": END,
        },
    )
    workflow.add_edge("10a_nodeChatHistory", END)

    # Dùng MemorySaver mặc định để tự lưu conversation_summary giữa các lượt trên cùng thread_id
    if checkpointer is not None:
        return workflow.compile(checkpointer=checkpointer)
    if use_default_memory:
        return workflow.compile(checkpointer=MemorySaver())
    return workflow.compile()


def build_downstream_graph(
    checkpointer: Any = None,
    node2_llm_runner: Callable[..., Any] | None = None,
    node3_qdrant_client: Any = None,
    node3_embed_fn: Callable[..., Any] | None = None,
    node3f_qdrant_client: Any = None,
    node3f_embed_fn: Callable[..., Any] | None = None,
    node6_llm_runner: Callable[..., Any] | None = None,
    node10a_llm_runner: Callable[..., Any] | None = None,
):
    """Dựng StateGraph phần sau cổng duyệt UI1: 2 -> Router(3 luật / 3f mẫu đơn) -> 6 -> 10c -> 10a.

    Khi truyền `checkpointer` (VD: PostgresSaver của Supabase), graph chỉ cần compile 1 lần
    và dùng chung cho mọi phiên; từng phiên chỉ khác nhau ở `config={"configurable": {"thread_id": ...}}`.
    """
    from langgraph.graph import END, START, StateGraph

    mods = load_pipeline_modules()

    def _node2_step(state: EduRagState) -> dict[str, Any]:
        """Bước 2: Chuẩn hóa Task List đã duyệt từ UI1, phân loại intent và viết lại q_policy cho task luật."""
        kq2 = mods["node2"].run_node(dict(state), llm_runner=node2_llm_runner)
        return {**kq2, "task_retrieval_results": [], "node3_meta": {}, "node3f_meta": {}}

    def _node3_step(state: EduRagState) -> dict[str, Any]:
        """Bước 3 (Nhánh Luật): Chỉ truy xuất kho luật `edu_law_bge_m3` cho các task quy phạm pháp luật."""
        law_tasks = [
            pkg
            for pkg in (state.get("task_packages") or [])
            if isinstance(pkg, dict) and pkg.get("intent") != INTENT_FORM_TEMPLATE
        ]
        return mods["node3"].run_node(
            {"task_packages": law_tasks},
            qdrant_client=node3_qdrant_client,
            embed_fn=node3_embed_fn,
        )

    def _node3f_step(state: EduRagState) -> dict[str, Any]:
        """Bước 3f (Nhánh Biểu mẫu): Chỉ truy xuất kho mẫu đơn riêng `edu_form_templates_bge_m3`."""
        form_client = node3f_qdrant_client if node3f_qdrant_client is not None else node3_qdrant_client
        form_embed = node3f_embed_fn if node3f_embed_fn is not None else node3_embed_fn
        return mods["node3f"].run_node(
            dict(state),
            qdrant_client=form_client,
            embed_fn=form_embed,
        )

    def _node6_step(state: EduRagState) -> dict[str, Any]:
        """Bước 6: Main LLM + Kiểm duyệt trích dẫn 6b2 (luật) và Trích xuất đúng mẫu đơn (form_template)."""
        return mods["node6"].run_node(dict(state), llm_runner=node6_llm_runner)

    def _node10c_step(state: EduRagState) -> dict[str, Any]:
        """Bước 10c: Agent Checklist xác nhận 100% câu trong List đã hoàn tất."""
        return mods["node10c"].run_node(dict(state))

    def _node10a_step(state: EduRagState) -> dict[str, Any]:
        """Bước 10a: Tóm tắt tích lũy toàn bộ hội thoại để lưu lại vào phiên."""
        return mods["node10a"].run_node(dict(state), llm_runner=node10a_llm_runner)

    workflow = StateGraph(EduRagState)
    workflow.add_node("2_nodeTaskOrchestrator", _node2_step)
    workflow.add_node("3_nodeHybridRetrieve", _node3_step)
    workflow.add_node("3f_nodeFormRetrieve", _node3f_step)
    workflow.add_node("6_nodeMainAnswer", _node6_step)
    workflow.add_node("10c_nodeDoneTaskList", _node10c_step)
    workflow.add_node("10a_nodeChatHistory", _node10a_step)

    workflow.add_edge(START, "2_nodeTaskOrchestrator")
    # Router sau Node 2: dừng sớm nếu hủy/rỗng, rẽ thẳng 3f nếu 100% mẫu đơn, ngược lại sang Node 3 luật
    workflow.add_conditional_edges(
        "2_nodeTaskOrchestrator",
        _dinh_tuyen_sau_node2,
        {
            "dung_luong": END,
            "nhanh_mau_don": "3f_nodeFormRetrieve",
            "tiep_tuc_node3": "3_nodeHybridRetrieve",
        },
    )
    workflow.add_conditional_edges(
        "3_nodeHybridRetrieve",
        _dinh_tuyen_sau_node3,
        {
            "nhanh_mau_don": "3f_nodeFormRetrieve",
            "tiep_tuc_node6": "6_nodeMainAnswer",
        },
    )
    workflow.add_edge("3f_nodeFormRetrieve", "6_nodeMainAnswer")
    workflow.add_edge("6_nodeMainAnswer", "10c_nodeDoneTaskList")
    workflow.add_conditional_edges(
        "10c_nodeDoneTaskList",
        _dinh_tuyen_sau_checklist,
        {
            "tom_tat_hoi_thoai": "10a_nodeChatHistory",
            "ket_thuc": END,
        },
    )
    workflow.add_edge("10a_nodeChatHistory", END)
    # Toán tử if/else rút gọn: gắn checkpointer nếu caller truyền vào (VD: PostgresSaver Supabase)
    return workflow.compile(checkpointer=checkpointer) if checkpointer is not None else workflow.compile()


def chay_sau_duyet_list(
    user_query: str,
    review_result: dict[str, Any],
    session_id: str = "",
    turn_id: str = "",
    conversation_summary: str | None = None,
    conversation_history: list[dict[str, Any]] | None = None,
    shared_graph: Any = None,
    thread_id: str = "",
    node2_llm_runner: Callable[..., Any] | None = None,
    node3_qdrant_client: Any = None,
    node3_embed_fn: Callable[..., Any] | None = None,
    node3f_qdrant_client: Any = None,
    node3f_embed_fn: Callable[..., Any] | None = None,
    node6_llm_runner: Callable[..., Any] | None = None,
    node10a_llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Chạy thật luồng 2 -> Router(3/3f) -> 6 -> 10c -> 10a (tái sử dụng shared_graph theo thread_id)."""
    # Nếu caller truyền sẵn shared_graph (compile 1 lần dùng chung mọi phiên) thì chạy thẳng trên đó
    if shared_graph is not None:
        graph = shared_graph
    else:
        graph = build_downstream_graph(
            node2_llm_runner=node2_llm_runner,
            node3_qdrant_client=node3_qdrant_client,
            node3_embed_fn=node3_embed_fn,
            node3f_qdrant_client=node3f_qdrant_client,
            node3f_embed_fn=node3f_embed_fn,
            node6_llm_runner=node6_llm_runner,
            node10a_llm_runner=node10a_llm_runner,
        )

    has_checkpointer = getattr(graph, "checkpointer", None) is not None
    # Toán tử 'or ""' tránh None trước khi cắt khoảng trắng cho thread_id
    clean_thread_id = str(thread_id or "").strip()
    # Kiểm tra tường minh: graph gắn checkpointer bắt buộc phải có thread_id hợp lệ
    if has_checkpointer and not clean_thread_id:
        raise ValueError("Graph có checkpointer yêu cầu truyền thread_id hợp lệ.")

    # Toán tử if/else bảo vệ khi caller truyền review_result là None hoặc không phải dict
    review_data = review_result if isinstance(review_result, dict) else {}
    # Toán tử 'or "confirm"' mặc định hành động xác nhận khi review_action rỗng/None
    review_action = str(review_data.get("review_action") or "confirm").strip().lower() or "confirm"
    is_cancel = review_action == "cancel"
    raw_user_note = normalize_vn_text(review_data.get("user_note") or "", collapse_ws=True)

    # Tích hợp user_note từ UI1 vào danh sách câu hỏi nếu đang ở trạng thái confirm
    query_items, sub_queries = _ap_dung_user_note(
        user_query=user_query,
        raw_query_items=list(review_data.get("query_items") or []),
        raw_sub_queries=list(review_data.get("sub_queries") or []),
        user_note=raw_user_note,
        review_action=review_action,
    )

    # Reset tường minh toàn bộ dữ liệu lượt cũ và mọi *_meta để tránh rò rỉ metadata giữa các lượt
    input_state: EduRagState = {
        "session_id": session_id,
        "turn_id": turn_id,
        "user_query": user_query,
        "review_action": review_action,
        "query_items": query_items,
        "sub_queries": sub_queries,
        "user_note": raw_user_note,
        "validated_tasks": [],
        "task_packages": [],
        "node2_meta": {},
        "task_retrieval_results": [],
        "node3_meta": {},
        "node3f_meta": {},
        "answer_items": [],
        "summary": None,
        "node6_meta": {},
        "checklist_items": [],
        "completed_tasks": [],
        "all_list_done": False,
        "checklist_meta": {},
        "history_saved": False,
        "conversation_summary_meta": {},
    }

    # Bảo toàn trí nhớ checkpointer: KHÔNG ghi đè conversation_summary/history bằng rỗng khi cancel hoặc caller không truyền
    if has_checkpointer:
        if not is_cancel:
            if conversation_summary is not None and str(conversation_summary).strip():
                input_state["conversation_summary"] = str(conversation_summary)
            if conversation_history:
                input_state["conversation_history"] = list(conversation_history)
    else:
        # Graph stateless (Guest/không checkpointer) nhận trực tiếp ngữ cảnh caller truyền vào
        input_state["conversation_summary"] = str(conversation_summary or "")
        input_state["conversation_history"] = list(conversation_history or [])

    if clean_thread_id:
        return graph.invoke(input_state, config={"configurable": {"thread_id": clean_thread_id}})
    return graph.invoke(input_state)


def chay_luot_hoi(
    app: Any,
    user_query: str,
    thread_id: str,
    review_action: str = "confirm",
    session_id: str = "",
    turn_id: str = "",
) -> dict[str, Any]:
    """Chạy 1 lượt hỏi trên thread_id, reset sạch trường tạm & *_meta nhưng giữ nguyên conversation_summary."""
    # Toán tử 'or ""' tránh None trước khi chuẩn hóa thread_id
    clean_thread_id = str(thread_id or "").strip()
    if getattr(app, "checkpointer", None) is not None and not clean_thread_id:
        raise ValueError("Graph có checkpointer yêu cầu truyền thread_id hợp lệ.")

    # Không ghi đè conversation_summary/conversation_history để MemorySaver tự giữ từ lượt trước
    input_state: EduRagState = {
        "user_query": user_query,
        "review_action": review_action,
        "session_id": session_id,
        "turn_id": turn_id,
        "context_anchor": "",
        "query_items": [],
        "sub_queries": [],
        "user_note": "",
        "node1_meta": {},
        "validated_tasks": [],
        "task_packages": [],
        "node2_meta": {},
        "task_retrieval_results": [],
        "node3_meta": {},
        "node3f_meta": {},
        "answer_items": [],
        "summary": None,
        "node6_meta": {},
        "checklist_items": [],
        "completed_tasks": [],
        "all_list_done": False,
        "checklist_meta": {},
        "history_saved": False,
        "conversation_summary_meta": {},
    }
    config = {"configurable": {"thread_id": clean_thread_id}}
    return app.invoke(input_state, config=config)
