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
import sys
import time
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name  # Tiền tố chuẩn theo tên thư mục: "10c_nodeDoneTaskList"
AGENT_NODE_DIR = NODE_DIR.parent
# Đưa thư mục agent_node vào sys.path để import backend_utils khi nạp node độc lập bằng importlib
if str(AGENT_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_NODE_DIR))

from backend_utils import parse_int_safe


def load_config() -> dict[str, Any]:
    """Đọc cấu hình riêng của node 10c_nodeDoneTaskList."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    # Toán tử 'or {}' bảo vệ trường hợp file YAML trống
    return yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}


def run_node(state: dict[str, Any]) -> dict[str, Any]:
    """Điểm vào chuẩn LangGraph: kiểm tra trạng thái hoàn tất của toàn bộ Task List."""
    start = time.perf_counter()
    # Toán tử 'or {}' tránh lỗi khi cấu hình thiếu khóa limits
    limits = (load_config() or {}).get("limits") or {}
    allow_err = bool(limits.get("allow_partial_error_as_done", True))
    allow_skip = bool(limits.get("allow_skipped_as_done", True))

    # Nếu người dùng đã bấm Hủy ở UI1 thì dừng sạch, không kích hoạt node Summarize hội thoại
    if str(state.get("review_action") or "").strip().lower() == "cancel":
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
                "unexpected_task_ids": [],
                "elapsed_ms": elapsed_ms,
            },
        }

    # Toán tử 'or []' chuyển None sang list rỗng để sao chép an toàn không mutate state gốc
    task_packages = list(state.get("task_packages") or [])
    retrieval_results = list(state.get("task_retrieval_results") or [])
    answer_items = list(state.get("answer_items") or [])

    # Lập bảng tra cứu O(1) cho Node 3 với task_id đã xóa khoảng trắng thừa 2 đầu
    n3_map: dict[str, dict[str, Any]] = {}
    # Duyệt từng kết quả truy xuất Node 3 và chuẩn hóa task_id
    for r in retrieval_results:
        if not isinstance(r, dict):
            continue
        tid_n3 = str(r.get("task_id") or "").strip()
        if tid_n3:
            n3_map[tid_n3] = r

    # Lập bảng tra cứu O(1) cho Node 6 với task_id đã xóa khoảng trắng thừa 2 đầu
    n6_map: dict[str, dict[str, Any]] = {}
    # Duyệt từng câu trả lời Node 6 và chuẩn hóa task_id
    for a in answer_items:
        if not isinstance(a, dict):
            continue
        tid_n6 = str(a.get("task_id") or "").strip()
        if tid_n6:
            n6_map[tid_n6] = a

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
                "unexpected_task_ids": list(n6_map.keys()),
                "elapsed_ms": elapsed_ms,
            },
        }

    # Sắp xếp danh sách kỳ vọng theo order an toàn bằng parse_int_safe (chống crash khi order=None)
    nguon_sap_xep = sorted(
        nguon_task,
        # lambda dùng parse_int_safe kèm if/else rút gọn phòng phần tử không phải dict hoặc order=None
        key=lambda muc: parse_int_safe(muc.get("order"), 0) if isinstance(muc, dict) else 0,
    )
    checklist_items: list[dict[str, Any]] = []
    completed_tasks: list[str] = []
    pending_ids: list[str] = []
    expected_ids: set[str] = set()
    terminal_statuses: set[str] = {"ok"}
    # Nếu cấu hình cho phép tính task lỗi đã cô lập là hoàn tất thì thêm vào tập trạng thái kết thúc
    if allow_err:
        terminal_statuses.add("error")
    # Nếu cấu hình cho phép tính task bị bỏ qua (skipped) là hoàn tất thì thêm vào tập trạng thái kết thúc
    if allow_skip:
        terminal_statuses.add("skipped")

    # Duyệt từng đầu việc kỳ vọng để đối chiếu xuyên suốt Node 2 -> Node 3 -> Node 6
    for idx, t in enumerate(nguon_sap_xep, start=1):
        # Toán tử if/else bảo vệ nếu phần tử trong danh sách bị sai kiểu dữ liệu
        item_dict = t if isinstance(t, dict) else {}
        tid = str(item_dict.get("task_id") or "").strip()
        order_val = parse_int_safe(item_dict.get("order"), 0)

        # Nếu task thiếu task_id (rỗng) thì đánh dấu invalid_task vào pending, tuyệt đối không bỏ qua im lặng
        if not tid:
            invalid_id = f"invalid_task_{idx}"
            pending_ids.append(invalid_id)
            checklist_items.append(
                {
                    "task_id": invalid_id,
                    "order": order_val,
                    "q_main": str(item_dict.get("q_main") or ""),
                    "node2_status": "invalid_task",
                    "node3_status": "pending",
                    "node6_status": "invalid_task",
                    "answer_status": "invalid_task",
                    "verify_status": "pending",
                    "needs_web_search": False,
                    "done": False,
                }
            )
            continue

        expected_ids.add(tid)
        # Toán tử 'or {}' trả dict rỗng nếu task chưa có kết quả ở Node 3 hoặc Node 6
        r3 = n3_map.get(tid) or {}
        a6 = n6_map.get(tid) or {}
        # Chuẩn hóa trạng thái Node 6 về chữ thường & bỏ khoảng trắng (chấp nhận cả "OK")
        n6_status = str(a6.get("status") or "pending").strip().lower() or "pending"
        is_done = n6_status in terminal_statuses

        # Phân loại task đã kết thúc vào completed_tasks, ngược lại đẩy vào pending_ids để chặn cổng 10a
        if is_done:
            ans_st = str(a6.get("answer_status") or n6_status)
            ver_st = str((a6.get("verification") or {}).get("status") or "")
            completed_tasks.append(f"{tid}: {n6_status} ({ans_st}, verify={ver_st})")
        else:
            pending_ids.append(tid)

        checklist_items.append(
            {
                "task_id": tid,
                "order": order_val,
                "q_main": str(item_dict.get("q_main") or ""),
                "node2_status": str(item_dict.get("status") or "ok"),
                "node3_status": str(r3.get("status") or "pending"),
                "node6_status": n6_status,
                "answer_status": str(a6.get("answer_status") or "pending"),
                "verify_status": str((a6.get("verification") or {}).get("status") or "pending"),
                "needs_web_search": bool(a6.get("needs_web_search", False)),
                "done": is_done,
            }
        )

    # Phát hiện các task_id dư xuất hiện trong Node 6 / Node 3 nhưng không nằm trong danh sách kỳ vọng
    unexpected_task_ids: list[str] = []
    # Duyệt toàn bộ khóa ở n6_map và n3_map để ghi nhận các task lạ ngoài task_packages
    for extra_tid in list(n6_map.keys()) + list(n3_map.keys()):
        if extra_tid not in expected_ids and extra_tid not in unexpected_task_ids:
            unexpected_task_ids.append(extra_tid)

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
            "unexpected_task_ids": unexpected_task_ids,
            "elapsed_ms": elapsed_ms,
        },
    }
