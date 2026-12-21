"""Node: 8_nodeWebEmbedding — Embedding các kết quả web thu được từ Agentic Search và xếp hạng các đoạn sát nghĩa nhất với `final_queries[]`."""

from pathlib import Path
import os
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
    """Đọc cấu hình riêng của node 8_nodeWebEmbedding và kiểm tra chống lộ key, URL SSRF và model: null."""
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
    # Chỉ xác thực URL khi có khai báo api_address
    if api_url:
        validate_safe_url(api_url, field_name=f"api_address trong {config_path.name}")
    return cfg


def run_node(state: dict) -> dict:
    """Điểm vào chuẩn LangGraph của node chờ 8_nodeWebEmbedding (trả partial dict update theo RULES.md §2.2)."""
    config = load_config()
    # Toán tử 'or {}' bảo vệ khi mục model bị null hoặc chưa cấu hình
    model_cfg = config.get("model") or {}
    api_key = os.getenv(str(model_cfg.get("api_key_env") or ""), "")
    final_queries = state.get("final_queries") or []  # Toán tử 'or []' tránh None
    raw_web_results = state.get("raw_web_results") or []  # Toán tử 'or []' tránh None

    # TODO: Gọi API embedding bằng model_cfg["api_address"], model_cfg["model_name"], api_key
    # và thực hiện truy vấn vector DB theo config["retrieval"]["top_k"].
    _ = (api_key, final_queries, raw_web_results)

    # Partial dict update: chỉ trả về khóa node này quản lý, tuyệt đối không dùng {**state, ...}
    return {
        "ranked_web_chunks": [],
    }
