"""Node: 10b_nodeLawMemoryCache — Agent chạy ngầm song song: cache bộ nhớ các điều luật đã từng sử dụng trong phiên chat để nhớ ngữ cảnh khi hỏi tiếp."""

from pathlib import Path
import sys
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name
AGENT_NODE_DIR = NODE_DIR.parent
# Đưa thư mục agent_node vào sys.path để import backend_utils khi nạp node độc lập bằng importlib
if str(AGENT_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_NODE_DIR))

from backend_utils import SECRET_PATTERN, validate_safe_url

# Giữ bí danh tương thích ngược trỏ về biểu thức chuẩn trong backend_utils
_SECRET_PATTERN = SECRET_PATTERN


def load_config() -> dict:
    """Đọc cấu hình riêng của node 10b_nodeLawMemoryCache và kiểm tra chống lộ key, URL SSRF và model: null."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    raw = config_path.read_text(encoding="utf-8")
    # Chặn sớm nếu file YAML vô tình chứa API key thật
    if _SECRET_PATTERN.search(raw):
        raise ValueError(f"Phát hiện khả năng lộ API key trong {config_path.name}. Chỉ dùng api_key_env!")
    # Toán tử 'or {}' bảo vệ trường hợp file YAML trống
    cfg = yaml.safe_load(raw) or {}
    if not isinstance(cfg, dict):
        raise ValueError(f"Cấu hình trong {config_path.name} phải là mapping YAML hợp lệ.")
    # Toán tử 'or {}' tránh lỗi AttributeError khi khóa model trong YAML là null
    model_cfg = cfg.get("model") or {}
    if not isinstance(model_cfg, dict):
        raise ValueError(f"Mục model trong {config_path.name} phải là mapping YAML hợp lệ.")
    # Toán tử 'or ""' tránh None trước khi cắt khoảng trắng
    api_url = str(model_cfg.get("api_address") or "").strip()
    # Chỉ xác thực URL khi có khai báo api_address (node 10b mặc định chạy code thuần nên để trống)
    if api_url:
        validate_safe_url(api_url, field_name=f"api_address trong {config_path.name}")
    return cfg


def run_node(state: dict) -> dict:
    """Điểm vào chuẩn LangGraph của node chờ 10b_nodeLawMemoryCache (trả partial dict update theo RULES.md §2.2)."""
    _config = load_config()
    session_id = state.get("session_id") or "default"  # Toán tử 'or "default"' tránh None
    citations = state.get("citations") or []  # Toán tử 'or []' tránh None
    _ = (_config, session_id, citations)

    # Partial dict update: chỉ trả danh sách phần tử mới bổ sung (rỗng = không nhân đôi reducer Annotated[..., add])
    return {
        "session_law_cache": [],
    }
