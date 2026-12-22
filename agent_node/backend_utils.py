r"""Tiện ích bảo mật, chuẩn hóa dữ liệu và giải mã JSON dùng chung cho toàn bộ backend Edu_Agent_Rag.

Tập trung xử lý nhất quán 8 nhóm lỗi hệ thống xuyên suốt mọi node:
1. Kiểm tra URL an toàn bằng urllib.parse (chống SSRF bypass `localhost.evil.com`, `@`, IP metadata).
2. Nhận diện secret key hiện đại (`sk-or-v1-`, `sk-proj-`, `pplx-`, `AIza...`) trong file YAML.
3. Biểu thức số hiệu văn bản pháp luật Việt Nam bao phủ 100% Luật QH (`QH14`/`QH15`) và `VBHN`.
4. Chuẩn hóa Unicode NFC và loại bỏ ký tự điều khiển `\x00` / zero-width (`\u200b`..`\u200d`, `\ufeff`).
5. Thoát khung thẻ XML (kể cả biến thể khoảng trắng / self-closing / `<system>`) và attribute XML.
6. Giải mã đối tượng JSON an toàn bằng `JSONDecoder.raw_decode` (không tham lam `r"\{.*\}"`).
7. Phân loại chính xác lỗi timeout thật vs lỗi đứt kết nối mạng thoáng qua (`RemoteProtocolError`).
8. Xác thực ngày ISO nghiêm ngặt (`YYYY-MM-DD`), tạo tên tệp log an toàn kèm hash và ép kiểu danh sách.
"""

from datetime import date
from typing import Any, Iterable
from urllib.parse import urlparse
import hashlib
import html
import ipaddress
import json
import re
import unicodedata

# Biểu thức dò khóa bí mật API dán nhầm vào file YAML (gồm OpenRouter, OpenAI, Perplexity, Google)
SECRET_PATTERN = re.compile(
    r"(?:sk-(?:or-v1-|proj-)?[A-Za-z0-9_\-]{16,}|pplx-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z_\-]{20,}|[?&]key=)"
)

# Biểu thức số hiệu văn bản pháp luật VN chuẩn (khớp 100% Luật QH14/QH15, VBHN, NĐ-CP, TT-BGDĐT, QĐ-TTg)
LEGAL_DOC_CODE_RE = re.compile(
    r"\b\d+/(?:\d{4}/[A-Za-z0-9À-ỹĐđ\-]+|VBHN-[A-Za-z0-9À-ỹĐđ\-]+)\b"
)

# Ký tự điều khiển nguy hiểm (trừ \t \n \r) và ký tự vô hình zero-width / BOM
_CONTROL_AND_ZW_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200d\u2060\ufeff]")

# Tập tên thẻ khung hệ thống mặc định cần vô hiệu hóa để chống Indirect Prompt Injection
DEFAULT_XML_TAGS: tuple[str, ...] = (
    "user_query",
    "user_query_item",
    "user_query_list",
    "user_question",
    "user_form_request",
    "form_candidates",
    "form_candidate",
    "conversation_context",
    "previous_conversation_summary",
    "previous_summary",
    "current_turn_qa",
    "latest_turn",
    "law_chunk",
    "legal_context",
    "legal_document",
    "review_feedback",
    "previous_draft",
    "draft_answer",
    "verified_answers",
    "web_context",
    "source_doc",
    "ocr_batch",
    "chunk",
    "system",
    "assistant",
    "instructions",
)

# Hậu tố tên miền DNS hợp lệ theo RFC 1123
_DNS_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)

# Regex tháo khối markdown fence ```json ... ```
_FENCE_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", flags=re.IGNORECASE | re.DOTALL)


