"""Node: 10c_nodeDoneTaskList — Agent chạy ngầm song song: theo dõi và cập nhật danh sách các đầu việc đã thực hiện xong ở cả nhánh Retrieve nội bộ lẫn Tra cứu sâu Internet."""

from pathlib import Path
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name


def load_config() -> dict:
    """Đọc cấu hình riêng của node 10c_nodeDoneTaskList."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def run_node(state: dict) -> dict:
    """Điểm vào chuẩn của node 10c_nodeDoneTaskList."""
    _config = load_config()
    completed = list(state.get('completed_tasks', []))

    # TODO: Triển khai logic lưu trữ / bộ nhớ / theo dõi tiến độ tại đây.
    return {
        **state,
        "completed_tasks": completed,
    }
