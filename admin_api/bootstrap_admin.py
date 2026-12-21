"""Công cụ CLI tạo bộ thông số Admin ngẫu nhiên hoặc đồng bộ bản băm scrypt từ .env vào DB.

Cách dùng:
    1. Sinh ngẫu nhiên bộ tài khoản/mật khẩu/secret key để tự dán vào .env:
       python admin_api/bootstrap_admin.py --generate
    2. Băm scrypt & nạp (sync) từ .env vào bảng public.admin_accounts (Supabase Postgres):
       python admin_api/bootstrap_admin.py --sync
"""

from pathlib import Path
import argparse
import secrets
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "agent_node"))
sys.path.insert(0, str(PROJECT_ROOT / "ingestion_chunk"))

from admin_auth_service import AdminAuthService
from ingest_qdrant import nap_bien_moi_truong_tu_env
from session_store import SessionStore


def generate_env_snippet() -> str:
    """Sinh chuỗi mẫu 3 biến môi trường Admin độ ngẫu nhiên cao để tự dán vào .env."""
    username = f"admin_{secrets.token_hex(3)}"
    password = secrets.token_urlsafe(18)
    secret_key = secrets.token_urlsafe(32)
    return (
        f"ADMIN_USERNAME={username}\n"
        f"ADMIN_PASSWORD={password}\n"
        f"ADMIN_SECRET_KEY={secret_key}\n"
    )


def main() -> int:
    """Điểm vào CLI hỗ trợ --generate và --sync."""
    parser = argparse.ArgumentParser(description="Khởi tạo / đồng bộ tài khoản Admin bảo mật cao.")
    parser.add_argument("--generate", action="store_true", help="Sinh ngẫu nhiên 3 biến Admin để tự dán vào .env.")
    parser.add_argument("--sync", action="store_true", help="Đọc .env, băm scrypt và đồng bộ vào DB.")
    args = parser.parse_args()

    # In mẫu 3 biến mới ra terminal để người dùng tự copy vào .env (không tự ghi đè .env)
    if args.generate:
        print("# Dán 3 dòng này vào file .env (KHÔNG commit lên Git!):")
        print(generate_env_snippet())
        return 0

    # Đọc .env, băm scrypt password + secret_key rồi lưu vào Postgres/SQLite
    if args.sync:
        nap_bien_moi_truong_tu_env(PROJECT_ROOT / ".env")
        store = SessionStore()
        # Luôn đóng connection pool gọn khi kết thúc CLI
        try:
            svc = AdminAuthService(session_store=store, auto_sync_env=True)
            # Báo lỗi rõ ràng nếu thiếu biến môi trường hoặc không đạt độ mạnh tối thiểu
            if not svc.configured:
                print(f"[FAIL] {svc.init_error}")
                return 1
            print(f"[PASS] Đã băm scrypt và đồng bộ tài khoản Admin vào backend: {svc.backend_name}")
            return 0
        finally:
            store.close()

    parser.print_help()
    return 1


# Chạy CLI khi thực thi trực tiếp file này
if __name__ == "__main__":
    sys.exit(main())
