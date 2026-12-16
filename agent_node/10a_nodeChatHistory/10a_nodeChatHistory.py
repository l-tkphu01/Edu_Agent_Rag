"""Node: 10a_nodeChatHistory — Agent chạy ngầm song song: lưu lịch sử câu hỏi, câu trả lời của phiên chat (và tách riêng bản nháp nếu người dùng bấm Hủy truy vấn)."""

from pathlib import Path
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name


def load_config() -> dict:
    """Đọc cấu hình riêng của node 10a_nodeChatHistory."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def run_node(state: dict) -> dict:
    """Điểm vào chuẩn của node 10a_nodeChatHistory."""
    _config = load_config()
    session_id = state.get('session_id', 'default')
    status = state.get('status', 'completed')

    # TODO: Triển khai logic lưu trữ / bộ nhớ / theo dõi tiến độ tại đây.
    return {
        **state,
        "history_saved": True,
    }
