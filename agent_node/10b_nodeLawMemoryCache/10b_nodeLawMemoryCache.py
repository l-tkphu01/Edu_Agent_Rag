"""Node: 10b_nodeLawMemoryCache — Agent chạy ngầm song song: cache bộ nhớ các điều luật đã từng sử dụng trong phiên chat để nhớ ngữ cảnh khi hỏi tiếp."""

from pathlib import Path
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name


def load_config() -> dict:
    """Đọc cấu hình riêng của node 10b_nodeLawMemoryCache."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def run_node(state: dict) -> dict:
    """Điểm vào chuẩn của node 10b_nodeLawMemoryCache."""
    _config = load_config()
    session_id = state.get('session_id', 'default')
    citations = state.get('citations', [])

    # TODO: Triển khai logic lưu trữ / bộ nhớ / theo dõi tiến độ tại đây.
    return {
        **state,
        "session_law_cache": state.get("session_law_cache", []),
    }
