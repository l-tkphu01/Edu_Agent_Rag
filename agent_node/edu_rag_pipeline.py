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

AGENT_NODE_DIR = Path(__file__).resolve().parent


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

    # Dữ liệu Node 3
    task_retrieval_results: list[dict[str, Any]]
    node3_meta: dict[str, Any]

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
    """Nạp module Python thật của 1 node bằng importlib (hỗ trợ tên thư mục bắt đầu bằng số)."""
    duong_dan = AGENT_NODE_DIR / node_folder / f"{node_folder}.py"
    # Báo lỗi rõ ràng nếu thiếu file code node thay vì lỗi khó hiểu ở runtime
    if not duong_dan.exists():
        raise FileNotFoundError(f"Không tìm thấy node: {duong_dan}")
    spec = importlib.util.spec_from_file_location(f"edu_rag_{node_folder}", duong_dan)
    if spec is None or spec.loader is None:
        raise ImportError(f"Không thể tạo spec nạp module cho node: {node_folder}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_pipeline_modules() -> dict[str, Any]:
    """Nạp đồng bộ cả 6 module node thật của toàn bộ pipeline."""
    return {
        "node1": _nap_module_node("1_nodeQueryRewrite"),
        "node2": _nap_module_node("2_nodeTaskOrchestrator"),
        "node3": _nap_module_node("3_nodeHybridRetrieve"),
        "node6": _nap_module_node("6_nodeMainAnswer"),
        "node10c": _nap_module_node("10c_nodeDoneTaskList"),
        "node10a": _nap_module_node("10a_nodeChatHistory"),
    }


def _dinh_tuyen_sau_node1(state: EduRagState) -> str:
    """Rẽ nhánh sau Node 1: dừng ngay khi hủy, lỗi hoặc không tách được câu hỏi hợp lệ."""
    # Toán tử 'or ""' tránh lỗi khi review_action chưa được set (None)
    if str(state.get("review_action") or "").lower() == "cancel":
        return "dung_luong"
    meta1 = state.get("node1_meta") or {}
    if meta1.get("status") != "ok":
        return "dung_luong"
    # Nếu không có câu hỏi con hợp lệ thì không gọi các node phía sau để tránh lãng phí token
    if not (state.get("sub_queries") or []):
        return "dung_luong"
    return "tiep_tuc_node2"


def _dinh_tuyen_sau_checklist(state: EduRagState) -> str:
    """Cổng sau 10c_nodeDoneTaskList: chỉ chạy 10a_nodeChatHistory khi toàn bộ List đã hoàn tất."""
    if bool(state.get("all_list_done", False)):
        return "tom_tat_hoi_thoai"
    return "ket_thuc"


def build_edu_rag_graph(
    checkpointer: Any = None,
    use_default_memory: bool = True,
    node1_llm_runner: Callable[..., Any] | None = None,
    node2_llm_runner: Callable[..., Any] | None = None,
    node3_qdrant_client: Any = None,
    node3_embed_fn: Callable[..., Any] | None = None,
    node6_llm_runner: Callable[..., Any] | None = None,
    node10a_llm_runner: Callable[..., Any] | None = None,
):
    """Dựng và compile StateGraph toàn luồng 1 -> 2 -> 3 -> 6 -> 10c -> 10a kèm MemorySaver."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    mods = load_pipeline_modules()

    def _node1_step(state: EduRagState) -> dict[str, Any]:
        """Bước 1: Chặn sớm nếu cancel; ngược lại gọi Node 1 kèm conversation_summary hiện có trong State."""
        if str(state.get("review_action") or "").lower() == "cancel":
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
        """Bước 2: Chuẩn hóa Task List và viết lại 1 câu q_policy cho từng Qi."""
        return mods["node2"].run_node(dict(state), llm_runner=node2_llm_runner)

    def _node3_step(state: EduRagState) -> dict[str, Any]:
        """Bước 3: Truy xuất lai Qdrant RRF (5 Parent) + Cosine BGE-M3 (+2 Parent) độc lập từng Qi."""
        return mods["node3"].run_node(
            dict(state),
            qdrant_client=node3_qdrant_client,
            embed_fn=node3_embed_fn,
        )

    def _node6_step(state: EduRagState) -> dict[str, Any]:
        """Bước 6: Main LLM + Kiểm duyệt 6b2 (rewrite tối đa 1 lần) + tổng hợp lượt hiện tại."""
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
    workflow.add_edge("2_nodeTaskOrchestrator", "3_nodeHybridRetrieve")
    workflow.add_edge("3_nodeHybridRetrieve", "6_nodeMainAnswer")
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
    node6_llm_runner: Callable[..., Any] | None = None,
    node10a_llm_runner: Callable[..., Any] | None = None,
):
    """Dựng StateGraph phần sau cổng duyệt UI1: 2 -> 3 -> 6 -> 10c -> (nếu xong hết) -> 10a.

    Khi truyền `checkpointer` (VD: PostgresSaver của Supabase), graph chỉ cần compile 1 lần
    và dùng chung cho mọi phiên; từng phiên chỉ khác nhau ở `config={"configurable": {"thread_id": ...}}`.
    """
    from langgraph.graph import END, START, StateGraph

    mods = load_pipeline_modules()

    def _node2_step(state: EduRagState) -> dict[str, Any]:
        """Bước 2: Chuẩn hóa Task List đã duyệt từ UI1 và viết lại q_policy cho từng Qi."""
        return mods["node2"].run_node(dict(state), llm_runner=node2_llm_runner)

    def _node3_step(state: EduRagState) -> dict[str, Any]:
        """Bước 3: Truy xuất lai Qdrant RRF (5 Parent) + Cosine BGE-M3 (+2 Parent) độc lập từng Qi."""
        return mods["node3"].run_node(
            dict(state),
            qdrant_client=node3_qdrant_client,
            embed_fn=node3_embed_fn,
        )

    def _node6_step(state: EduRagState) -> dict[str, Any]:
        """Bước 6: Main LLM + Kiểm duyệt trích dẫn 6b2 (rewrite tối đa 1 lần) + tổng hợp lượt."""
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
    workflow.add_node("6_nodeMainAnswer", _node6_step)
    workflow.add_node("10c_nodeDoneTaskList", _node10c_step)
    workflow.add_node("10a_nodeChatHistory", _node10a_step)

    workflow.add_edge(START, "2_nodeTaskOrchestrator")
    workflow.add_edge("2_nodeTaskOrchestrator", "3_nodeHybridRetrieve")
    workflow.add_edge("3_nodeHybridRetrieve", "6_nodeMainAnswer")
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
    conversation_summary: str = "",
    conversation_history: list[dict[str, Any]] | None = None,
    shared_graph: Any = None,
    thread_id: str = "",
    node2_llm_runner: Callable[..., Any] | None = None,
    node3_qdrant_client: Any = None,
    node3_embed_fn: Callable[..., Any] | None = None,
    node6_llm_runner: Callable[..., Any] | None = None,
    node10a_llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Chạy thật luồng 2 -> 3 -> 6 -> 10c -> 10a (ưu tiên tái sử dụng shared_graph theo thread_id)."""
    # Nếu caller truyền sẵn shared_graph (compile 1 lần dùng chung mọi phiên) thì chạy thẳng trên đó
    if shared_graph is not None:
        graph = shared_graph
    else:
        graph = build_downstream_graph(
            node2_llm_runner=node2_llm_runner,
            node3_qdrant_client=node3_qdrant_client,
            node3_embed_fn=node3_embed_fn,
            node6_llm_runner=node6_llm_runner,
            node10a_llm_runner=node10a_llm_runner,
        )
    input_state: EduRagState = {
        "session_id": session_id,
        "turn_id": turn_id,
        "user_query": user_query,
        "review_action": str(review_result.get("review_action") or "confirm"),
        "query_items": list(review_result.get("query_items") or []),
        "sub_queries": list(review_result.get("sub_queries") or []),
        "user_note": str(review_result.get("user_note") or ""),
        "conversation_summary": str(conversation_summary or ""),
        "conversation_history": list(conversation_history or []),
        "validated_tasks": [],
        "task_packages": [],
        "task_retrieval_results": [],
        "answer_items": [],
        "summary": None,
        "checklist_items": [],
        "completed_tasks": [],
        "all_list_done": False,
        "history_saved": False,
    }
    if thread_id:
        return graph.invoke(input_state, config={"configurable": {"thread_id": thread_id}})
    return graph.invoke(input_state)


def chay_luot_hoi(
    app: Any,
    user_query: str,
    thread_id: str,
    review_action: str = "confirm",
    session_id: str = "",
    turn_id: str = "",
) -> dict[str, Any]:
    """Chạy 1 lượt hỏi trên thread_id, reset trường tạm của lượt cũ nhưng giữ nguyên conversation_summary."""
    # Không ghi đè conversation_summary/conversation_history để MemorySaver tự giữ từ lượt trước
    input_state: EduRagState = {
        "user_query": user_query,
        "review_action": review_action,
        "session_id": session_id,
        "turn_id": turn_id,
        "validated_tasks": [],
        "task_packages": [],
        "task_retrieval_results": [],
        "answer_items": [],
        "summary": None,
        "checklist_items": [],
        "completed_tasks": [],
        "all_list_done": False,
        "history_saved": False,
    }
    config = {"configurable": {"thread_id": thread_id}}
    return app.invoke(input_state, config=config)
