# System Prompt — 10c_nodeDoneTaskList

Node `10c_nodeDoneTaskList` là **Agent Checklist thuần Python tất định** (`0` token LLM).
Nhiệm vụ: đối chiếu danh sách `task_packages` (Node 2), `task_retrieval_results` (Node 3) và `answer_items` (Node 6) để xác nhận `all_list_done` (`N/N` câu trong List đã xử lý xong) trước khi cho phép chạy node tóm tắt toàn bộ hội thoại (`10a_nodeChatHistory`).
