"""Node: 5_nodeVectorRetrieve — Embedding cả 4 query của từng mục, so sánh Embedding Vector trong kho Luật Giáo dục nội bộ và trả về Parent-Child Chunk kèm thông tin trang/vị trí PDF gốc."""

from pathlib import Path
import os
import re
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name
_SECRET_PATTERN = re.compile(r"(sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\-]{20,}|[?&]key=)")


def load_config() -> dict:
    """Đọc cấu hình riêng của node 5_nodeVectorRetrieve và kiểm tra chống lộ key trong YAML."""
    config_path = NODE_DIR / f"{NODE_STEM}.config.yaml"
    raw = config_path.read_text(encoding="utf-8")
    if _SECRET_PATTERN.search(raw):
        raise ValueError(f"Phát hiện khả năng lộ API key trong {config_path.name}. Chỉ dùng api_key_env!")
    cfg = yaml.safe_load(raw)
    api_url = (cfg.get("model", {}).get("api_address") or "").strip()
    if api_url and not (
        api_url.startswith("https://")
        or api_url.startswith("http://localhost")
        or api_url.startswith("http://127.0.0.1")
    ):
        raise ValueError(f"api_address không an toàn trong {config_path.name}: {api_url}")
    return cfg


def run_node(state: dict) -> dict:
    """Điểm vào chuẩn của node 5_nodeVectorRetrieve."""
    config = load_config()
    model_cfg = config["model"]
    api_key = os.getenv(model_cfg.get("api_key_env", ""), "")
    expanded_queries = state.get('expanded_queries', [])

    # TODO: Gọi API embedding bằng model_cfg["api_address"], model_cfg["model_name"], api_key
    # và thực hiện truy vấn vector DB theo config["retrieval"]["top_k"].
    _ = api_key

    return {
        **state,
        "retrieved_chunks": [],
    }
