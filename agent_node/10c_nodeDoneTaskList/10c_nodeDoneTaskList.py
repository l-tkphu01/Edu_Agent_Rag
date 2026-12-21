"""Node 10c: 10c_nodeDoneTaskList — Agent Checklist xác nhận toàn bộ List đã hoàn tất.

Thuần Python tất định (0 token LLM):
- Đối chiếu từng task_id (t1..tN) xuyên suốt Node 2 -> Node 3 -> Node 6.
- Cập nhật danh sách completed_tasks[] và checklist_items[] chi tiết từng đầu việc.
- Xuất cờ `all_list_done` (True chỉ khi 100% câu trong List đã tới trạng thái kết thúc)
  để làm cổng điều kiện trước khi chạy node tóm tắt toàn bộ hội thoại (10a_nodeChatHistory).
- Tuân thủ RULES.md: chỉ trả về partial dict update (không dùng {**state, ...}).
"""

from pathlib import Path
from typing import Any
import time
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo tên thư mục: "10c_nodeDoneTaskList"


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của node 10c_nodeDoneTaskList."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def run_node(state: dict[str, Any]) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph: kiểm tra trạng thái hoàn tất của toàn bộ Task List."""
    start = time.perf_counter()
    limits = (load_config() or {}).get("limits") or {}
    allow_err = bool(limits.get("allow_partial_error_as_done", True))
    allow_skip = bool(limits.get("allow_skipped_as_done", True))

    # Nếu người dùng đã bấm Hủy ở UI1 thì dừng sạch, không kích hoạt node Summarize hội thoại
    if str(state.get("review_action") or "").lower() == "cancel":
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "checklist_items": [],
            "completed_tasks": [],
            "all_list_done": False,
            "checklist_meta": {
                "status": "cancelled",
                "expected_count": 0,
                "done_count": 0,
                "pending_task_ids": [],
                "elapsed_ms": elapsed_ms,
            },
        }

    task_packages = list(state.get("task_packages") or [])
    retrieval_results = list(state.get("task_retrieval_results") or [])
    answer_items = list(state.get("answer_items") or [])

    # Dict comprehension lập bảng tra cứu O(1) theo task_id cho kết quả Node 3 và Node 6
    n3_map = {str(r.get("task_id") or ""): r for r in retrieval_results if r.get("task_id")}
    # Dict comprehension lập bảng tra cứu O(1) theo task_id cho kết quả Node 6
    n6_map = {str(a.get("task_id") or ""): a for a in answer_items if a.get("task_id")}

    # Nếu không có task_packages từ Node 2 thì fallback sang danh sách ở Node 3
    nguon_task = task_packages if task_packages else retrieval_results  # Toán tử if/else rút gọn chọn nguồn task gốc
    if not nguon_task:
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
        elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
        return {
            "checklist_items": [],
            "completed_tasks": [],
            "all_list_done": False,
            "checklist_meta": {
                "status": "empty_list",
                "expected_count": 0,
                "done_count": 0,
                "pending_task_ids": [],
                "elapsed_ms": elapsed_ms,
            },
        }

    # Sắp xếp danh sách kỳ vọng theo order (lambda lấy khóa "order")
    nguon_sap_xep = sorted(nguon_task, key=lambda muc: int(muc.get("order", 0)))
    checklist_items: list[dict[str, Any]] = []
    completed_tasks: list[str] = []
    pending_ids: list[str] = []
    terminal_statuses: set[str] = {"ok"}
    if allow_err:
        terminal_statuses.add("error")
    if allow_skip:
        terminal_statuses.add("skipped")

    for t in nguon_sap_xep:
        tid = str(t.get("task_id") or "").strip()
        if not tid:
            continue
        r3 = n3_map.get(tid) or {}
        a6 = n6_map.get(tid) or {}
        n6_status = str(a6.get("status") or "pending")
        is_done = n6_status in terminal_statuses

        if is_done:
            ans_st = str(a6.get("answer_status") or n6_status)
            ver_st = str((a6.get("verification") or {}).get("status") or "")
            completed_tasks.append(f"{tid}: {n6_status} ({ans_st}, verify={ver_st})")
        else:
            pending_ids.append(tid)

        checklist_items.append(
            {
                "task_id": tid,
                "order": int(t.get("order") or 0),
                "q_main": str(t.get("q_main") or ""),
                "node2_status": str(t.get("status") or "ok"),
                "node3_status": str(r3.get("status") or "pending"),
                "node6_status": n6_status,
                "answer_status": str(a6.get("answer_status") or "pending"),
                "verify_status": str((a6.get("verification") or {}).get("status") or "pending"),
                "needs_web_search": bool(a6.get("needs_web_search", False)),
                "done": is_done,
            }
        )

    all_done = len(checklist_items) > 0 and len(pending_ids) == 0
    # Toán tử if/else rút gọn: xác định nhãn trạng thái tổng thể của Checklist
    st_tong = "all_done" if all_done else "in_progress"
    # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (mili-giây)
    elapsed_ms = float(f"{(time.perf_counter() - start) * 1000:.1f}")
    return {
        "checklist_items": checklist_items,
        "completed_tasks": completed_tasks,
        "all_list_done": all_done,
        "checklist_meta": {
            "status": st_tong,
            "expected_count": len(checklist_items),
            "done_count": len(completed_tasks),
            "pending_task_ids": pending_ids,
            "elapsed_ms": elapsed_ms,
        },
    }
