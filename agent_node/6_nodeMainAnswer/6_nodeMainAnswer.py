"""Node: 6_nodeMainAnswer — Tổng hợp câu trả lời cuối cho người dùng dựa trên câu hỏi gốc, kết quả Vector nội bộ, bộ nhớ luật phiên chat và ngữ cảnh web nén (nếu có)."""

from pathlib import Path
import os
import re
import yaml

NODE_DIR = Path(__file__).parent
NODE_STEM = NODE_DIR.name
_SECRET_PATTERN = re.compile(r"(sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\-]{20,}|[?&]key=)")


def load_config() -> dict:
    """Đọc cấu hình riêng của node 6_nodeMainAnswer và kiểm tra chống lộ key trong YAML."""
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


def load_system_prompt() -> str:
    """Đọc system prompt từ file {NODE_STEM}.prompt.md."""
    prompt_path = NODE_DIR / f"{NODE_STEM}.prompt.md"
    if not prompt_path.exists():
        raise FileNotFoundError(
            f"Thiếu file prompt {prompt_path.name} (trên nhánh main không chứa file .md; "
            f"hãy pull/checkout nhánh tgq/doc hoặc cấp prompt từ nguồn private)."
        )
    return prompt_path.read_text(encoding="utf-8")


def run_node(state: dict) -> dict:
    """Điểm vào chuẩn của node 6_nodeMainAnswer."""
    config = load_config()
    model_cfg = config["model"]
    system_prompt = load_system_prompt()
    api_key = os.getenv(model_cfg.get("api_key_env", ""), "")
    user_query = state.get('user_query', '')
    retrieved_chunks = state.get('retrieved_chunks', [])
    law_cache = state.get('session_law_cache', [])
    web_context = state.get('compressed_web_context', '')

    # TODO: Gọi LLM client bằng model_cfg["api_address"], model_cfg["model_name"],
    # api_key, model_cfg["temperature"], model_cfg["max_tokens"], system_prompt.
    _ = (api_key, system_prompt)

    return {
        **state,
        "answer_text": "",
        "citations": [],
    }