def validate_safe_url(
    raw_url: str,
    *,
    allow_qdrant_docker: bool = False,
    field_name: str = "api_address",
) -> str:
    """Kiểm tra URL đích an toàn bằng urlparse: chặn userinfo, SSRF prefix, IP metadata và scheme lạ."""
    # Toán tử 'or ""' tránh None trước khi cắt khoảng trắng
    cleaned = str(raw_url or "").strip()
    # Chặn ngay chuỗi rỗng hoặc chứa ký tự xuống dòng / backslash gây lệch parser
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\t", "\\", "\x00")):
        raise ValueError(f"{field_name} không hợp lệ: {cleaned!r}")

    # Phân tích cấu trúc URL; ném ValueError rõ ràng nếu URL sai cú pháp IPv6/port
    try:
        parsed = urlparse(cleaned)
    except ValueError as err:
        raise ValueError(f"{field_name} sai cú pháp URL: {cleaned}") from err

    # Cấm tuyệt đối phần userinfo (user:pass@host) chống lừa đảo host qua '@'
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{field_name} không được chứa thông tin userinfo (@): {cleaned}")

    # Toán tử 'or ""' chuẩn hóa scheme và hostname về chữ thường
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    # Yêu cầu bắt buộc phải có hostname hợp lệ
    if not host:
        raise ValueError(f"{field_name} thiếu tên miền/host hợp lệ: {cleaned}")

    # Kiểm tra port hợp lệ nếu có khai báo
    try:
        _ = parsed.port
    except ValueError as err:
        raise ValueError(f"{field_name} chứa cổng không hợp lệ: {cleaned}") from err

    # Chặn IP cloud metadata link-local (169.254.0.0/16, fe80::/10) trên mọi scheme
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_link_local or ip_obj.is_unspecified:
            raise ValueError(f"{field_name} trỏ tới địa chỉ IP bị chặn: {cleaned}")
    except ValueError as err:
        # Chỉ ném tiếp nếu chính lỗi do chặn IP; nếu host là tên miền DNS thì tiếp tục kiểm tra DNS
        if "bị chặn" in str(err):
            raise
        if not _DNS_HOSTNAME_RE.match(host):
            raise ValueError(f"{field_name} chứa tên miền không hợp lệ: {cleaned}")

    # Nhánh HTTPS chấp nhận host hợp lệ (trừ link-local đã chặn ở trên)
    if scheme == "https":
        return cleaned

    # Nhánh HTTP chỉ cho phép đúng localhost / 127.0.0.1 (và host nội bộ Docker 'qdrant' khi bật cờ)
    allowed_http_hosts = {"localhost", "127.0.0.1"}
    if allow_qdrant_docker:
        allowed_http_hosts.add("qdrant")
    if scheme == "http" and host in allowed_http_hosts:
        return cleaned

    raise ValueError(f"{field_name} không an toàn (chỉ cho phép https hoặc localhost/127.0.0.1): {cleaned}")


def normalize_vn_text(text: Any, *, collapse_ws: bool = False) -> str:
    """Chuẩn hóa Unicode NFC và loại bỏ null byte, ký tự điều khiển, zero-width/BOM."""
    # Toán tử 'or ""' tránh None khi nhận dữ liệu từ JSON/state
    raw = str(text or "")
    nfc = unicodedata.normalize("NFC", raw)
    cleaned = _CONTROL_AND_ZW_RE.sub("", nfc)
    # Tùy chọn gộp nhiều khoảng trắng liên tiếp thành đúng 1 dấu cách
    if collapse_ws:
        return re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def escape_xml_tags(text: Any, tag_names: Iterable[str] | None = None) -> str:
    """Vô hiệu hóa mọi biến thể thẻ XML nhạy cảm (kể cả khoảng trắng, self-closing, chữ hoa/thường)."""
    # Chuẩn hóa NFC và lọc null byte trước khi chạy regex thoát thẻ
    safe = normalize_vn_text(text)
    # Toán tử if/else dùng danh sách thẻ mặc định khi caller không truyền riêng
    names = tuple(tag_names) if tag_names is not None else DEFAULT_XML_TAGS
    # List comprehension thoát ký tự regex cho từng tên thẻ
    escaped_names = [re.escape(n) for n in names if n]
    if not escaped_names:
        return safe
    pattern = re.compile(
        r"(?i)(<\s*/?\s*(?:" + "|".join(escaped_names) + r")(?:\b|[\s/])[^>]*>)"
    )
    # lambda đổi dấu < > thành thực thể HTML an toàn ngay tại thẻ bị khớp
    return pattern.sub(lambda m: m.group(1).replace("<", "&lt;").replace(">", "&gt;"), safe)


