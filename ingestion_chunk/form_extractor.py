"""Bộ phân loại & trích xuất nguyên vẹn Biểu mẫu / Mẫu đơn tách biệt hoàn toàn khỏi Chunk Luật.

Mục tiêu kiến trúc:
1. Đánh giá và phân loại các đoạn văn bản / tệp văn bản là **Biểu mẫu / Mẫu đơn để điền**
   (`form_template`) vs **Quy phạm pháp luật / Bảng quy định** (`law`).
2. Các Biểu mẫu / Mẫu đơn KHÔNG phục vụ mục đích tra cứu quy định pháp luật -> KHÔNG nạp vào
   collection luật `edu_law_bge_m3` (tránh nhiễu tìm kiếm luật và tránh bị cắt vụn theo trần token).
3. Mỗi mẫu đơn được trích xuất **NGUYÊN VẸN 100%** (từ tiêu đề mẫu đến hết phần ký tên/chú thích),
   lưu ra tệp độc lập trong `ingestion_chunk/output/extracted_forms/<chunk_id>.md`, ghi vào
   `ingestion_chunk/output/form_templates.jsonl` và nạp vào collection Qdrant riêng
   `edu_form_templates_bge_m3`.
4. Tên chunk (`form_title` / `law_clause_title`) là chính tên văn bản đơn đó; nội dung reference
   (`text`) là nguyên toàn bộ mẫu đơn đã trích xuất để khi người dùng tìm mẫu đơn sẽ hiển thị trọn
   vẹn ngay trong khung trích dẫn (`ReferenceDrawer`).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Any


# Bộ khóa chuẩn bắt buộc cho mỗi Form Template Chunk lưu vào collection `edu_form_templates_bge_m3`
FORM_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "chunk_id",
        "chunk_kind",
        "form_code",
        "form_title",
        "law_clause_title",
        "original_law_name",
        "form_summary",
        "text",
        "extracted_form_path",
        "public_source_path",
        "status",
        "issue_date",
        "source_url",
        "updated_at",
        "char_start",
        "content_sha256",
    }
)

# Các giá trị trạng thái hợp lệ cho biểu mẫu (đồng bộ vòng đời với văn bản ban hành)
FORM_VALID_STATUSES: frozenset[str] = frozenset({"active", "amended", "expired"})

# Biểu thức dò chấm điền khuyết (VD: "........", "……", "_____") đặc trưng của biểu mẫu điền tay
_DOT_BLANK_RE = re.compile(r"(?:\.{4,}|…{2,}|_{5,})")

# Biểu thức dò thẻ phân trang <!-- Trang N --> để bỏ qua khi phân tích tiêu đề (không làm hỏng text gốc)
_PAGE_COMMENT_RE = re.compile(r"<!--\s*Trang\s*\d+\s*-->")

# Biểu thức nhận diện dòng đánh dấu đầu 1 Phụ lục lớn (VD: "Phụ lục I", "Phụ lục II", "Phụ lục 1. Học bạ")
_ANNEX_HEADER_LINE_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*|\*{1,2})?(Phụ\s+lục|PHỤ\s+LỤC)\s+((?:[IVX]{1,5}|\d{1,2}))\b([^\n]*)$"
)

# Biểu thức nhận diện dòng mở đầu 1 Mẫu đơn / Biểu mẫu riêng lẻ (VD: "Mẫu số 01", "Mẫu 1A", "Mẫu 2C. ...", "Mẫu AI01a: ...")
_FORM_CODE_HEADER_LINE_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*|\*{1,2})?(Mẫu\s+số\s+\d{1,2}[A-Za-zđĐ]?|MẪU\s+SỐ\s+\d{1,2}[A-Za-zđĐ]?|"
    r"Mẫu\s+[A-Z]{1,4}\d{1,3}[A-Za-zđĐ]?|MẪU\s+[A-Z]{1,4}\d{1,3}[A-Za-zđĐ]?|"
    r"Mẫu\s+\d{1,2}[A-Za-zđĐ]?|MẪU\s+\d{1,2}[A-Za-zđĐ]?)\b([^\n]*)$"
)

# Biểu thức nhận diện dòng mở đầu phần chú thích cuối trang để không ghép lẫn vào biểu mẫu cuối cùng
_FOOTNOTES_HEADING_RE = re.compile(r"(?im)^[ \t]*#{1,6}[ \t]*Chú\s+thích\s+cuối\s+trang\b")

# Biểu thức nhận diện dòng ghi chú "(Mẫu ban hành kèm theo Thông tư/Nghị định ...)" cho biểu mẫu không đánh số Phụ lục
_UNHEADED_FORM_ANCHOR_RE = re.compile(r"(?i)\(\s*Mẫu\s+ban\s+hành\s+kèm\s+theo[^\)\n]{0,160}\)")

# Biểu thức loại trừ dòng nhắc tên Phụ lục/Mẫu trong câu văn xuôi (không phải tiêu đề bắt đầu mẫu)
_INLINE_REF_EXCLUDE_RE = re.compile(
    r"(?i)(?:ban\s+hành\s+kèm\s+theo|tại\s+phụ\s+lục|theo\s+mẫu|quy\s+định\s+tại|đính\s+kèm\s+thông\s+tư)"
)

# Biểu thức nhận diện dòng bảng mục lục biểu mẫu (hỗ trợ cả bảng 2 cột và bảng 3 cột có cột STT ở đầu)
_CATALOG_ROW_RE = re.compile(
    r"^\|\s*(?:\d{1,3}\s*\|\s*)?(Mẫu\s+(?:số\s+)?[A-Za-z0-9đĐ]{1,8}|Phụ\s+lục\s+[IVX0-9]{1,5})\s*\|\s*([^\|]+?)\s*\|"
)

# Biểu thức nhận diện Điều luật (để không phân loại nhầm Phụ lục chứa quy định Điều 1, Điều 2... thành mẫu đơn)
_ARTICLE_HEADING_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*|\*{1,2})?(?:Điều|ĐIỀU|Dieu)\s+\d+[a-zđ]?\s*[\.\:\-]"
)

# Tín hiệu tiêu đề thuộc nhóm đơn/biểu mẫu điền tay
_FORM_TITLE_KW_RE = re.compile(
    r"(?i)(?:đơn\s+(?:đề\s+nghị|xin|đăng\s+k[ýí]|khiếu\s+nại|tố\s+cáo|kiến\s+nghị)|"
    r"mẫu\s+đơn|biểu\s+mẫu|tờ\s+trình|tờ\s+khai|phiếu\s+(?:đánh\s+giá|đăng\s+k[ýí]|kê\s+khai|báo|nhận|thu|chi|xác\s+nhận)|"
    r"giấy\s+(?:xác\s+nhận|đề\s+nghị|chứng\s+nhận|đăng\s+k[ýí]|ủy\s+quyền|giới\s+thiệu|nghỉ)|"
    r"báo\s+cáo|đề\s+án|dự\s+toán\s+kinh\s+phí|thông\s+báo|quyết\s+định|văn\s+bản\s+đề\s+nghị|"
    r"học\s+bạ|sổ\s+theo\s+dõi|bảng\s+ghi\s+tổng\s+hợp|mẫu\s+công\s+khai|biên\s+bản|bản\s+cam\s+kết|sơ\s+yếu\s+lý\s+lịch|"
    r"danh\s+sách\s+(?:đề\s+nghị|học\s+sinh|sinh\s+viên|nhà\s+giáo|viên\s+chức))"
)

# Tín hiệu tiêu đề thuộc nhóm bảng quy định / danh mục luật thuần túy (KHÔNG phải mẫu đơn điền)
_NORMATIVE_ANNEX_KW_RE = re.compile(
    r"(?i)(?:lộ\s+trình\s+tuổi\s+nghỉ\s+hưu|danh\s+mục\s+địa\s+bàn\s+áp\s+dụng|"
    r"danh\s+mục\s+vùng,\s*địa\s+bàn|danh\s+mục\s+vị\s+trí\s+việc\s+làm|"
    r"khung\s+tiêu\s+chí\s+chung|bảng\s+lương|hệ\s+số\s+lương|danh\s+mục\s+nghề,\s*công\s+việc)"
)

# Các trường điền đặc trưng bên trong thân đơn / biểu mẫu
_FORM_FIELD_PATTERNS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("kinh_gui", re.compile(r"(?i)\bkính\s+gửi\s*:"), 3),
    ("ho_va_ten", re.compile(r"(?i)(?:họ\s+và\s+tên|tên\s+em\s+là|tôi\s+tên\s+là)\s*:"), 2),
    ("ngay_sinh", re.compile(r"(?i)ngày[,\s]+tháng[,\s]+năm\s+sinh\s*:"), 2),
    ("cccd", re.compile(r"(?i)(?:số\s+(?:cccd|cmnd|định\s+danh\s+cá\s+nhân)|căn\s+cước\s+công\s+dân)"), 2),
    ("ky_ten", re.compile(r"(?i)(?:ký\s*(?:tên)?\s*(?:và|,)\s*(?:ghi\s+rõ\s+họ\s+tên|đóng\s+dấu)|người\s+làm\s+đơn|người\s+đề\s+nghị|người\s+khai|quyền\s+hạn,\s*chức\s+vụ\s+của\s+người\s+ký)"), 3),
    ("noi_nhan", re.compile(r"(?i)\bnơi\s+nhận\s*:"), 2),
    ("ngay_thang_nam_dien", re.compile(r"(?i)ngày\s*[\.…_]{2,}\s*tháng\s*[\.…_]{2,}\s*năm\s*[\.…_]{2,}"), 3),
    ("quoc_hieu", re.compile(r"(?i)cộng\s+h[òoà]a\s+xã\s+hội\s+chủ\s+nghĩa\s+việt\s+nam"), 2),
    ("xac_nhan_co_quan", re.compile(r"(?i)(?:xác\s+nhận\s+của|ý\s+kiến\s+của\s+(?:cha\s+mẹ|thủ\s+trưởng|hiệu\s+trưởng|cơ\s+quan))"), 2),
)


def _chuan_hoa_slug_form(chuoi: str) -> str:
    """Đổi tên/mã mẫu sang slug ASCII an toàn cho chunk_id và tên tệp lưu trữ."""
    tam = str(chuoi or "").replace("đ", "d").replace("Đ", "d").lower()
    # Vòng lặp comprehension bỏ toàn bộ dấu tổ hợp Unicode (category Mn) sau khi phân tách NFD
    khong_dau = "".join(
        ch for ch in unicodedata.normalize("NFD", tam) if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"[^a-z0-9]+", "-", khong_dau).strip("-")


def _tinh_sha256_chuan(van_ban: str) -> str:
    """Tính mã băm SHA-256 (64 hex) đồng nhất với legal_chunker.tinh_sha256_van_ban."""
    nfc = unicodedata.normalize("NFC", str(van_ban or ""))
    sach = re.sub(r"\s+", " ", nfc).strip()
    return hashlib.sha256(sach.encode("utf-8")).hexdigest()


def _chuan_hoa_ma_mau_key(ma_mau: str) -> str:
    """Chuẩn hóa mã mẫu (VD: 'Mẫu số 01' <-> 'Mẫu số 1' <-> 'Mẫu AI01a') để khớp bảng mục lục."""
    slug = _chuan_hoa_slug_form(ma_mau)
    # Rút gọn số 0 đứng đầu trong phần số mẫu (mau-so-01 -> mau-so-1) để khớp cả 2 cách đánh số
    return re.sub(r"\b0+(\d)", r"\1", slug)


def _trich_bang_muc_luc_bieu_mau(annex_text: str) -> dict[str, str]:
    """Đọc bảng mục lục 'DANH MỤC BIỂU MẪU' ở đầu Phụ lục để ánh xạ mã mẫu -> tên mẫu chính thức."""
    bang: dict[str, str] = {}
    # Chỉ quét 120 dòng đầu của Phụ lục (nơi thường đặt bảng liệt kê các mẫu kèm theo)
    cac_dong = annex_text.splitlines()[:120]  # Cắt tối đa 120 dòng đầu để không bắt nhầm bảng trong thân mẫu
    for dong in cac_dong:
        s = dong.strip()
        if not s.startswith("|"):
            continue
        khop = _CATALOG_ROW_RE.match(s)
        if not khop:
            continue
        ma_tho = khop.group(1).strip()
        ten_tho = re.sub(r"<br\s*/?>", " ", khop.group(2), flags=re.IGNORECASE)
        ten_sach = re.sub(r"\s+", " ", ten_tho).strip(" *_|.:-")
        if not ten_sach or ten_sach.lower() in ("nội dung", "tên mẫu", "tên biểu mẫu", "ghi chú"):
            continue
        khoa = _chuan_hoa_ma_mau_key(ma_tho)
        if khoa and khoa not in bang:
            bang[khoa] = ten_sach
    return bang


def _don_sach_dong_tieu_de(dong: str) -> str:
    """Làm sạch ký hiệu Markdown (#, *, khoảng trắng không ngắt) trên 1 dòng tiêu đề."""
    sach = str(dong or "").replace("\u00a0", " ")
    sach = re.sub(r"^[ \t]*(?:#{1,6}[ \t]*|\*{1,2})", "", sach)
    sach = sach.rstrip("*").strip()
    return re.sub(r"\s+", " ", sach).strip()


def _trich_ten_tu_than_bieu_mau(section_text: str, heading_line: str) -> str:
    """Suy ra tên văn bản đơn từ dòng đầu biểu mẫu (ưu tiên tên in hoa ngay sau Quốc hiệu hoặc tiêu đề mẫu)."""
    # Bước 1: Nếu ngay trên dòng heading đã có tên mô tả rõ ràng (VD: "Mẫu số 01. Đơn đề nghị thuyên chuyển")
    head_clean = _don_sach_dong_tieu_de(heading_line)
    khop_sau_ma = re.match(
        r"^(?:Mẫu\s+số\s+\d{1,2}[a-zđ]?|Mẫu\s+[A-Za-z]{1,4}\d{1,3}[a-zđ]?|Mẫu\s+\d{1,2}[a-zđ]?|"
        r"Phụ\s+lục\s+(?:[IVX]{1,5}|\d{1,2}))\s*[\.\:\-–]\s*(.+)$",
        head_clean,
        flags=re.IGNORECASE,
    )
    if khop_sau_ma:
        ten_inline = khop_sau_ma.group(1).strip(" .:-–")
        # Loại bỏ ngoặc phụ chú quá dài chỉ ghi đối tượng nếu thiếu tên đơn
        if len(ten_inline) >= 6:
            return ten_inline

    # Bước 2: Quét 35 dòng đầu trong thân mẫu để tìm dòng tiêu đề đơn (ĐƠN ĐỀ NGHỊ..., TỜ TRÌNH..., GIẤY XÁC NHẬN...)
    text_no_comment = _PAGE_COMMENT_RE.sub("", section_text)
    cac_dong = [_don_sach_dong_tieu_de(d) for d in text_no_comment.splitlines()[:35]]  # Quét 35 dòng đầu mẫu
    bo_qua_re = re.compile(
        r"(?i)^(?:cộng\s+h[òoà]a\s+xã\s+hội|độc\s+lập\s*[-–]|số\s*:|kính\s+gửi|nơi\s+nhận|"
        r"\(kèm\s+theo|\(ban\s+hành|ngày\s+\d+|phụ\s+lục\b|mẫu\s+số\b|mẫu\s+[a-z]{1,4}\d|"
        r"tên\s+cơ\s+quan|chính\s+phủ|bộ\s+giáo\s+dục|_+|-+|=+|\|)"
    )

    ung_vien_in_hoa = ""
    ung_vien_thuong = ""
    for idx, dong in enumerate(cac_dong):
        if not dong or len(dong) < 4 or dong.startswith("|"):
            continue
        if bo_qua_re.match(dong):
            continue
        # Bỏ qua dòng đánh số mục nội dung ("1. ...", "4. Căn cứ lập: ...") hoặc dòng trường điền ("Chức vụ: ...")
        if re.match(r"^\d+[\.\)]\s+", dong) or re.match(r"^[^:]{2,30}:\s+\S", dong):
            continue
        # Bỏ dòng toàn dấu chấm/gạch hoặc ngoặc mô tả ngắn "(Dành cho...)"
        if re.fullmatch(r"[\.\…_\-\s\(\)\d]+", dong) or (dong.startswith("(") and dong.endswith(")")):
            continue
        # Ưu tiên dòng tiêu đề in hoa hoặc dòng khớp từ khóa tên biểu mẫu (ĐƠN ĐỀ NGHỊ, TỜ TRÌNH, PHIẾU ĐÁNH GIÁ...)
        if _FORM_TITLE_KW_RE.search(dong):
            ten_ghep = dong
            # Nếu dòng kế tiếp là vế phụ "Về việc..." hoặc phần nối in hoa ngắn thì nối vào cho đầy đủ nghĩa
            if idx + 1 < len(cac_dong):
                tiep = cac_dong[idx + 1]
                if tiep and not tiep.startswith("|") and not bo_qua_re.match(tiep):
                    if re.match(r"(?i)^(?:về\s+việc|của\s+|đối\s+với|dành\s+cho)", tiep) or (
                        tiep.isupper() and len(tiep) <= 90 and not _DOT_BLANK_RE.search(tiep)
                    ):
                        ten_ghep = f"{ten_ghep} {tiep}"
            # Làm sạch dấu chấm điền thừa ở cuối tiêu đề (VD: "Về việc đề nghị chuyển đổi....")
            ten_ghep = re.sub(r"[\.…_]{3,}", "", ten_ghep).strip(" .:-–")
            if len(ten_ghep) >= 5:
                if dong.isupper() or len(ten_ghep) <= 130:
                    return ten_ghep
                if not ung_vien_thuong:
                    ung_vien_thuong = ten_ghep
        # Lưu lại dòng tiêu đề in hoa đầu tiên làm dự phòng nếu không khớp từ khóa chuẩn
        if not ung_vien_in_hoa and dong.isupper() and 8 <= len(dong) <= 140 and not _DOT_BLANK_RE.search(dong):
            ung_vien_in_hoa = dong

    return ung_vien_in_hoa or ung_vien_thuong


def danh_gia_doan_la_bieu_mau(
    section_text: str,
    heading_line: str = "",
    catalog_title: str = "",
    la_file_doc_lap: bool = False,
) -> tuple[bool, int, list[str]]:
    """Đánh giá định lượng 1 đoạn/tệp có phải là Biểu mẫu / Mẫu đơn để điền hay là quy phạm pháp luật.

    Trả về `(la_bieu_mau, tong_diem, danh_sach_ly_do)`.
    """
    text_clean = _PAGE_COMMENT_RE.sub("", str(section_text or "")).strip()
    if len(text_clean) < 80:
        return (False, 0, ["qua_ngan"])

    head_clean = _don_sach_dong_tieu_de(heading_line)
    # Cú pháp [:700] chỉ lấy phần đầu mẫu để kiểm tra tên tiêu đề/nhãn phân loại
    dau_doan = f"{head_clean}\n{catalog_title}\n{text_clean[:700]}"

    # Đếm các dấu hiệu điền khuyết và cấu trúc điều luật
    so_cham_dien = len(_DOT_BLANK_RE.findall(text_clean))
    so_dieu_luat = len(_ARTICLE_HEADING_RE.findall(text_clean))
    la_tieu_de_mau = bool(
        head_clean and _FORM_CODE_HEADER_LINE_RE.match(head_clean) and not _INLINE_REF_EXCLUDE_RE.search(head_clean)
    )
    co_placeholder_vuong = bool(re.search(r"\[(?:TÊN\s+CƠ\s+QUAN|SỐ|NGÀY|HỌ\s+VÀ\s+TÊN|ĐỊA\s+CHỈ)", text_clean, re.IGNORECASE))

    # Bộ lọc loại trừ 1: Đoạn KHÔNG mở đầu bằng "Mẫu ..." nhưng có >= 2 Điều luật rõ ràng và không có chỗ điền
    if not la_tieu_de_mau and not co_placeholder_vuong and so_dieu_luat >= 2 and so_cham_dien < 5:
        return (False, -10, ["chua_nhieu_dieu_luat"])

    # Bộ lọc loại trừ 2: Bảng mục lục liệt kê danh sách mẫu (không chứa thân mẫu để điền)
    if re.search(r"(?i)danh\s+mục\s+biểu\s+mẫu", dau_doan) and so_cham_dien < 2:
        if not re.search(r"(?i)kính\s+gửi|người\s+làm\s+đơn|ký\s+tên", text_clean):
            return (False, -8, ["muc_luc_bieu_mau"])

    diem = 0
    ly_do: list[str] = []

    # Điểm cho các tín hiệu trường điền bên trong thân đơn
    co_truong_dien_manh = co_placeholder_vuong
    if co_placeholder_vuong:
        diem += 3
        ly_do.append("placeholder_dien_khuyet")
    for ten_tin_hieu, regex, trong_so in _FORM_FIELD_PATTERNS:
        if regex.search(text_clean):
            diem += trong_so
            ly_do.append(ten_tin_hieu)
            if ten_tin_hieu in ("kinh_gui", "ky_ten", "ho_va_ten", "ngay_thang_nam_dien"):
                co_truong_dien_manh = True

    # Bộ lọc loại trừ 3: Bảng quy định/danh mục pháp luật (Lộ trình tuổi nghỉ hưu, Danh mục địa bàn, Vị trí việc làm...)
    if _NORMATIVE_ANNEX_KW_RE.search(dau_doan) and not co_truong_dien_manh and so_cham_dien < 3:
        return (False, -6, ["phu_luc_quy_dinh_luat"])

    # Điểm cho tiêu đề mở đầu bằng "Mẫu số ..." / "Mẫu AI..."
    if la_tieu_de_mau:
        diem += 4
        ly_do.append("tieu_de_mau_so")

    # Điểm cho từ khóa tên biểu mẫu ở tiêu đề hoặc mục lục
    if _FORM_TITLE_KW_RE.search(f"{head_clean} {catalog_title}") or _FORM_TITLE_KW_RE.search(text_clean[:500]):
        diem += 3
        ly_do.append("tu_khoa_ten_don")

    # Điểm cho mật độ chỗ điền khuyết (.... / …… / _____)
    if so_cham_dien >= 10:
        diem += 4
        ly_do.append(f"nhieu_cho_dien({so_cham_dien})")
    elif so_cham_dien >= 3:
        diem += 3
        ly_do.append(f"co_cho_dien({so_cham_dien})")
    elif so_cham_dien >= 1:
        diem += 1
        ly_do.append(f"it_cho_dien({so_cham_dien})")

    # Nếu là file tải lên độc lập không có Điều luật: yêu cầu chặt hơn một chút (>= 6) để tránh nhầm công văn/nghị quyết ngắn
    nguong = 6 if la_file_doc_lap else 5
    return (diem >= nguong, diem, ly_do)


def _chuan_hoa_ten_hien_thi_form(form_code: str, raw_title: str) -> str:
    """Ghép gọn mã mẫu + tên đơn thành tên chunk chuẩn dễ đọc và dễ tra cứu."""
    ma = re.sub(r"\s+", " ", str(form_code or "")).strip(" .:-–")
    ten = re.sub(r"\s+", " ", str(raw_title or "")).strip(" .:-–")

    # Chuyển tiêu đề TOÀN CHỮ HOA dài sang dạng viết hoa chữ đầu câu tự nhiên hơn nếu cần
    if ten and ten.isupper() and len(ten) > 12:
        ten = ten[0].upper() + ten[1:].lower()  # Giữ nguyên chữ cái đầu in hoa, phần sau viết thường dễ đọc

    if ma and ten:
        # Tránh lặp lại mã mẫu nếu tên đã chứa sẵn mã mẫu ở đầu
        if ten.lower().startswith(ma.lower()):
            return ten
        return f"{ma} — {ten}"
    return ten or ma or "Biểu mẫu không tiêu đề"


def _tao_tom_tat_form(form_title: str, original_law_name: str) -> str:
    """Sinh mô tả ngắn gọn mục đích biểu mẫu phục vụ tìm kiếm vector & hiển thị duyệt."""
    if original_law_name:
        return f"Biểu mẫu/mẫu đơn '{form_title}' ban hành kèm theo {original_law_name}."
    return f"Biểu mẫu/mẫu đơn '{form_title}'."


def tao_chuoi_dau_vao_vector_form(form_chunk: dict[str, Any]) -> str:
    """Tạo chuỗi đầu vào sạch để nhúng Dense BGE-M3 & Sparse BM25 cho biểu mẫu (loại bỏ dấu chấm dài gây nhiễu)."""
    form_title = str(form_chunk.get("form_title") or form_chunk.get("law_clause_title") or "").strip()
    form_code = str(form_chunk.get("form_code") or "").strip()
    original_law_name = str(form_chunk.get("original_law_name") or "").strip()
    form_summary = str(form_chunk.get("form_summary") or "").strip()
    raw_text = str(form_chunk.get("text") or "")

    # Xóa comment phân trang và rút gọn hàng loạt dấu chấm/gạch điền khuyết để BGE-M3 tập trung vào ngữ nghĩa mẫu đơn
    sach = _PAGE_COMMENT_RE.sub(" ", raw_text)
    sach = re.sub(r"[\.…_]{3,}", " ", sach)
    sach = re.sub(r"\|", " ", sach)
    sach = re.sub(r"\s+", " ", sach).strip()
    # Cú pháp [:1800] giữ tối đa 1.800 ký tự thân mẫu sạch để không vượt trần token của BGE-M3
    noi_dung_ngan = sach[:1800]

    cac_phan = [f"Biểu mẫu đơn: {form_title}"]
    if form_code and form_code.lower() not in form_title.lower():
        cac_phan.append(f"Mã mẫu: {form_code}")
    if original_law_name:
        cac_phan.append(f"Văn bản ban hành: {original_law_name}")
    if form_summary:
        cac_phan.append(f"Mục đích: {form_summary}")
    if noi_dung_ngan:
        cac_phan.append(f"Nội dung biểu mẫu: {noi_dung_ngan}")
    return "\n".join(cac_phan)


def tao_form_chunk_payload(
    *,
    doc_slug: str,
    form_code: str,
    form_title: str,
    text: str,
    original_law_name: str,
    public_source_path: str,
    issue_date: str,
    source_url: str,
    updated_at: str,
    char_start: int,
    status: str = "active",
    form_summary: str = "",
    extracted_dir_rel: str = "ingestion_chunk/output/extracted_forms",
    used_ids: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Đóng gói chuẩn 16 field cho 1 Form Template Chunk (tên chunk là tên đơn, text là toàn văn đơn)."""
    ten_chuan = _chuan_hoa_ten_hien_thi_form(form_code, form_title)
    # Sinh slug ưu tiên từ mã mẫu + một phần tên đơn cho dễ nhận diện khi tra cứu
    slug_ma = _chuan_hoa_slug_form(form_code)[:24]  # Cắt tối đa 24 ký tự cho slug mã mẫu
    slug_ten = _chuan_hoa_slug_form(form_title)[:36]  # Cắt tối đa 36 ký tự cho slug tên mẫu
    if slug_ma and slug_ten and not slug_ten.startswith(slug_ma):
        hau_to = f"{slug_ma}-{slug_ten}"[:52].strip("-")  # Giới hạn tổng hậu tố 52 ký tự
    else:
        hau_to = (slug_ma or slug_ten or "bieu-mau")[:52].strip("-")

    id_co_ban = f"{doc_slug}-form-{hau_to}"
    if used_ids is not None:
        if id_co_ban in used_ids:
            used_ids[id_co_ban] += 1
            chunk_id = f"{id_co_ban}-v{used_ids[id_co_ban]}"
        else:
            used_ids[id_co_ban] = 1
            chunk_id = id_co_ban
    else:
        chunk_id = id_co_ban

    tom_tat = str(form_summary or "").strip() or _tao_tom_tat_form(ten_chuan, original_law_name)
    duong_dan_file_don = f"{extracted_dir_rel.rstrip('/')}/{chunk_id}.md"

    return {
        "chunk_id": chunk_id,
        "chunk_kind": "form_template",
        "form_code": str(form_code or "").strip(),
        "form_title": ten_chuan,
        "law_clause_title": ten_chuan,
        "original_law_name": str(original_law_name or "").strip(),
        "form_summary": tom_tat,
        "text": str(text or "").strip(),
        "extracted_form_path": duong_dan_file_don,
        "public_source_path": str(public_source_path or "").strip(),
        "status": status if status in FORM_VALID_STATUSES else "active",
        "issue_date": str(issue_date or "").strip(),
        "source_url": str(source_url or "").strip(),
        "updated_at": str(updated_at or "").strip(),
        "char_start": max(0, int(char_start)),
        "content_sha256": _tinh_sha256_chuan(text),
    }


def _tim_moc_chia_trong_phu_luc(annex_text: str) -> list[dict[str, Any]]:
    """Tìm các mốc ranh giới của từng Phụ lục và từng Mẫu đơn bên trong đoạn Phụ lục."""
    cac_moc: list[dict[str, Any]] = []
    con_tro = 0

    for dong in annex_text.splitlines(keepends=True):
        s = dong.strip()
        if s and not s.startswith("|") and len(s) <= 220 and not _INLINE_REF_EXCLUDE_RE.search(s):
            khop_mau = _FORM_CODE_HEADER_LINE_RE.match(s)
            if khop_mau:
                cac_moc.append(
                    {
                        "kind": "form_marker",
                        "pos": con_tro,
                        "code": re.sub(r"\s+", " ", khop_mau.group(1)).strip(),
                        "line": s,
                    }
                )
            else:
                khop_pl = _ANNEX_HEADER_LINE_RE.match(s)
                if khop_pl:
                    cac_moc.append(
                        {
                            "kind": "annex_marker",
                            "pos": con_tro,
                            "code": f"Phụ lục {khop_pl.group(2).strip()}",
                            "line": s,
                        }
                    )
        con_tro += len(dong)

    return cac_moc


def _trich_ten_mau_khong_tieu_de(seg_text: str, thu_tu: int) -> str:
    """Trích tên hiển thị gọn và rõ nghĩa cho biểu mẫu không có dòng 'Phụ lục / Mẫu số' (VD: Học bạ, Sổ theo dõi)."""
    # Cú pháp [:1400] lấy trang bìa & đoạn mở đầu; ưu tiên phần TRƯỚC "HƯỚNG DẪN SỬ DỤNG" để không đọc nhầm cấp học khác
    dau = re.sub(r"\s+", " ", seg_text[:1400])
    khop_hd = re.search(r"(?i)HƯỚNG\s+DẪN\s+SỬ\s+DỤNG", dau)
    bia = dau[: khop_hd.start()] if khop_hd and khop_hd.start() >= 40 else dau[:500]
    # Nhận diện cấp học từ trang bìa (ưu tiên THPT/THCS theo đúng tiêu đề bìa)
    cap_hoc = ""
    if re.search(r"(?i)trung\s+học\s+phổ\s+thông|\bTHPT\b", bia):
        cap_hoc = "Trung học phổ thông"
    elif re.search(r"(?i)trung\s+học\s+cơ\s+sở|\bTHCS\b", bia):
        cap_hoc = "Trung học cơ sở"
    elif re.search(r"(?i)tiểu\s+học", bia):
        cap_hoc = "Tiểu học"

    if re.search(r"(?i)sổ\s+theo\s+dõi\s+và\s+đánh\s+giá\s+học\s+sinh", bia):
        pham_vi = ""
        if re.search(r"(?i)họ\s+tên\s+giáo\s+viên|của\s+giáo\s+viên", dau):
            pham_vi = " (của giáo viên)"
        elif re.search(r"(?i)theo\s+lớp\s+học|\bLỚP\s*[\.\…_]{2,}", dau):
            pham_vi = " (theo lớp học)"
        cap_txt = f" cấp {cap_hoc}" if cap_hoc else ""
        return f"Sổ theo dõi và đánh giá học sinh{cap_txt}{pham_vi}"

    if re.search(r"(?i)học\s+bạ", bia):
        cap_txt = f" {cap_hoc}" if cap_hoc else ""
        return f"Học bạ{cap_txt}"

    ten_tu_than = _trich_ten_tu_than_bieu_mau(seg_text, "")
    return ten_tu_than or f"Biểu mẫu kèm theo số {thu_tu:02d}"


def _tim_moc_mau_khong_tieu_de(annex_text: str) -> list[dict[str, Any]]:
    """Tìm ranh giới nhiều biểu mẫu nối tiếp khi OCR không có dòng 'Phụ lục'/'Mẫu số' (dựa vào dòng 'Mẫu ban hành kèm theo...')."""
    anchors = list(_UNHEADED_FORM_ANCHOR_RE.finditer(annex_text))
    if not anchors:
        return []

    # Gộp các mốc cách nhau < 900 ký tự (bìa ngoài + bìa lót của cùng 1 quyển Học bạ / Sổ theo dõi)
    nhom_moc: list[int] = []
    for khop in anchors:
        vi_tri = khop.start()
        if not nhom_moc or (vi_tri - nhom_moc[-1]) >= 900:
            nhom_moc.append(vi_tri)

    cac_moc: list[dict[str, Any]] = []
    for idx, anchor_pos in enumerate(nhom_moc):
        if idx == 0:
            start_pos = 0
        else:
            # Lùi tối đa 420 ký tự để bắt đúng đầu trang bìa (ngay sau dấu phân đoạn bảng/chữ ký trước đó)
            vung_lui_start = max(cac_moc[-1]["pos"] + 500, anchor_pos - 420)
            vung_lui = annex_text[vung_lui_start:anchor_pos]
            # Ưu tiên bắt ngay sau kết thúc bảng Markdown "| ... |\n\n" hoặc dòng trống gần đầu khung bìa nhất
            khop_sau_bang = list(re.finditer(r"\|\s*\n\s*\n+", vung_lui))
            if khop_sau_bang:
                start_pos = vung_lui_start + khop_sau_bang[-1].end()
            else:
                khop_bia = re.search(r"(?m)^\s*(?:TRƯỜNG\s+|SỞ\s+GIÁO\s+DỤC|ỦY\s+BAN\s+NHÂN\s+DÂN|CỘNG\s+HÒA\s+XÃ\s+HỘI)", vung_lui)
                if khop_bia:
                    start_pos = vung_lui_start + khop_bia.start()
                else:
                    khop_trong = list(re.finditer(r"\n\s*\n+", vung_lui))
                    start_pos = vung_lui_start + (khop_trong[0].end() if khop_trong else 0)

        cac_moc.append(
            {
                "kind": "unheaded_form_marker",
                "pos": start_pos,
                "code": f"Mẫu {idx + 1:02d}",
                "line": "",
            }
        )
    return cac_moc


def tach_bieu_mau_va_phu_luc_luat(
    body: str,
    vi_tri_phu_luc: int,
    *,
    doc_slug: str,
    original_law_name: str,
    public_source_path: str,
    issue_date: str,
    source_url: str,
    updated_at: str,
    used_form_ids: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[int, int, str]]]:
    """Tách đoạn Phụ lục của 1 văn bản luật thành:

    1. `form_chunks`: danh sách các Biểu mẫu / Mẫu đơn đã trích xuất NGUYÊN VẸN (không cắt vụn).
    2. `law_annex_spans`: danh sách `(abs_start, abs_end, label)` các phần Phụ lục quy định/bảng số liệu
       KHÔNG phải mẫu đơn để giữ lại cho kho luật `edu_law_bge_m3`.
    """
    if vi_tri_phu_luc >= len(body):
        return ([], [])

    annex_raw = body[vi_tri_phu_luc:]  # Lấy toàn bộ phần Phụ lục từ vi_tri_phu_luc đến hết văn bản
    # Cắt bỏ phần Chú thích cuối trang (Footnotes) nếu xuất hiện ở cuối đoạn Phụ lục để không dính vào mẫu cuối
    khop_fn = _FOOTNOTES_HEADING_RE.search(annex_raw)
    annex_text = annex_raw[: khop_fn.start()] if khop_fn else annex_raw
    bang_ten_mau = _trich_bang_muc_luc_bieu_mau(annex_text)
    cac_moc = _tim_moc_chia_trong_phu_luc(annex_text)

    if used_form_ids is None:
        used_form_ids = {}

    form_chunks: list[dict[str, Any]] = []
    law_annex_spans: list[tuple[int, int, str]] = []

    # Trường hợp 1: Không có mốc "Phụ lục / Mẫu số" -> thử dò chuỗi biểu mẫu không tiêu đề (VD: Học bạ, Sổ theo dõi)
    if not cac_moc:
        moc_khong_td = _tim_moc_mau_khong_tieu_de(annex_text)
        if moc_khong_td:
            for idx, moc in enumerate(moc_khong_td):
                seg_start = moc["pos"]
                seg_end = moc_khong_td[idx + 1]["pos"] if idx + 1 < len(moc_khong_td) else len(annex_text)
                seg_raw = annex_text[seg_start:seg_end]
                seg_stripped = seg_raw.strip()
                if len(seg_stripped) < 120:
                    continue
                leading_ws = len(seg_raw) - len(seg_raw.lstrip())
                abs_start = vi_tri_phu_luc + seg_start + leading_ws
                ten_don = _trich_ten_mau_khong_tieu_de(seg_stripped, idx + 1)
                la_form, _, _ = danh_gia_doan_la_bieu_mau(
                    section_text=seg_stripped,
                    heading_line=ten_don,
                    catalog_title=ten_don,
                    la_file_doc_lap=False,
                )
                if la_form:
                    form_chunks.append(
                        tao_form_chunk_payload(
                            doc_slug=doc_slug,
                            form_code=moc["code"],
                            form_title=ten_don,
                            text=seg_stripped,
                            original_law_name=original_law_name,
                            public_source_path=public_source_path,
                            issue_date=issue_date,
                            source_url=source_url,
                            updated_at=updated_at,
                            char_start=abs_start,
                            used_ids=used_form_ids,
                        )
                    )
                else:
                    law_annex_spans.append((abs_start, vi_tri_phu_luc + seg_end, moc["code"]))
            return (form_chunks, law_annex_spans)

        la_form, _, _ = danh_gia_doan_la_bieu_mau(annex_text, heading_line="Phụ lục")
        if la_form:
            ten_don = _trich_ten_tu_than_bieu_mau(annex_text, "Phụ lục") or "Biểu mẫu kèm theo"
            form_chunks.append(
                tao_form_chunk_payload(
                    doc_slug=doc_slug,
                    form_code="Phụ lục",
                    form_title=ten_don,
                    text=annex_text.strip(),
                    original_law_name=original_law_name,
                    public_source_path=public_source_path,
                    issue_date=issue_date,
                    source_url=source_url,
                    updated_at=updated_at,
                    char_start=vi_tri_phu_luc + (len(annex_text) - len(annex_text.lstrip())),
                    used_ids=used_form_ids,
                )
            )
        else:
            law_annex_spans.append((vi_tri_phu_luc, vi_tri_phu_luc + len(annex_text), "Phụ lục"))
        return (form_chunks, law_annex_spans)

    # Trường hợp 2: Có các mốc Phụ lục / Mẫu đơn -> xử lý phần đầu trước mốc đầu tiên (nếu không phải mục lục biểu mẫu)
    dau_tien_pos = cac_moc[0]["pos"]
    if dau_tien_pos > 120:
        phan_mo_dau = annex_text[:dau_tien_pos].strip()  # Đoạn mở đầu Phụ lục trước mốc đầu tiên
        # Bỏ qua nếu đoạn mở đầu chỉ là bảng mục lục danh sách biểu mẫu hoặc tiêu đề "(Kèm theo Nghị định...)"
        la_muc_luc = bool(bang_ten_mau) or bool(re.search(r"(?i)danh\s+mục\s+biểu\s+mẫu|tên\s+mẫu", phan_mo_dau))
        if not la_muc_luc and len(phan_mo_dau) >= 220:
            law_annex_spans.append((vi_tri_phu_luc, vi_tri_phu_luc + dau_tien_pos, "Phụ lục"))

    current_annex_code = ""
    for idx, moc in enumerate(cac_moc):
        seg_start = moc["pos"]
        seg_end = cac_moc[idx + 1]["pos"] if idx + 1 < len(cac_moc) else len(annex_text)
        seg_raw = annex_text[seg_start:seg_end]  # Lát cắt trọn vẹn đoạn ứng với mốc hiện tại
        seg_stripped = seg_raw.strip()
        if not seg_stripped:
            continue

        # Tính chính xác vị trí char_start tuyệt đối trên body gốc
        leading_ws = len(seg_raw) - len(seg_raw.lstrip())
        abs_start = vi_tri_phu_luc + seg_start + leading_ws
        abs_end = vi_tri_phu_luc + seg_end

        if moc["kind"] == "annex_marker":
            current_annex_code = moc["code"]
            # Nếu ngay sau mốc Phụ lục này là một mốc "Mẫu số ..." và bản thân đoạn mở đầu ngắn/chỉ là mục lục ->
            # đây là tiêu đề khung bao ngoài (container) của nhóm biểu mẫu, bỏ qua để không tạo chunk rác
            moc_ke = cac_moc[idx + 1] if idx + 1 < len(cac_moc) else None
            if moc_ke is not None and moc_ke["kind"] == "form_marker":
                co_dieu = len(_ARTICLE_HEADING_RE.findall(seg_stripped)) >= 1
                muc_luc_con = _trich_bang_muc_luc_bieu_mau(seg_stripped)
                la_khung_bao = (
                    not co_dieu
                    and (
                        len(seg_stripped) < 900
                        or len(muc_luc_con) >= 2
                        or bool(re.search(r"(?i)mẫu\s+văn\s+bản|danh\s+mục\s+biểu\s+mẫu|tên\s+mẫu", seg_stripped))
                    )
                )
                if la_khung_bao:
                    # Cập nhật thêm bảng mục lục nếu Phụ lục chứa bảng liệt kê mẫu riêng (VD: Phụ lục IX)
                    bang_ten_mau.update(muc_luc_con)
                    continue

        # Tra tên mẫu chính thức từ bảng mục lục đầu Phụ lục (nếu có)
        ma_key = _chuan_hoa_ma_mau_key(moc["code"])
        ten_tu_muc_luc = bang_ten_mau.get(ma_key, "")

        # Đánh giá đoạn hiện tại là Biểu mẫu (form_template) hay Phụ lục quy định luật (law)
        la_form, _, _ = danh_gia_doan_la_bieu_mau(
            section_text=seg_stripped,
            heading_line=moc["line"],
            catalog_title=ten_tu_muc_luc,
            la_file_doc_lap=False,
        )

        if la_form:
            ten_tu_than = _trich_ten_tu_than_bieu_mau(seg_stripped, moc["line"])
            # Ưu tiên tên từ bảng mục lục nếu tên đó rõ và đủ dài; ngược lại lấy tên trích từ dòng heading/thân mẫu
            ten_don_chuan = ten_tu_muc_luc if len(ten_tu_muc_luc) >= 6 else (ten_tu_than or moc["code"])
            ma_hien_thi = moc["code"]
            # Nếu cùng 1 văn bản có nhiều Phụ lục (VD: Phụ lục I & Phụ lục II đều có Mẫu số 01) -> giữ ngữ cảnh Phụ lục khi cần
            if moc["kind"] == "form_marker" and current_annex_code and f"{doc_slug}-form-{_chuan_hoa_slug_form(ma_hien_thi)}" in used_form_ids:
                ma_hien_thi = f"{current_annex_code} - {moc['code']}"

            form_chunks.append(
                tao_form_chunk_payload(
                    doc_slug=doc_slug,
                    form_code=ma_hien_thi,
                    form_title=ten_don_chuan,
                    text=seg_stripped,
                    original_law_name=original_law_name,
                    public_source_path=public_source_path,
                    issue_date=issue_date,
                    source_url=source_url,
                    updated_at=updated_at,
                    char_start=abs_start,
                    used_ids=used_form_ids,
                )
            )
        else:
            law_annex_spans.append((abs_start, abs_end, moc["code"]))

    return (form_chunks, law_annex_spans)


def kiem_tra_file_bieu_mau_doc_lap(
    body: str,
    *,
    doc_slug: str,
    so_hieu: str,
    ten_van_ban: str,
    original_law_name: str,
    public_source_path: str,
    issue_date: str,
    source_url: str,
    updated_at: str,
) -> list[dict[str, Any]]:
    """Đánh giá toàn bộ 1 tệp không có cấu trúc Điều luật xem có phải tệp Biểu mẫu / Mẫu đơn độc lập hay không.

    Nếu đúng là tệp biểu mẫu (1 đơn hoặc nhiều mẫu đơn trong cùng tệp), trích xuất NGUYÊN VẸN từng mẫu.
    Nếu không phải biểu mẫu, trả về `[]` để giữ nguyên cho luồng tách luật bình thường.
    """
    body_clean = str(body or "").strip()
    if len(body_clean) < 80:
        return []

    # Nếu trong tệp có nhiều mốc Mẫu số -> thử tách từng mẫu như 1 phụ lục mẫu đơn hoàn chỉnh
    cac_moc = _tim_moc_chia_trong_phu_luc(body_clean)
    form_markers = [m for m in cac_moc if m["kind"] == "form_marker"]  # List comprehension lọc các mốc Mẫu số
    if len(form_markers) >= 2:
        forms, _ = tach_bieu_mau_va_phu_luc_luat(
            body=body,
            vi_tri_phu_luc=0,
            doc_slug=doc_slug,
            original_law_name=original_law_name,
            public_source_path=public_source_path,
            issue_date=issue_date,
            source_url=source_url,
            updated_at=updated_at,
        )
        if forms:
            return forms

    # Kiểm tra toàn tệp như 1 biểu mẫu đơn lẻ
    la_form, _, _ = danh_gia_doan_la_bieu_mau(
        section_text=body_clean,
        heading_line=ten_van_ban,
        catalog_title=ten_van_ban,
        la_file_doc_lap=True,
    )
    if not la_form:
        return []

    ten_tu_than = _trich_ten_tu_than_bieu_mau(body_clean, ten_van_ban)
    ten_hien_thi = ten_van_ban.strip() if len(ten_van_ban.strip()) >= 6 and _FORM_TITLE_KW_RE.search(ten_van_ban) else (ten_tu_than or ten_van_ban or so_hieu)
    ma_mau = ""
    khop_ma = _FORM_CODE_HEADER_LINE_RE.search(body_clean[:400])  # Quét 400 ký tự đầu để lấy mã mẫu nếu có
    if khop_ma:
        ma_mau = re.sub(r"\s+", " ", khop_ma.group(1)).strip()

    leading_ws = len(body) - len(body.lstrip())
    return [
        tao_form_chunk_payload(
            doc_slug=doc_slug,
            form_code=ma_mau,
            form_title=ten_hien_thi,
            text=body_clean,
            original_law_name=original_law_name,
            public_source_path=public_source_path,
            issue_date=issue_date,
            source_url=source_url,
            updated_at=updated_at,
            char_start=leading_ws,
        )
    ]


def luu_cac_file_bieu_mau_doc_lap(
    form_chunks: list[dict[str, Any]],
    thu_muc_goc_du_an: Path,
    xoa_file_cu: bool = False,
) -> list[str]:
    """Xuất từng biểu mẫu đã trích xuất thành 1 tệp .md độc lập (dùng cho lưu trữ & đối chiếu reference)."""
    if not form_chunks and not xoa_file_cu:
        return []

    thu_muc_xuat = thu_muc_goc_du_an / "ingestion_chunk" / "output" / "extracted_forms"
    thu_muc_xuat.mkdir(parents=True, exist_ok=True)

    # Khi chạy lại toàn bộ kho (initial ingest), dọn sạch tệp biểu mẫu cũ trước khi ghi lại
    if xoa_file_cu:
        for tep_cu in thu_muc_xuat.glob("*.md"):
            tep_cu.unlink(missing_ok=True)

    da_ghi: list[str] = []
    for form in form_chunks:
        rel_path = str(form.get("extracted_form_path") or f"ingestion_chunk/output/extracted_forms/{form['chunk_id']}.md")
        tep_dich = thu_muc_goc_du_an / rel_path
        tep_dich.parent.mkdir(parents=True, exist_ok=True)

        # Ghi tệp biểu mẫu độc lập gồm phần đầu nhận diện tên đơn + toàn văn mẫu đơn nguyên vẹn
        noi_dung_tep = (
            f"<!-- form_chunk_id: {form['chunk_id']} -->\n"
            f"<!-- original_law_name: {form['original_law_name']} -->\n"
            f"<!-- status: {form['status']} -->\n\n"
            f"{form['text']}\n"
        )
        tep_dich.write_text(noi_dung_tep, encoding="utf-8")
        da_ghi.append(rel_path)

    return da_ghi


def kiem_tra_hop_dong_form_chunks(form_chunks: list[dict[str, Any]]) -> list[str]:
    """Kiểm định tính toàn vẹn schema 16 field cho toàn bộ danh sách Form Template Chunks."""
    cac_loi: list[str] = []
    da_thay_id: set[str] = set()

    for form in form_chunks:
        if not isinstance(form, dict):
            cac_loi.append(f"Form chunk sai kiểu dữ liệu: {type(form).__name__}.")
            continue
        cid = str(form.get("chunk_id") or "<thiếu chunk_id>")
        cac_khoa = set(form.keys())
        if cac_khoa != FORM_REQUIRED_KEYS:
            thua = sorted(cac_khoa - FORM_REQUIRED_KEYS)
            thieu = sorted(FORM_REQUIRED_KEYS - cac_khoa)
            cac_loi.append(f"Form '{cid}' sai hợp đồng 16 field (thừa={thua}, thiếu={thieu}).")
            continue
        if form["chunk_kind"] != "form_template":
            cac_loi.append(f"Form '{cid}' phải có chunk_kind='form_template'.")
        if form["status"] not in FORM_VALID_STATUSES:
            cac_loi.append(f"Form '{cid}' có status không hợp lệ: {form['status']!r}.")
        if not str(form["form_title"] or "").strip():
            cac_loi.append(f"Form '{cid}' thiếu form_title.")
        if not str(form["text"] or "").strip():
            cac_loi.append(f"Form '{cid}' có nội dung text rỗng.")
        if len(str(form["content_sha256"] or "")) != 64:
            cac_loi.append(f"Form '{cid}' có content_sha256 không đủ 64 hex.")
        if cid in da_thay_id:
            cac_loi.append(f"Trùng lặp form chunk_id: '{cid}'.")
        da_thay_id.add(cid)

    return cac_loi
