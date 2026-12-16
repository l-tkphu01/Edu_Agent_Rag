# 10c_nodeDoneTaskList

- **Công dụng:** Agent chạy ngầm song song: theo dõi và cập nhật danh sách các đầu việc đã thực hiện xong ở cả nhánh Retrieve nội bộ lẫn Tra cứu sâu Internet.

## Luồng dữ liệu (`Input → Output`)

| Chiều | Dữ liệu | Từ node / Đến node |
| :--- | :--- | :--- |
| **Input** | `task_event` (tên bước/mục vừa xong, trạng thái) | Nhận từ: **`5_nodeVectorRetrieve`** và **`9_nodeContextCompress`** |
| **Output** | `completed_tasks[]` (checklist tiến độ đã hoàn thành) | Chuyển tới: **UI hiển thị dòng tiến độ ngắn gọn** *(VD: "Đang tìm mục 2/3…")* |

## Ví dụ ngắn
- **Input:** Sự kiện hoàn tất mục 1/2 ở nhánh nội bộ và hoàn tất nén web.
- **Output:** `completed_tasks: ["Tìm mục 1", "Tìm mục 2", "Tra cứu sâu Internet"]`.