def escape_xml_attr(val: Any, max_chars: int = 0) -> str:
    """Thoát an toàn giá trị nằm trong thuộc tính XML (chống phá dấu ngoặc kép và thẻ mở)."""
    cleaned = normalize_vn_text(val, collapse_ws=True)
    # Cắt giới hạn độ dài nếu caller chỉ định max_chars > 0
    if max_chars > 0:
        # Cú pháp [:max_chars] cắt gọn giá trị thuộc tính tránh phình prompt
        cleaned = cleaned[:max_chars]
    return html.escape(cleaned, quote=True)


def extract_ai_content(res: Any) -> tuple[str, str]:
    """Trích xuất (content_text, finish_reason) từ AIMessage/dict, hỗ trợ cả content dạng list block."""
    # Nhánh dict giả lập thường dùng trong unit test mock
    if isinstance(res, dict):
        # Toán tử 'or {}' tránh None khi thiếu response_metadata
        meta = res.get("response_metadata") or {}
        raw_content = res.get("content")
        # Toán tử 'or ""' tránh None khi đọc finish_reason
        reason = str(res.get("finish_reason") or meta.get("finish_reason") or "").strip().lower()
    else:
        meta = getattr(res, "response_metadata", None) or {}
        raw_content = getattr(res, "content", "")
        reason = str(meta.get("finish_reason") or "").strip().lower()

    # Chuẩn hóa content dạng danh sách block (VD: [{"type": "text", "text": "..."}])
    if isinstance(raw_content, list):
        parts: list[str] = []
        # Duyệt từng phần tử block và chỉ lấy chuỗi văn bản thực
        for block in raw_content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                txt = block.get("text")
                if isinstance(txt, str):
                    parts.append(txt)
        content_str = "".join(parts)
    else:
        content_str = str(raw_content or "")
    return (content_str, reason)


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Giải mã JSON object đầu tiên hợp lệ (chịu markdown fence và văn bản có dấu `{}` bao quanh)."""
    chuoi = normalize_vn_text(raw_text).strip()
    if not chuoi:
        raise ValueError("Phản hồi LLM rỗng.")

    # Bước 1: thử giải mã trực tiếp toàn bộ chuỗi
    try:
        direct = json.loads(chuoi)
        if isinstance(direct, dict):
            return direct
    except json.JSONDecodeError:
        pass

    # Bước 2: thử giải mã từng khối markdown fence ```json ... ``` trước
    for match in _FENCE_BLOCK_RE.finditer(chuoi):
        block = match.group(1).strip()
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue

    # Bước 3: dùng JSONDecoder.raw_decode quét từng dấu '{' để tránh lỗi regex tham lam r"\{.*\}"
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        idx = chuoi.find("{", pos)
        if idx == -1:
            break
        try:
            obj, _ = decoder.raw_decode(chuoi, idx)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        pos = idx + 1

    raise ValueError("Phản hồi không chứa đối tượng JSON hợp lệ.")


def is_timeout_error(err: BaseException) -> bool:
    """Kiểm tra lỗi timeout thật theo lớp ngoại lệ (tránh dương tính giả từ HTTP 400 chứa từ 'timeout')."""
    if isinstance(err, TimeoutError):
        return True
    cls_names = {c.__name__.lower() for c in type(err).__mro__}  # Set comprehension lấy tên chuỗi kế thừa lớp lỗi
    timeout_classes = {
        "timeouterror",
        "timeout",
        "readtimeout",
        "connecttimeout",
        "writetimeout",
        "pooltimeout",
        "timeoutexception",
        "apitimeouterror",
    }
    if cls_names & timeout_classes:
        return True
    # Nếu là lỗi tham số (ValueError / BadRequest / HTTP 400) thì tuyệt đối không coi là timeout
    if isinstance(err, ValueError) or any(tok in cls_names for tok in ("badrequest", "validationerror")):
        return False
    msg = str(err).lower()
    return ("timed out" in msg or "read timeout" in msg or "connect timeout" in msg) and "400" not in msg


def is_transient_network_error(err: BaseException) -> bool:
    """Nhận diện lỗi đứt kết nối mạng / 5xx thoáng qua để retry nhanh 1 lần (không retry 400/401/403)."""
    if is_timeout_error(err):
        return False
    cls_names = {c.__name__.lower() for c in type(err).__mro__}  # Set comprehension kiểm tra các lớp lỗi mạng
    transient_classes = {
        "remoteprotocolerror",
        "remotedisconnected",
        "connectionerror",
        "connectionreseterror",
        "connectionabortederror",
        "brokenpipeerror",
        "connecterror",
        "readerror",
        "writeerror",
        "protocolerror",
        "networkerror",
        "internalservererror",
        "serviceunavailableerror",
        "apiconnectionerror",
    }
    if cls_names & transient_classes:
        return True
    msg = str(err).lower()
    # Không bao giờ retry trên lỗi xác thực/yêu cầu sai phía client
    if any(code in msg for code in ("400", "401", "403", "404", "invalid_api_key", "unauthorized")):
        return False
    return any(
        hint in msg
        for hint in (
            "server disconnected",
            "connection reset",
            "remote end closed",
            "broken pipe",
            "502 bad gateway",
            "503 service unavailable",
            "529",
        )
    )


def parse_iso_date_strict(raw: Any) -> date:
    """Phân tích ngày ISO nghiêm ngặt YYYY-MM-DD (kiểm tra lịch thật, từ chối DD/MM/YYYY hay 2026-13-45)."""
    s = normalize_vn_text(raw).strip()
    if len(s) != 10 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValueError(f"Ngày hiệu lực phải đúng định dạng YYYY-MM-DD: {raw!r}")
    # date.fromisoformat tự kiểm tra ngày/tháng hợp lệ trên lịch Gregorian (VD chặn 2026-02-30, 2026-13-45)
    return date.fromisoformat(s)


def safe_log_filename(raw_id: Any, *, suffix: str = ".json", max_prefix: int = 64) -> str:
    """Tạo tên tệp an toàn chống path traversal, quá dài >255 byte và va chạm giữa các chuỗi ký tự lạ."""
    raw_str = normalize_vn_text(raw_id).strip() or "default"
    digest = hashlib.sha256(raw_str.encode("utf-8")).hexdigest()[:8]  # Hậu tố băm 8 ký tự chống va chạm '../a' vs '..\\a'
    safe_prefix = re.sub(r"[^A-Za-z0-9_\-]+", "_", raw_str).strip("_")[:max_prefix] or "id"  # Cắt gọn độ dài an toàn
    return f"{safe_prefix}_{digest}{suffix}"


def coerce_str_list(val: Any) -> list[str]:
    """Chuyển đổi an toàn về list[str] (bọc str đơn thành 1 phần tử, không tách chuỗi thành ký tự)."""
    if val is None:
        return []
    if isinstance(val, str):
        cleaned = val.strip()
        return [cleaned] if cleaned else []
    if isinstance(val, (list, tuple)):
        out: list[str] = []
        # Chỉ giữ phần tử dạng chuỗi có nội dung, bỏ qua phần tử rỗng hoặc sai kiểu
        for item in val:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
        return out
    return []


def parse_int_safe(val: Any, default: int = 0) -> int:
    """Ép kiểu số nguyên an toàn (giữ nguyên giá trị 0, không crash với None hoặc chuỗi chữ)."""
    if val is None or isinstance(val, bool):
        return default
    # Thử chuyển đổi số nguyên, trả default nếu sai định dạng
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def trim_at_word_boundary(text: str, max_chars: int, ellipsis: str = "...") -> str:
    """Cắt gọn chuỗi tiếng Việt theo ranh giới câu/từ để không đứt giữa từ."""
    cleaned = str(text or "").strip()
    if max_chars <= 0 or len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= len(ellipsis):
        return cleaned[:max_chars]  # Cắt cứng khi ngân sách nhỏ hơn dấu ba chấm
    budget = max_chars - len(ellipsis)
    head = cleaned[:budget]  # Cắt phần đầu trong ngân sách
    # Ưu tiên giữ trọn đến dấu chấm câu gần cuối nếu còn ít nhất 60% ngân sách
    last_dot = max(head.rfind(". "), head.rfind("."), head.rfind("; "))
    if last_dot >= int(budget * 0.6):
        return head[: last_dot + 1].strip()
    # Nếu không có dấu câu phù hợp thì lùi về dấu cách gần nhất để không đứt giữa từ
    last_space = head.rfind(" ")
    if last_space >= int(budget * 0.4):
        return head[:last_space].rstrip(" ,;:-") + ellipsis
    return head.rstrip() + ellipsis


# --- Phân loại ý định truy vấn: tra cứu luật ("law") hay tìm biểu mẫu / mẫu đơn ("form_template") ---
INTENT_LAW = "law"
INTENT_FORM_TEMPLATE = "form_template"
VALID_QUERY_INTENTS: frozenset[str] = frozenset({INTENT_LAW, INTENT_FORM_TEMPLATE})

# Các cụm từ gọi thẳng mẫu đơn / biểu mẫu (tín hiệu mạnh, không nhầm với câu hỏi quy định luật)
_FORM_EXPLICIT_RE = re.compile(
    r"(?i)"
    r"(?:\bmẫu\s+(?:đơn|biểu|tờ\s+trình|tờ\s+khai|báo\s+cáo|giấy|phiếu|đề\s+án|quyết\s+định|"
    r"văn\s+bản|học\s+bạ|công\s+khai|dự\s+toán|thông\s+báo|cam\s+kết|biên\s+bản|hợp\s+đồng|"
    r"số\s+\d+[a-zđ]?|ai\d+[a-zđ]?)\b"
    r"|\bbiểu\s+mẫu\b"
    r"|\bđơn\s+mẫu\b"
    r"|\b(?:cho\s+(?:tôi|mình|em|anh|chị|bạn)?\s*(?:xin|xem|lấy)|xin|tải|tìm|cung\s+cấp|"
    r"trích\s+xuất|gửi|hiển\s+thị|xem\s+(?:toàn\s+văn|chi\s+tiết)|soạn|viết|lấy)\s+"
    r"(?:lại\s+|giúp\s+|hộ\s+)?(?:file\s+|tệp\s+|bản\s+)?"
    r"(?:mẫu\b|biểu\s+mẫu\b|tờ\s+khai\b|phiếu\s+đánh\s+giá\b|giấy\s+xác\s+nhận\b|tờ\s+trình\b|"
    r"đơn\s+(?:xin|đề\s+nghị|đăng\s+k[ýí]|thuyên\s+chuyển|chuyển\s+trường|miễn|giảm|"
    r"học\s+lại|nghỉ|bảo\s+lưu|rút\s+hồ\s+sơ|khiếu\s+nại|tố\s+cáo|kiến\s+nghị|cấp\s+học\s+bổng))"
    r"|\bđơn\s+(?:xin|đề\s+nghị|đăng\s+k[ýí])[^\n\?\.,;]{0,80}\b(?:mẫu|biểu\s+mẫu|tải\s+về|điền\s+mẫu)\b)"
)

# Các tên đơn/biểu mẫu đứng ngay đầu câu (VD: "Đơn đề nghị miễn, giảm học phí", "Đơn đăng ký học thêm")
_FORM_TITLE_HEAD_RE = re.compile(
    r"(?i)^\s*(?:file\s+|tệp\s+|bản\s+)?(?:đơn\s+(?:xin|đề\s+nghị|đăng\s+k[ýí])|"
    r"tờ\s+khai|phiếu\s+đánh\s+giá|giấy\s+xác\s+nhận|tờ\s+trình\s+đề\s+nghị)\b"
)

# Dấu hiệu câu đang hỏi QUY ĐỊNH PHÁP LUẬT về thủ tục/hồ sơ chứ không xin biểu mẫu điền sẵn
_LAW_RULE_QUESTION_RE = re.compile(
    r"(?i)(?:nộp\s+ở\s+đâu|nộp\s+cho\s+ai|thời\s+hạn\s+giải\s+quyết|bao\s+lâu\s+(?:được|có|giải\s+quyết)|"
    r"điều\s+kiện\s+(?:gì|nào|để)|thủ\s+tục\s+(?:như\s+thế\s+nào|ra\s+sao|gồm)|"
    r"hồ\s+sơ\s+(?:gồm|cần|bao\s+gồm)|có\s+phải\s+(?:nộp|làm|đóng)|có\s+được\s+(?:miễn|giảm|hưởng)|"
    r"mức\s+(?:hỗ\s+trợ|phụ\s+cấp|học\s+phí|phạt)|bị\s+xử\s+phạt|trách\s+nhiệm\s+của|quyền\s+của)"
)

# Từ khóa chứng tỏ câu thực sự có nhắc tới đơn/mẫu/biểu mẫu (dùng hậu kiểm khi LLM gắn nhãn form_template)
_FORM_SOFT_SIGNAL_RE = re.compile(
    r"(?i)(?:\bmẫu\b|\bbiểu\s+mẫu\b|\bđơn\s+(?:xin|đề\s+nghị|đăng\s+k[ýí]|thuyên\s+chuyển|"
    r"chuyển|miễn|giảm|học\s+lại|nghỉ|bảo\s+lưu|khiếu\s+nại|tố\s+cáo|kiến\s+nghị)\b|"
    r"\btờ\s+khai\b|\btờ\s+trình\b|\bphiếu\s+(?:đăng\s+k[ýí]|đánh\s+giá|kê\s+khai)\b|"
    r"\bgiấy\s+(?:xác\s+nhận|đề\s+nghị)\b|\bhọc\s+bạ\b|\bđề\s+án\b|\bdự\s+toán\s+kinh\s+phí\b|"
    r"\bbản\s+cam\s+kết\b|\bsơ\s+yếu\s+lý\s+lịch\b)"
)


def chuan_hoa_intent_label(raw_intent: Any) -> str | None:
    """Chuẩn hóa nhãn intent từ LLM/state về 'law' hoặc 'form_template' (trả None nếu không nhận diện)."""
    if not isinstance(raw_intent, str):
        return None
    val = normalize_vn_text(raw_intent, collapse_ws=True).lower()
    if val in ("form_template", "form", "mau_don", "bieu_mau", "template"):
        return INTENT_FORM_TEMPLATE
    if val in ("law", "legal", "luat", "policy"):
        return INTENT_LAW
    return None


def phan_loai_intent_cau_hoi(text: Any, llm_intent: Any = None) -> str:
    """Phân loại ý định của 1 câu hỏi con: 'form_template' (tìm mẫu đơn/biểu mẫu) hay 'law' (tra cứu luật).

    Kết hợp chặt chẽ tín hiệu tường minh bằng Python (chống nhầm 'đơn vị', 'đơn phương', 'thủ tục hồ sơ')
    và nhãn gợi ý từ LLM để đảm bảo cả câu do AI tách lẫn câu người dùng tự sửa ở UI1 đều định tuyến đúng.
    """
    clean = normalize_vn_text(text, collapse_ws=True)
    if not clean:
        return INTENT_LAW

    # Bước 1: Kiểm tra tín hiệu gọi thẳng mẫu đơn / biểu mẫu (độ chính xác rất cao)
    if _FORM_EXPLICIT_RE.search(clean):
        return INTENT_FORM_TEMPLATE

    # Bước 2: Nếu câu bắt đầu trực tiếp bằng tên đơn/tờ khai/giấy xác nhận và KHÔNG phải câu hỏi quy định luật
    if _FORM_TITLE_HEAD_RE.search(clean) and not _LAW_RULE_QUESTION_RE.search(clean):
        return INTENT_FORM_TEMPLATE

    # Bước 3: Nếu LLM phân loại là 'form_template', chỉ chấp nhận khi câu có từ khóa mềm liên quan đơn/mẫu
    # và không phải câu hỏi thuần về quy định/điều kiện/mức hỗ trợ
    norm_llm = chuan_hoa_intent_label(llm_intent)
    if norm_llm == INTENT_FORM_TEMPLATE and _FORM_SOFT_SIGNAL_RE.search(clean):
        if not _LAW_RULE_QUESTION_RE.search(clean):
            return INTENT_FORM_TEMPLATE

    return INTENT_LAW
