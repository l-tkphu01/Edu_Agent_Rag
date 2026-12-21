"""Bộ tách văn bản Luật Giáo dục theo chiến lược Hierarchical Parent + Semantic Chunk.

Tuân thủ tuyệt đối hợp đồng Metadata chốt trong 2_3_taskOrchestrator_hybridRetrieve.spec.md:
- Parent Chunk: ĐÚNG 13 field (KHÔNG có parent_chunk_id).
- Semantic Chunk: ĐÚNG 5 field (chỉ Semantic Chunk mới có parent_chunk_id).
- Tuyệt đối KHÔNG thêm field dư vào payload Qdrant.
- Giữ nguyên 100% nguyên văn đoạn luật trong `text` sao cho:
  body_chuan[char_start : char_start + len(text)] == text.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import unicodedata
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import requests
import yaml


# Múi giờ Việt Nam (UTC+7) dùng cho trường updated_at
VN_TZ = timezone(timedelta(hours=7))

# Bộ khóa bắt buộc chính xác 13 field của Parent Chunk (cấm thêm/bớt)
PARENT_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "chunk_id",
        "text",
        "public_source_path",
        "law_clause_title",
        "original_law_name",
        "status",
        "issue_date",
        "source_url",
        "updated_at",
        "law_references",
        "replaced_by_chunk_id",
        "char_start",
        "content_sha256",
    }
)

# Bộ khóa bắt buộc chính xác 5 field của Semantic Chunk (cấm thêm/bớt)
SEMANTIC_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "chunk_id",
        "parent_chunk_id",
        "text",
        "status",
        "content_sha256",
    }
)

# Các giá trị hợp lệ của trường status
VALID_STATUSES: frozenset[str] = frozenset({"active", "amended", "expired"})

# Biểu thức chính quy bắt tiêu đề Điều (hỗ trợ cả bản UTF-8 chuẩn, plain text không có ###, và bản OCR "Dieu")
_ARTICLE_LINE_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*|\*{1,2})?(?:Điều|ĐIỀU|Dieu|DIEU)[ \t]+(\d+[a-zđA-ZĐ]?)[ \t]*([\.\:\-])?([^\n]*)$"
)

# Biểu thức bắt Điều bị dính chung dòng sau tên Chương trong bản OCR
# Hỗ trợ cả trường hợp lỗi chính tả OCR như "Chtrung I ... Dieu 1." và thiếu số La Mã như "Chuang QUY DINH CHUNG Dieu 1."
_INLINE_OCR_ARTICLE_RE = re.compile(
    r"(?m)^[ \t]*(?:Ch[a-zưươăâêôơ]{2,6}g|CH[UƯ][OƠ]NG)\b[^\n]*?[ \t]+((?:Điều|Dieu)[ \t]+(\d+[a-zđ]?)[ \t]*[\.\:\-][^\n]*)$"
)

# Biểu thức bắt Khoản đánh số ở đầu dòng (hỗ trợ cả số chú thích VBHN như "1.79 ", "4a.81 ")
_KHOAN_LINE_RE = re.compile(r"(?m)^[ \t]*(\d{1,2}[a-zđ]?)\.(?:\d{1,3})?[ \t]+(?=[A-ZÀ-Ỹa-zđ0-9“\"\(])")

# Biểu thức bắt Khoản có số chú thích VBHN bị nối chung dòng sau tiêu đề/câu trước (VD: "...sinh hoạt 1.79 Nhà nước...")
_INLINE_VBHN_KHOAN_RE = re.compile(
    r"(?<=[\.\;\:\)a-zà-ỹ])[ \t]+(\d{1,2}[a-zđ]?)\.(\d{1,3})[ \t]+(?=[A-ZÀ-Ỹ])"
)

# Biểu thức bắt Điểm đánh chữ cái ở đầu dòng (hỗ trợ cả số chú thích VBHN như "a)12 ", "đ) ")
_DIEM_LINE_RE = re.compile(r"(?m)^[ \t]*([a-zđ])\)(?:\d{1,3})?[ \t]+")

# Biểu thức bắt đầu mục Phụ lục / Biểu mẫu lớn ở cấp tiêu đề riêng
_ANNEX_LINE_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*|\*{1,2})?(?:PHỤ LỤC|Phụ lục|BẢNG\s+PHỤ\s+LỤC|MẪU\s+SỐ|Mẫu\s+số)\b[^\n]*$"
)

# Biểu thức nhận diện dòng mở đầu khối chữ ký kết thúc văn bản quy phạm (dùng dò biểu mẫu đính liền không tiêu đề Phụ lục)
_SIGNATURE_BLOCK_LINE_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*|\*{1,2})?"
    r"(?:KT\.\s*BỘ\s+TRƯỞNG|TM\.\s*CHÍNH\s+PHỦ|BỘ\s+TRƯỞNG|THỦ\s+TƯỚNG|Q\.\s*BỘ\s+TRƯỞNG|CHỦ\s+TỊCH\s+QUỐC\s+HỘI)\b[^\n]*$"
)

# Tín hiệu chỗ điền khuyết và mở đầu biểu mẫu để tách chính xác biểu mẫu bám liền sau chữ ký cuối Điều luật
_TRAILING_FORM_DOTS_RE = re.compile(r"(?:\.{4,}|…{2,}|_{5,})")
_TRAILING_FORM_START_RE = re.compile(
    r"(?i)(?:\.{4,}|…{2,}|_{5,}|^\s*(?:TRƯỜNG\s+|SỞ\s+GIÁO\s+DỤC|CỘNG\s+HÒA\s+XÃ\s+HỘI|HỌC\s+BẠ\b|SỔ\s+THEO\s+DÕI\b|ĐƠN\s+(?:XIN|ĐỀ\s+NGHỊ|ĐĂNG\s+K[ÝÍ])|MẪU\s+))"
)
_TRAILING_FORM_PROOF_RE = re.compile(
    r"(?i)(?:mẫu\s+ban\s+hành\s+kèm\s+theo|học\s+bạ|sổ\s+theo\s+dõi\s+và\s+đánh\s+giá|kính\s+gửi\s*:|"
    r"(?:cộng\s+hòa\s+xã\s+hội\s+chủ\s+nghĩa\s+việt\s+nam[\s\S]{0,120}độc\s+lập))"
)

# Biểu thức nhận diện Điều đã bị bãi bỏ trong Văn bản hợp nhất (VD: "### Điều 18.14 (được bãi bỏ)")
_REPEALED_ARTICLE_RE = re.compile(r"(được\s+bãi\s+bỏ|bị\s+bãi\s+bỏ|^\s*bãi\s+bỏ\.?\s*$)", re.IGNORECASE)

# Biểu thức trích xuất số hiệu văn bản luật Việt Nam (VD: 43/2019/QH14, 81/2021/NĐ-CP, 72/VBHN-VPQH)
_LAW_CODE_RE = re.compile(
    r"\b(\d{1,3}/(?:\d{4}/)?(?:QH\d{1,2}|NĐ-CP|ND-CP|NQ-CP|NQ-QH\d{1,2}|NQ-UBTVQH\d{1,2}|TT-[A-ZĐ]{2,10}|TTLT-[A-ZĐ\-]{3,15}|QĐ-TTg|QD-TTg|VBHN-[A-ZĐ\-]{2,12}))\b"
)

# Biểu thức tách câu tiếng Việt (bảo vệ số Khoản, viết tắt TP., TS., Điều X., tránh tách nhầm "4.")
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\b\d)(?<!\b\d\d)(?<!Điều\s\d)(?<!TP)(?<!TS)(?<!ThS)(?<=[\.\;\!\?])\s+(?=[A-ZÀ-Ỹa-zđ0-9])"
)

# Biểu thức xóa thẻ bình luận trang <!-- Trang N --> khi chuẩn bị câu cho Semantic Chunk
_PAGE_COMMENT_RE = re.compile(r"<!--\s*Trang\s*\d+\s*-->")


def tao_uuid5_tu_chunk_id(chunk_id: str) -> str:
    """Sinh Qdrant Point ID tất định dạng UUIDv5 từ chunk_id để Node 3 tra cứu O(1)."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, chunk_id))


def tinh_sha256_van_ban(van_ban: str) -> str:
    """Tính mã băm SHA-256 (64 ký tự hex) sau khi chuẩn hóa Unicode NFC và khoảng trắng để chống trùng nội dung."""
    # Toán tử 'or ""' tránh None trước khi chuẩn hóa Unicode NFC (bảo đảm NFD và NFC cho cùng 1 mã băm)
    van_ban_nfc = unicodedata.normalize("NFC", str(van_ban or ""))
    # Gộp nhiều khoảng trắng liên tiếp thành 1 dấu cách trước khi băm
    van_ban_chuan = re.sub(r"\s+", " ", van_ban_nfc).strip()
    return hashlib.sha256(van_ban_chuan.encode("utf-8")).hexdigest()


def chuan_hoa_slug(chuoi: str) -> str:
    """Chuyển số hiệu hoặc nhãn tiếng Việt thành slug ASCII an toàn cho chunk_id."""
    # Đổi chữ đ/Đ trước khi bỏ dấu Unicode (vì NFD không tách được chữ đ)
    chuoi_tam = chuoi.replace("đ", "d").replace("Đ", "d").lower()
    # Tách dấu Unicode (NFD) rồi bỏ toàn bộ ký tự dấu (Mn)
    khong_dau = "".join(
        ky_tu
        for ky_tu in unicodedata.normalize("NFD", chuoi_tam)
        if unicodedata.category(ky_tu) != "Mn"
    )
    # Thay mọi cụm ký tự không phải chữ/số bằng dấu gạch ngang "-"
    slug = re.sub(r"[^a-z0-9]+", "-", khong_dau).strip("-")
    return slug


def chuyen_ngay_vn_sang_iso(ngay_chuoi: str) -> str:
    """Đổi định dạng ngày DD/MM/YYYY từ frontmatter sang chuẩn ISO YYYY-MM-DD."""
    chuoi_sach = str(ngay_chuoi or "").strip()
    # Nếu đã ở dạng YYYY-MM-DD thì giữ nguyên
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", chuoi_sach):
        return chuoi_sach

    # Khớp định dạng DD/MM/YYYY phổ biến trong kho tài liệu
    khop = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", chuoi_sach)
    if khop:
        ngay = int(khop.group(1))
        thang = int(khop.group(2))
        nam = int(khop.group(3))
        # Format :04d và :02d để điền đủ số 0 ở đầu (VD: 2019-06-14)
        return f"{nam:04d}-{thang:02d}-{ngay:02d}"

    raise ValueError(f"Không thể chuyển ngày ban hành sang ISO YYYY-MM-DD: {ngay_chuoi!r}")


def trich_xuat_frontmatter_va_noi_dung(tep_md: Path) -> tuple[dict[str, Any], str]:
    """Đọc tệp Markdown, tách YAML frontmatter và chuẩn hóa phần thân văn bản."""
    # Đọc thô rồi chuẩn hóa dấu xuống dòng và ký tự khoảng trắng không ngắt (\u00a0)
    raw_text = tep_md.read_text(encoding="utf-8", errors="replace")
    raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")

    # Khớp khối frontmatter --- ... --- ở đầu tệp
    khop_fm = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw_text, re.DOTALL)
    if not khop_fm:
        raise ValueError(f"Tệp Markdown thiếu YAML frontmatter: {tep_md}")

    frontmatter = yaml.safe_load(khop_fm.group(1))
    if not isinstance(frontmatter, dict):
        raise ValueError(f"YAML frontmatter không hợp lệ trong tệp: {tep_md}")

    # Cú pháp [khop_fm.end():] cắt lấy toàn bộ phần thân văn bản ngay sau frontmatter
    body = raw_text[khop_fm.end() :]
    return frontmatter, body


def doc_url_du_phong_tu_nguon_dan(tep_nguon_dan: Path) -> dict[str, str]:
    """Đọc tệp NGUON_DAN.md để lấy link đối chiếu dự phòng theo số hiệu văn bản."""
    if not tep_nguon_dan.exists():
        return {}

    noi_dung = tep_nguon_dan.read_text(encoding="utf-8", errors="replace")
    ban_do_url: dict[str, str] = {}
    so_hieu_hien_tai = ""

    # Duyệt từng dòng của NGUON_DAN.md để ghép tiêu đề "### <so_hieu> – ..." với URL bên dưới
    for dong in noi_dung.splitlines():
        khop_tieu_de = re.match(r"^###\s+([^\s–]+)\s+[–-]", dong.strip())
        if khop_tieu_de:
            so_hieu_hien_tai = khop_tieu_de.group(1).strip()
            continue

        if not so_hieu_hien_tai:
            continue

        # Ưu tiên lấy URL trang web gốc (vanban.chinhphu.vn hoặc congbao.chinhphu.vn), sau đó mới lấy link File
        if "http://" in dong or "https://" in dong:
            khop_url = re.search(r"(https?://\S+)", dong)
            if khop_url:
                url_tim_thay = khop_url.group(1).rstrip(").,;]`")
                # Nếu chưa lưu URL nào hoặc tìm thấy trang vanban.chinhphu.vn thì ưu tiên cập nhật
                if so_hieu_hien_tai not in ban_do_url or "vanban.chinhphu.vn" in url_tim_thay:
                    ban_do_url[so_hieu_hien_tai] = url_tim_thay

    return ban_do_url


def dinh_dang_ten_luat_goc(so_hieu: str, ten_van_ban: str) -> str:
    """Ghép tên gốc văn bản luật kèm số hiệu theo chuẩn hiển thị dễ tra cứu."""
    so_sach = str(so_hieu or "").strip()
    ten_sach = re.sub(r"\s+", " ", str(ten_van_ban or "")).strip()

    # Nếu tên văn bản đã chứa sẵn số hiệu thì không lặp lại nữa
    if so_sach and so_sach.lower() in ten_sach.lower():
        return ten_sach
    if so_sach:
        return f"{ten_sach} ({so_sach})"
    return ten_sach


def trich_xuat_tham_chieu_luat(van_ban: str, so_hieu_ban_than: str) -> list[str]:
    """Trích danh sách mã số hiệu văn bản pháp luật được viện dẫn trong đoạn văn bản."""
    ket_qua: list[str] = []
    da_thay: set[str] = set()
    so_ban_than_thuong = so_hieu_ban_than.strip().lower()

    # Duyệt lần lượt tất cả các mã luật xuất hiện trong đoạn văn bản
    for khop in _LAW_CODE_RE.finditer(van_ban):
        ma_luat = khop.group(1).strip()
        ma_thuong = ma_luat.lower()
        # Bỏ qua nếu trùng chính văn bản hiện tại hoặc đã ghi nhận rồi
        if ma_thuong == so_ban_than_thuong or ma_thuong in da_thay:
            continue
        da_thay.add(ma_thuong)
        ket_qua.append(ma_luat)

    return ket_qua


def tinh_ty_le_tieng_viet_co_dau(van_ban: str) -> float:
    """Ước lượng tỷ lệ chữ cái có dấu tiếng Việt để phát hiện sớm tệp OCR thiếu dấu."""
    cac_chu_cai = re.findall(r"[A-Za-zÀ-ỹ]", van_ban)
    if not cac_chu_cai:
        return 0.0
    cac_chu_co_dau = re.findall(r"[À-ỹ]", van_ban)
    return len(cac_chu_co_dau) / len(cac_chu_cai)


def tim_ranh_gioi_dieu_trong_than(body: str) -> tuple[list[dict[str, Any]], int, set[str]]:
    """Tìm ranh giới tất cả các Điều chính, vị trí bắt đầu Phụ lục (nếu có) và tập Điều bị bãi bỏ."""
    danh_sach_dieu: list[dict[str, Any]] = []
    vi_tri_da_ghi: set[int] = set()

    # Xác định ranh giới Phụ lục lớn ở cuối văn bản (hỗ trợ cả văn bản dài >= 2 Điều lẫn văn bản ngắn 1 Điều + Phụ lục mẫu đơn)
    vi_tri_cat_phu_luc = len(body)
    for khop_pl in _ANNEX_LINE_RE.finditer(body):
        dong_pl = khop_pl.group(0).strip()
        if len(dong_pl) > 140:
            continue
        so_dieu_truoc = len(_ARTICLE_LINE_RE.findall(body[: khop_pl.start()]))
        if khop_pl.start() > int(len(body) * 0.2) and so_dieu_truoc >= 2:
            vi_tri_cat_phu_luc = khop_pl.start()
            break
        # Trường hợp văn bản ngắn (1 Điều chính + Phụ lục/Mẫu đơn ở cuối, không còn Điều nào phía sau)
        if so_dieu_truoc >= 1 and len(dong_pl) <= 100:
            so_dieu_sau = len(_ARTICLE_LINE_RE.findall(body[khop_pl.end() :]))
            la_dong_dan_chieu = bool(
                re.search(r"(?i)ban\s+hành\s+kèm\s+theo|quy\s+định\s+tại|theo\s+mẫu|tại\s+phụ\s+lục", dong_pl)
            )
            if so_dieu_sau == 0 and not la_dong_dan_chieu:
                vi_tri_cat_phu_luc = khop_pl.start()
                break

    # Dự phòng cho văn bản OCR ghép liền biểu mẫu ngay sau chữ ký cuối Điều cuối mà KHÔNG có dòng "Phụ lục"
    # (VD: Thông tư 22/2021/TT-BGDĐT ghép Học bạ & Sổ theo dõi THCS/THPT ngay sau tên người ký ở Điều 22)
    if vi_tri_cat_phu_luc == len(body):
        cac_dieu_tho = list(_ARTICLE_LINE_RE.finditer(body))
        if cac_dieu_tho:
            vi_tri_dieu_cuoi = cac_dieu_tho[-1].start()
            duoi_van_ban = body[vi_tri_dieu_cuoi:]
            khop_ky = _SIGNATURE_BLOCK_LINE_RE.search(duoi_van_ban)
            if khop_ky:
                # Duyệt từng dòng sau tiêu đề chức danh ký, bỏ qua chức danh/tên người ký & khối Nơi nhận ngắn
                con_tro_abs = vi_tri_dieu_cuoi + khop_ky.end()
                phan_sau_ky = body[con_tro_abs:]
                so_dong_ky = 0
                vi_tri_bat_dau_form: int | None = None
                offset = 0
                for dong in phan_sau_ky.splitlines(keepends=True):
                    dong_sach = dong.strip()
                    if not dong_sach:
                        offset += len(dong)
                        continue
                    # Gặp dòng bắt đầu biểu mẫu rõ ràng (có chấm điền hoặc đầu bìa trường/Học bạ/Cộng hòa...)
                    if _TRAILING_FORM_START_RE.search(dong_sach):
                        vi_tri_bat_dau_form = con_tro_abs + offset
                        break
                    so_dong_ky += 1
                    offset += len(dong)
                    # Khối chữ ký + Nơi nhận thông thường không dài quá 18 dòng không rỗng
                    if so_dong_ky > 18:
                        break

                if vi_tri_bat_dau_form is not None:
                    doan_sau_form = body[vi_tri_bat_dau_form:]
                    so_cham = len(_TRAILING_FORM_DOTS_RE.findall(doan_sau_form))
                    if len(doan_sau_form.strip()) >= 400 and so_cham >= 6 and _TRAILING_FORM_PROOF_RE.search(doan_sau_form):
                        vi_tri_cat_phu_luc = vi_tri_bat_dau_form

    # Chỉ quét Điều luật trong phần thân chính trước Phụ lục (tránh lấy nhầm "Điều 1..." trong mẫu quyết định Phụ lục)
    # Cú pháp [:vi_tri_cat_phu_luc] cắt lấy phần văn bản chính từ đầu đến trước Phụ lục
    than_chinh = body[:vi_tri_cat_phu_luc]

    # Bước 1: Quét tất cả các dòng bắt đầu trực tiếp bằng Điều / ### Điều / Dieu
    for khop in _ARTICLE_LINE_RE.finditer(than_chinh):
        so_dieu = khop.group(1).strip()
        phan_sau_so = khop.group(3).strip()
        # Bỏ qua các dòng mẫu biểu chứa nhiều dấu chấm điền khuyết kiểu "Điều 1............."
        if "......" in phan_sau_so:
            continue
        dau_phan_cach = khop.group(2)
        if dau_phan_cach is None and len(phan_sau_so) > 0:
            dong_day_du = khop.group(0).lstrip()
            if not dong_day_du.startswith("#") and not re.match(r"^[A-ZÀ-Ỹ]", phan_sau_so):
                continue

        bat_dau = khop.start()
        if bat_dau not in vi_tri_da_ghi:
            vi_tri_da_ghi.add(bat_dau)
            danh_sach_dieu.append(
                {
                    "start": bat_dau,
                    "article_no": so_dieu,
                    "heading_line": khop.group(0).strip(),
                }
            )

    # Bước 2: Bổ sung các Điều bị dính chung dòng với Chương trong 5 tệp OCR (VD: "Chuang I ... Dieu 1.")
    for khop in _INLINE_OCR_ARTICLE_RE.finditer(than_chinh):
        bat_dau_dieu = khop.start(1)
        so_dieu = khop.group(2).strip()
        if bat_dau_dieu not in vi_tri_da_ghi:
            vi_tri_da_ghi.add(bat_dau_dieu)
            danh_sach_dieu.append(
                {
                    "start": bat_dau_dieu,
                    "article_no": so_dieu,
                    "heading_line": khop.group(1).strip(),
                }
            )

    # Sắp xếp toàn bộ ranh giới Điều theo thứ tự tăng dần của vị trí ký tự (start)
    # lambda muc: muc["start"] lấy khóa "start" làm tiêu chí sắp xếp
    danh_sach_dieu.sort(key=lambda muc: muc["start"])

    # Lọc các Điều bị bãi bỏ (VD: "### Điều 18.14 (được bãi bỏ)") và mục lục rỗng (< 25 ký tự)
    ket_qua_loc: list[dict[str, Any]] = []
    dieu_bi_bai_bo: set[str] = set()
    for chi_so, muc in enumerate(danh_sach_dieu):
        if chi_so + 1 < len(danh_sach_dieu):
            ket_thuc = danh_sach_dieu[chi_so + 1]["start"]
        else:
            ket_thuc = vi_tri_cat_phu_luc

        # Cú pháp [bat_dau:ket_thuc] cắt lấy đoạn văn bản của Điều hiện tại
        doan_dieu = than_chinh[muc["start"] : ket_thuc].strip()
        # Nếu là thông báo bãi bỏ ngắn gọn trong VBHN -> ghi nhận vào tập dieu_bi_bai_bo
        if len(doan_dieu) <= 120 and _REPEALED_ARTICLE_RE.search(doan_dieu):
            dieu_bi_bai_bo.add(muc["article_no"].lower())
            continue
        if len(doan_dieu) < 25:
            continue
        ket_qua_loc.append(muc)

    return ket_qua_loc, vi_tri_cat_phu_luc, dieu_bi_bai_bo


def tim_cac_khoan_trong_dieu(body: str, dieu_start: int, dieu_end: int) -> list[tuple[int, str]]:
    """Tìm vị trí bắt đầu và số hiệu Khoản trong 1 Điều (hỗ trợ cả Khoản VBHN nối dòng như 1.79, 4a.81)."""
    cac_ung_vien: list[tuple[int, str]] = []
    vi_tri_da_co: set[int] = set()

    # Quét các Khoản ở đầu dòng
    for khop in _KHOAN_LINE_RE.finditer(body, dieu_start, dieu_end):
        vi_tri = khop.start()
        so_khoan = khop.group(1)
        if vi_tri not in vi_tri_da_co:
            vi_tri_da_co.add(vi_tri)
            cac_ung_vien.append((vi_tri, so_khoan))

    # Quét các Khoản VBHN có chú thích gắn liền bị nối trên cùng dòng (VD: "...học phí 1.79 Nhà nước...")
    for khop in _INLINE_VBHN_KHOAN_RE.finditer(body, dieu_start, dieu_end):
        vi_tri = khop.start(1)
        so_khoan = khop.group(1)
        if vi_tri not in vi_tri_da_co:
            vi_tri_da_co.add(vi_tri)
            cac_ung_vien.append((vi_tri, so_khoan))

    # Sắp xếp tăng dần theo vị trí ký tự (lambda x: x[0] lấy tọa độ start)
    cac_ung_vien.sort(key=lambda x: x[0])

    # Lọc tuần tự hợp lý: chỉ giữ Khoản hợp lệ (VD: 1, 2, 3, 4, 4a, 5...) tránh bắt nhầm số chú thích cuối trang (79, 80, 81)
    ket_qua: list[tuple[int, str]] = []
    so_nguyen_truoc = 0
    for vi_tri, so_khoan in cac_ung_vien:
        # Tách phần số nguyên ở đầu nhãn Khoản (VD: "4a" -> 4)
        khop_so = re.match(r"(\d+)", so_khoan)
        if not khop_so:
            continue
        gia_tri_so = int(khop_so.group(1))
        # Chấp nhận nếu là Khoản đầu (1 hoặc 2) hoặc tiếp nối gần với Khoản trước đó (cho phép cùng số như 4 -> 4a hoặc nhảy tối đa +2)
        if so_nguyen_truoc == 0:
            if gia_tri_so <= 2:
                ket_qua.append((vi_tri, so_khoan))
                so_nguyen_truoc = gia_tri_so
        else:
            if so_nguyen_truoc <= gia_tri_so <= so_nguyen_truoc + 2:
                ket_qua.append((vi_tri, so_khoan))
                so_nguyen_truoc = gia_tri_so

    return ket_qua


def cat_khoang_trang_giu_char_start(body: str, bat_dau: int, ket_thuc: int) -> tuple[str, int]:
    """Cắt đoạn body[bat_dau:ket_thuc], xóa khoảng trắng 2 đầu nhưng vẫn trả đúng char_start trong body."""
    # Đẩy bat_dau sang phải qua mọi khoảng trắng/xuống dòng mở đầu
    while bat_dau < ket_thuc and body[bat_dau].isspace():
        bat_dau += 1
    # Kéo ket_thuc sang trái qua mọi khoảng trắng/xuống dòng cuối đoạn
    while ket_thuc > bat_dau and body[ket_thuc - 1].isspace():
        ket_thuc -= 1

    # Cú pháp [bat_dau:ket_thuc] lấy đúng nguyên văn đoạn luật khớp 100% vị trí trong body
    doan_van = body[bat_dau:ket_thuc]
    return doan_van, bat_dau


def chia_doan_dai_theo_cua_so(
    body: str,
    bat_dau: int,
    ket_thuc: int,
    max_chars: int,
) -> list[tuple[str, int]]:
    """Chia một đoạn quá dài (không có Điểm/Khoản) theo ranh giới dòng/đoạn, bảo toàn chính xác char_start."""
    ket_qua: list[tuple[str, int]] = []
    con_tro = bat_dau

    # Lặp cho đến khi xử lý hết phạm vi [bat_dau, ket_thuc)
    while con_tro < ket_thuc:
        # Bỏ qua khoảng trắng đầu cửa sổ để char_start luôn trỏ đúng ký tự chữ đầu tiên
        while con_tro < ket_thuc and body[con_tro].isspace():
            con_tro += 1
        if con_tro >= ket_thuc:
            break

        # Nếu phần còn lại đã nằm gọn trong giới hạn max_chars thì lấy hết
        if ket_thuc - con_tro <= max_chars:
            van_ban, vi_tri = cat_khoang_trang_giu_char_start(body, con_tro, ket_thuc)
            if van_ban:
                ket_qua.append((van_ban, vi_tri))
            break

        diem_cat_toi_da = con_tro + max_chars
        # Ưu tiên cắt tại ranh giới đoạn trống ("\n\n") gần diem_cat_toi_da nhất
        diem_cat = body.rfind("\n\n", con_tro + int(max_chars * 0.4), diem_cat_toi_da)
        # Nếu không có đoạn trống thì cắt tại dấu xuống dòng đơn ("\n")
        if diem_cat == -1:
            diem_cat = body.rfind("\n", con_tro + int(max_chars * 0.4), diem_cat_toi_da)
        # Nếu vẫn không có thì cắt tại dấu cách gần nhất để không xé đôi từ tiếng Việt
        if diem_cat == -1:
            diem_cat = body.rfind(" ", con_tro + int(max_chars * 0.4), diem_cat_toi_da)
        # Trường hợp cực hiếm (chuỗi liền không dấu cách) thì cắt cứng tại diem_cat_toi_da
        if diem_cat == -1 or diem_cat <= con_tro:
            diem_cat = diem_cat_toi_da

        van_ban, vi_tri = cat_khoang_trang_giu_char_start(body, con_tro, diem_cat)
        if van_ban:
            ket_qua.append((van_ban, vi_tri))
        con_tro = diem_cat

    return ket_qua


def uoc_luong_token_bge_m3(van_ban: str) -> int:
    """Ước lượng số token BAAI/bge-m3 đã hiệu chuẩn thực tế cho văn xuôi VN, bảng Markdown và OCR.

    Hệ số hiệu chuẩn đo sống trên OpenRouter baai/bge-m3:
    - Văn xuôi tiếng Việt sạch: ~3.50 ký tự / token
    - Văn bản OCR mất dấu:      ~2.85 ký tự / token
    - Bảng Markdown nhiều "|":  ~1.67 ký tự / token
    """
    if not van_ban:
        return 0
    # Xóa thẻ trang & nén chấm điền khuyết khi ước lượng để phản ánh đúng vector_input thật
    sach = _PAGE_COMMENT_RE.sub(" ", van_ban)
    sach = re.sub(r"\.{5,}", "...", sach)
    sach = re.sub(r"…{3,}", "...", sach).strip()
    if not sach:
        return 0

    la_bang = "|" in sach and sach.count("|") >= 6
    if la_bang:
        return max(1, int(math.ceil(len(sach) / 1.67)))
    if len(sach) > 60 and tinh_ty_le_tieng_viet_co_dau(sach) < 0.05:
        return max(1, int(math.ceil(len(sach) / 2.85)))
    return max(1, int(math.ceil(len(sach) / 3.50)))


def quy_doi_token_sang_ky_tu(van_ban_mau: str, max_tokens: int) -> int:
    """Quy đổi ngân sách token bge-m3 sang số ký tự tối đa phù hợp loại nội dung (bảng/OCR/văn xuôi)."""
    la_bang = "|" in van_ban_mau and van_ban_mau.count("|") >= 6
    if la_bang:
        return max(250, int(max_tokens * 1.65))
    if len(van_ban_mau) > 60 and tinh_ty_le_tieng_viet_co_dau(van_ban_mau) < 0.05:
        return max(300, int(max_tokens * 2.80))
    return max(350, int(max_tokens * 3.45))


def chia_doan_theo_ngan_sach_token(
    body: str,
    bat_dau: int,
    ket_thuc: int,
    max_tokens: int,
) -> list[tuple[str, int]]:
    """Chia đoạn dài theo ngân sách token bge-m3 (tự co giãn theo bảng/OCR/văn xuôi), giữ nguyên char_start."""
    doan_mau = body[bat_dau:ket_thuc]
    max_chars_uoc_luong = quy_doi_token_sang_ky_tu(doan_mau, max_tokens)
    cac_doan = chia_doan_dai_theo_cua_so(body, bat_dau, ket_thuc, max_chars_uoc_luong)

    # Kiểm tra lại từng đoạn nhỏ (phòng trường hợp 1 đoạn con có bảng dày hơn mặt bằng chung)
    ket_qua: list[tuple[str, int]] = []
    for van_ban, vi_tri in cac_doan:
        if uoc_luong_token_bge_m3(van_ban) <= max_tokens:
            ket_qua.append((van_ban, vi_tri))
        else:
            # Chia tiếp với mức ký tự chặt hơn dựa trên chính đoạn con đó
            gioi_han_chat = quy_doi_token_sang_ky_tu(van_ban, max_tokens)
            cac_doan_nho = chia_doan_dai_theo_cua_so(
                body, vi_tri, vi_tri + len(van_ban), min(gioi_han_chat, max(300, len(van_ban) // 2))
            )
            ket_qua.extend(cac_doan_nho)
    return ket_qua


def tach_parent_cho_mot_dieu(
    body: str,
    dieu_start: int,
    dieu_end: int,
    so_dieu: str,
    cau_hinh_chunk: dict[str, Any],
) -> list[dict[str, Any]]:
    """Tách 1 Điều theo chiến lược Cách B (phân cấp 4 trường hợp dựa trên ngưỡng TOKEN bge-m3).

    - Trường hợp 1: Điều bình thường (<= max_parent_tokens, ~95% số Điều) -> Parent = Nguyên 1 Điều.
    - Trường hợp 2: Điều quá dài (> max_parent_tokens) & có Khoản -> Fallback tách theo Khoản / Điểm.
    - Trường hợp 3: Điều quá dài không có cấu trúc Khoản -> Fallback tách theo Điểm hoặc cửa sổ token.
    """
    max_parent_tokens = int(cau_hinh_chunk.get("max_parent_tokens", 1200))

    doan_dieu, vi_tri_dieu = cat_khoang_trang_giu_char_start(body, dieu_start, dieu_end)
    if not doan_dieu:
        return []

    # TRƯỜNG HỢP 1 (ƯU TIÊN): Điều có độ dài <= max_parent_tokens (~1.200 tok ≈ 4.000 ký tự) -> GIỮ NGUYÊN 1 ĐIỀU!
    if uoc_luong_token_bge_m3(doan_dieu) <= max_parent_tokens:
        return [
            {
                "text": doan_dieu,
                "char_start": vi_tri_dieu,
                "law_clause_title": f"Điều {so_dieu}",
                "id_suffix": f"d{so_dieu}",
                "struct_key": (so_dieu.lower(), None, None),
            }
        ]

    # Tìm tất cả các Khoản đánh số (1., 2., 1.79, 4a.81...) bên trong Điều quá dài này
    cac_khop_khoan = tim_cac_khoan_trong_dieu(body, dieu_start, dieu_end)

    # TRƯỜNG HỢP 3: Điều quá dài nhưng không có >= 2 Khoản rõ ràng -> thử tách theo Điểm hoặc cửa sổ token
    if len(cac_khop_khoan) < 2:
        cac_khop_diem_dieu = list(_DIEM_LINE_RE.finditer(body, dieu_start, dieu_end))
        if len(cac_khop_diem_dieu) >= 2:
            ket_qua_diem: list[dict[str, Any]] = []
            # Giữ phần dẫn nhập Điều trước Điểm a) nếu có nội dung đáng kể
            mo_dau_d, pos_d = cat_khoang_trang_giu_char_start(body, dieu_start, cac_khop_diem_dieu[0].start())
            if len(mo_dau_d) >= 80:
                for stt_m, (vb_m, vt_m) in enumerate(
                    chia_doan_theo_ngan_sach_token(body, dieu_start, cac_khop_diem_dieu[0].start(), max_parent_tokens),
                    start=1,
                ):
                    hau_to = f" (Phần {stt_m})" if stt_m > 1 else ""
                    ket_qua_diem.append(
                        {
                            "text": vb_m,
                            "char_start": vt_m,
                            "law_clause_title": f"Điều {so_dieu} - Mở đầu{hau_to}",
                            "id_suffix": f"d{so_dieu}-intro" + (f"-p{stt_m}" if stt_m > 1 else ""),
                            "struct_key": (so_dieu.lower(), "intro", f"p{stt_m}" if stt_m > 1 else None),
                        }
                    )

            for idx_d, khop_d in enumerate(cac_khop_diem_dieu):
                ky_hieu = khop_d.group(1)
                p_start = khop_d.start()
                p_end = cac_khop_diem_dieu[idx_d + 1].start() if idx_d + 1 < len(cac_khop_diem_dieu) else dieu_end
                d_slug = chuan_hoa_slug(ky_hieu)
                cac_phan_d = chia_doan_theo_ngan_sach_token(body, p_start, p_end, max_parent_tokens)
                for stt_p, (vb_p, vt_p) in enumerate(cac_phan_d, start=1):
                    co_nhieu = len(cac_phan_d) > 1
                    ket_qua_diem.append(
                        {
                            "text": vb_p,
                            "char_start": vt_p,
                            "law_clause_title": f"Điều {so_dieu} - Điểm {ky_hieu}" + (f" (Phần {stt_p})" if co_nhieu else ""),
                            "id_suffix": f"d{so_dieu}-diem-{d_slug}" + (f"-p{stt_p}" if co_nhieu else ""),
                            "struct_key": (so_dieu.lower(), None, f"{d_slug}-p{stt_p}" if co_nhieu else d_slug),
                        }
                    )
            return ket_qua_diem

        # Không có Điểm -> chia theo cửa sổ ngân sách token
        cac_phan = chia_doan_theo_ngan_sach_token(body, dieu_start, dieu_end, max_parent_tokens)
        ds_phan: list[dict[str, Any]] = []
        for stt, (van_ban, vi_tri) in enumerate(cac_phan, start=1):
            ds_phan.append(
                {
                    "text": van_ban,
                    "char_start": vi_tri,
                    "law_clause_title": f"Điều {so_dieu} (Phần {stt})",
                    "id_suffix": f"d{so_dieu}-p{stt}",
                    "struct_key": (so_dieu.lower(), None, f"part{stt}"),
                }
            )
        return ds_phan

    # TRƯỜNG HỢP 2 (FALLBACK CHO ĐIỀU SIÊU DÀI > 1.200 TOKENS): Tách thành từng Parent Chunk theo Khoản / Điểm
    ket_qua: list[dict[str, Any]] = []

    # Phần mở đầu trước Khoản 1 (nếu có nội dung đáng kể >= 180 ký tự)
    khoan_dau_start = cac_khop_khoan[0][0]
    mo_dau_text, mo_dau_pos = cat_khoang_trang_giu_char_start(body, dieu_start, khoan_dau_start)
    if len(mo_dau_text) >= 180:
        cac_phan_md = chia_doan_theo_ngan_sach_token(body, dieu_start, khoan_dau_start, max_parent_tokens)
        for stt_md, (vb_md, vt_md) in enumerate(cac_phan_md, start=1):
            co_nhieu = len(cac_phan_md) > 1
            ket_qua.append(
                {
                    "text": vb_md,
                    "char_start": vt_md,
                    "law_clause_title": f"Điều {so_dieu} - Mở đầu" + (f" (Phần {stt_md})" if co_nhieu else ""),
                    "id_suffix": f"d{so_dieu}-intro" + (f"-p{stt_md}" if co_nhieu else ""),
                    "struct_key": (so_dieu.lower(), "intro", f"part{stt_md}" if co_nhieu else None),
                }
            )

    # Duyệt từng Khoản trong Điều siêu dài
    for chi_so, (k_start, so_khoan) in enumerate(cac_khop_khoan):
        k_end = cac_khop_khoan[chi_so + 1][0] if chi_so + 1 < len(cac_khop_khoan) else dieu_end
        khoan_text, khoan_pos = cat_khoang_trang_giu_char_start(body, k_start, k_end)
        if not khoan_text:
            continue

        # Nếu Khoản nằm trong ngân sách max_parent_tokens -> tạo đúng 1 Parent Chunk "Điều X - Khoản Y"
        if uoc_luong_token_bge_m3(khoan_text) <= max_parent_tokens:
            ket_qua.append(
                {
                    "text": khoan_text,
                    "char_start": khoan_pos,
                    "law_clause_title": f"Điều {so_dieu} - Khoản {so_khoan}",
                    "id_suffix": f"d{so_dieu}-k{so_khoan}",
                    "struct_key": (so_dieu.lower(), so_khoan, None),
                }
            )
            continue

        # Khoản đơn lẻ vẫn vượt max_parent_tokens -> tách tiếp xuống Điểm a), b)... hoặc Phần
        cac_khop_diem = list(_DIEM_LINE_RE.finditer(body, k_start, k_end))
        if len(cac_khop_diem) >= 2:
            dan_khoan_text, _ = cat_khoang_trang_giu_char_start(body, k_start, cac_khop_diem[0].start())
            if len(dan_khoan_text) >= 80:
                cac_phan_dk = chia_doan_theo_ngan_sach_token(body, k_start, cac_khop_diem[0].start(), max_parent_tokens)
                for stt_dk, (vb_dk, vt_dk) in enumerate(cac_phan_dk, start=1):
                    co_nhieu = len(cac_phan_dk) > 1
                    ket_qua.append(
                        {
                            "text": vb_dk,
                            "char_start": vt_dk,
                            "law_clause_title": f"Điều {so_dieu} - Khoản {so_khoan} (Dẫn nhập"
                            + (f" - Phần {stt_dk})" if co_nhieu else ")"),
                            "id_suffix": f"d{so_dieu}-k{so_khoan}-intro" + (f"-p{stt_dk}" if co_nhieu else ""),
                            "struct_key": (so_dieu.lower(), so_khoan, f"intro-p{stt_dk}" if co_nhieu else "intro"),
                        }
                    )

            for chi_so_diem, khop_diem in enumerate(cac_khop_diem):
                ky_hieu_diem = khop_diem.group(1)
                p_start = khop_diem.start()
                p_end = cac_khop_diem[chi_so_diem + 1].start() if chi_so_diem + 1 < len(cac_khop_diem) else k_end
                diem_slug = chuan_hoa_slug(ky_hieu_diem)
                cac_phan_diem = chia_doan_theo_ngan_sach_token(body, p_start, p_end, max_parent_tokens)
                for stt_p, (vb_p, vt_p) in enumerate(cac_phan_diem, start=1):
                    co_nhieu = len(cac_phan_diem) > 1
                    ket_qua.append(
                        {
                            "text": vb_p,
                            "char_start": vt_p,
                            "law_clause_title": f"Điều {so_dieu} - Khoản {so_khoan} - Điểm {ky_hieu_diem}"
                            + (f" (Phần {stt_p})" if co_nhieu else ""),
                            "id_suffix": f"d{so_dieu}-k{so_khoan}-diem-{diem_slug}" + (f"-p{stt_p}" if co_nhieu else ""),
                            "struct_key": (so_dieu.lower(), so_khoan, f"{diem_slug}-p{stt_p}" if co_nhieu else diem_slug),
                        }
                    )
        else:
            cac_phan_khoan = chia_doan_theo_ngan_sach_token(body, k_start, k_end, max_parent_tokens)
            for stt_k, (vb_k, vt_k) in enumerate(cac_phan_khoan, start=1):
                ket_qua.append(
                    {
                        "text": vb_k,
                        "char_start": vt_k,
                        "law_clause_title": f"Điều {so_dieu} - Khoản {so_khoan} (Phần {stt_k})",
                        "id_suffix": f"d{so_dieu}-k{so_khoan}-p{stt_k}",
                        "struct_key": (so_dieu.lower(), so_khoan, f"part{stt_k}"),
                    }
                )

    return ket_qua


def tinh_cosine(vec_a: list[float], vec_b: list[float]) -> float:
    """Tính độ tương đồng Cosine giữa 2 vector embedding (chặn lệch chiều, rỗng và NaN/inf)."""
    # Nếu một trong hai vector rỗng hoặc lệch số chiều thì trả 0.0 (tránh zip() cắt cụt gây sai điểm)
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0

    tich_vo_huong = 0.0
    tong_binh_a = 0.0
    tong_binh_b = 0.0
    # Duyệt từng cặp tọa độ và kiểm tra số thực hữu hạn để không bao giờ phát sinh NaN/inf
    for a, b in zip(vec_a, vec_b):
        # Chặn kiểu bool (là lớp con của int) và các giá trị không phải số
        if (
            isinstance(a, bool)
            or isinstance(b, bool)
            or not isinstance(a, (int, float))
            or not isinstance(b, (int, float))
        ):
            return 0.0
        fa = float(a)
        fb = float(b)
        # Chặn mọi phần tử NaN hoặc vô cực (+/-inf)
        if not (math.isfinite(fa) and math.isfinite(fb)):
            return 0.0
        tich_vo_huong += fa * fb
        tong_binh_a += fa * fa
        tong_binh_b += fb * fb

    # Nếu tổng bị tràn thành vô cực hoặc NaN thì trả 0.0 an toàn
    if not (math.isfinite(tich_vo_huong) and math.isfinite(tong_binh_a) and math.isfinite(tong_binh_b)):
        return 0.0
    do_dai_a = math.sqrt(tong_binh_a)
    do_dai_b = math.sqrt(tong_binh_b)
    # Tránh chia cho 0 với vector toàn 0 hoặc độ dài không hữu hạn
    if do_dai_a == 0.0 or do_dai_b == 0.0 or not (math.isfinite(do_dai_a) and math.isfinite(do_dai_b)):
        return 0.0
    ket_qua = tich_vo_huong / (do_dai_a * do_dai_b)
    # Chốt an toàn cuối cùng bảo đảm giá trị Cosine luôn hữu hạn
    if not math.isfinite(ket_qua):
        return 0.0
    return ket_qua


def nap_env_neu_can(tep_env: Path) -> None:
    """Nạp biến môi trường từ tệp .env gốc nếu chưa có trong os.environ (không in giá trị key)."""
    if not tep_env.exists():
        return
    for dong in tep_env.read_text(encoding="utf-8", errors="replace").splitlines():
        dong_sach = dong.strip()
        if not dong_sach or dong_sach.startswith("#") or "=" not in dong_sach:
            continue
        khoa, gia_tri = dong_sach.split("=", 1)
        khoa = khoa.strip()
        gia_tri = gia_tri.strip().strip('"').strip("'")
        if khoa and khoa not in os.environ:
            os.environ[khoa] = gia_tri


def cat_don_vi_qua_dai(doan: str, max_chars: int) -> list[str]:
    """Chia nhỏ 1 câu hoặc 1 dòng bảng đơn lẻ vượt quá max_chars theo dấu ; -> , -> dấu cách."""
    if len(doan) <= max_chars:
        return [doan]

    ket_qua: list[str] = []
    con_lai = doan.strip()
    while len(con_lai) > max_chars:
        # Ưu tiên cắt tại dấu chấm phẩy "; ", sau đó dấu phẩy ", ", cuối cùng dấu cách " "
        vi_tri = con_lai.rfind("; ", int(max_chars * 0.4), max_chars)
        if vi_tri == -1:
            vi_tri = con_lai.rfind(", ", int(max_chars * 0.4), max_chars)
        if vi_tri == -1:
            vi_tri = con_lai.rfind(" ", int(max_chars * 0.4), max_chars)
        if vi_tri == -1:
            vi_tri = max_chars
        else:
            # Giữ dấu ; hoặc , ở cuối đoạn vừa cắt nếu có
            if con_lai[vi_tri] in ";,":
                vi_tri += 1

        # Cú pháp [:vi_tri] lấy phần trước điểm cắt, [vi_tri:] lấy phần còn lại
        ket_qua.append(con_lai[:vi_tri].strip())
        con_lai = con_lai[vi_tri:].strip()

    if con_lai:
        ket_qua.append(con_lai)
    return ket_qua


def tach_doan_nho_thanh_don_vi(
    doan_van: str,
    max_tokens: int,
    so_khoan: str | None = None,
) -> list[dict[str, Any]]:
    """Tách 1 Khoản hoặc 1 đoạn thành danh sách đơn vị câu/Điểm sạch (có gắn so_khoan & cau_dan_khoan)."""
    max_chars_hop_le = quy_doi_token_sang_ky_tu(doan_van, max_tokens)
    cau_dan_khoan = ""
    don_vi_tho: list[str] = []
    cac_khop_diem = list(_DIEM_LINE_RE.finditer(doan_van))

    if len(cac_khop_diem) >= 2:
        # Trích câu dẫn đầu Khoản (trước điểm a) để gắn kèm vào các Semantic Chunk của điểm b), c)...
        dan_nhap = doan_van[: cac_khop_diem[0].start()].strip()
        if dan_nhap:
            if len(dan_nhap) <= 320:
                cau_dan_khoan = dan_nhap
            else:
                don_vi_tho.extend(cat_don_vi_qua_dai(dan_nhap, max_chars_hop_le))

        for chi_so, khop in enumerate(cac_khop_diem):
            bat_dau = khop.start()
            ket_thuc = cac_khop_diem[chi_so + 1].start() if chi_so + 1 < len(cac_khop_diem) else len(doan_van)
            doan_diem = doan_van[bat_dau:ket_thuc].strip()
            if doan_diem:
                don_vi_tho.extend(cat_don_vi_qua_dai(doan_diem, max_chars_hop_le))
    else:
        # Nối lại các dòng bị ngắt cứng giữa chừng câu do trích xuất PDF (VD: "...khoản 1\nĐiều 2 của Luật này...")
        cac_dong_tho = [d.strip() for d in doan_van.split("\n") if d.strip()]  # Xóa khoảng trắng & bỏ dòng trống
        cac_dong: list[str] = []
        for dong in cac_dong_tho:
            la_dong_cau_truc = (
                dong.startswith("#")
                or dong.startswith("|")
                or dong.startswith("-")
                or bool(re.match(r"^(?:\d{1,2}[a-zđ]?\.(?:\d{1,3})?|[a-zđ]\))\s+", dong))
            )
            if (
                cac_dong
                and not la_dong_cau_truc
                and not cac_dong[-1].startswith("|")
                and not cac_dong[-1].startswith("#")
                and cac_dong[-1][-1] not in ".;:!?)\"”"
            ):
                cac_dong[-1] = f"{cac_dong[-1]} {dong}"
            else:
                cac_dong.append(dong)

        for dong in cac_dong:
            # Bảo vệ số Khoản ở đầu dòng (VD: "4. ", "4a.81 ") để không bị tách rời thành câu 2 ký tự
            khop_tien_to = re.match(r"^(\d{1,2}[a-zđ]?\.(?:\d{1,3})?\s+)", dong)
            tien_to = khop_tien_to.group(1) if khop_tien_to else ""
            phan_con_lai = dong[len(tien_to) :] if tien_to else dong

            cac_cau = [c.strip() for c in _SENTENCE_SPLIT_RE.split(phan_con_lai) if c.strip()]  # Tách câu sạch
            if cac_cau and tien_to:
                cac_cau[0] = f"{tien_to}{cac_cau[0]}"
            for cau in cac_cau:
                don_vi_tho.extend(cat_don_vi_qua_dai(cau, max_chars_hop_le))

    # Gộp các mảnh vụn cực ngắn (< 35 ký tự) vào đơn vị ngay trước đó
    ket_qua: list[dict[str, Any]] = []
    for dv in don_vi_tho:
        if ket_qua and len(dv) < 35 and uoc_luong_token_bge_m3(f"{ket_qua[-1]['text']} {dv}") <= max_tokens:
            ket_qua[-1]["text"] = f"{ket_qua[-1]['text']} {dv}"
        else:
            ket_qua.append(
                {
                    "text": dv,
                    "khoan": so_khoan,
                    "lead": cau_dan_khoan,
                }
            )
    return ket_qua


def tach_cau_nguyen_tu(parent_text: str, max_tokens: int) -> list[dict[str, Any]]:
    """Tách Parent Chunk (Nguyên 1 Điều hoặc Khoản) thành các đơn vị câu/Điểm có gắn nhãn Khoản & câu dẫn."""
    # Xóa thẻ <!-- Trang N --> trên bản làm việc (không đụng vào payload text của Parent)
    van_ban_sach = _PAGE_COMMENT_RE.sub(" ", parent_text).strip()
    # Bỏ qua tách Semantic với biểu mẫu điền khuyết nhiều dấu chấm (VD: "........")
    if "........" in van_ban_sach or "………" in van_ban_sach:
        return []

    # Nếu Parent là Nguyên 1 Điều chứa >= 2 Khoản -> duyệt từng Khoản để giữ đúng nhãn Khoản & câu dẫn riêng từng Khoản
    cac_khop_khoan = tim_cac_khoan_trong_dieu(van_ban_sach, 0, len(van_ban_sach))
    if len(cac_khop_khoan) >= 2:
        tat_ca_don_vi: list[dict[str, Any]] = []
        # Nếu phần mở đầu Điều trước Khoản 1 có nội dung dài (>= 120 ký tự, không chỉ là 1 dòng tiêu đề Điều) -> giữ làm đơn vị mở đầu
        mo_dau_dieu = van_ban_sach[: cac_khop_khoan[0][0]].strip()
        # Bỏ dòng tiêu đề "### Điều X..." ra khi đo xem có nội dung câu dẫn hay không
        cac_dong_md = [d.strip() for d in mo_dau_dieu.split("\n") if d.strip() and not re.match(r"^(?:#{1,6}\s*)?(?:Điều|ĐIỀU|Dieu)\s+\d+", d.strip())]
        noi_dung_md = "\n".join(cac_dong_md).strip()
        if len(noi_dung_md) >= 120:
            tat_ca_don_vi.extend(tach_doan_nho_thanh_don_vi(noi_dung_md, max_tokens=max_tokens, so_khoan=None))

        for chi_so, (k_start, so_khoan) in enumerate(cac_khop_khoan):
            k_end = cac_khop_khoan[chi_so + 1][0] if chi_so + 1 < len(cac_khop_khoan) else len(van_ban_sach)
            doan_khoan = van_ban_sach[k_start:k_end].strip()
            if not doan_khoan:
                continue
            tat_ca_don_vi.extend(tach_doan_nho_thanh_don_vi(doan_khoan, max_tokens=max_tokens, so_khoan=so_khoan))

        return tat_ca_don_vi

    # Trường hợp Parent là 1 Khoản, Điều đơn (không có Khoản) hoặc Phụ lục
    return tach_doan_nho_thanh_don_vi(van_ban_sach, max_tokens=max_tokens, so_khoan=None)


def nhung_cau_hang_loat_co_cache(
    danh_sach_cau_duy_nhat: list[str],
    cau_hinh_emb: dict[str, Any],
    tep_cache: Path,
    api_key: str,
) -> dict[str, list[float]]:
    """Nhúng hàng loạt câu nguyên tử bằng OpenRouter baai/bge-m3 có cache JSONL (chạy lại tốn $0)."""
    # Lập tập mã băm cần dùng để chỉ nạp đúng vector cần thiết vào RAM (đọc nhị phân "rb" tránh lỗi Errno 22 trên Windows với file >400MB)
    tap_hash_can_dung: set[str] = {tinh_sha256_van_ban(cau) for cau in danh_sach_cau_duy_nhat}
    cache_vector: dict[str, list[float]] = {}
    if tep_cache.exists():
        with tep_cache.open("rb", buffering=1024 * 1024) as f:
            for dong_byte in f:
                if not dong_byte.strip():
                    continue
                try:
                    ban_ghi = json.loads(dong_byte.decode("utf-8"))
                    if ban_ghi["hash"] in tap_hash_can_dung:
                        cache_vector[ban_ghi["hash"]] = ban_ghi["vec"]
                except Exception:
                    continue

    # Tìm các câu chưa có trong cache local
    can_nhung: list[tuple[str, str]] = []
    for cau in danh_sach_cau_duy_nhat:
        ma_hash = tinh_sha256_van_ban(cau)
        if ma_hash not in cache_vector:
            can_nhung.append((ma_hash, cau))

    if not can_nhung:
        return cache_vector

    url = str(cau_hinh_emb["api_address"])
    model_name = str(cau_hinh_emb["model_name"])
    batch_size = int(cau_hinh_emb.get("batch_size", 64))
    timeout_sec = int(cau_hinh_emb.get("timeout_sec", 45))
    max_retries = int(cau_hinh_emb.get("max_retries", 3))
    backoff_sec = float(cau_hinh_emb.get("retry_backoff_sec", 2.0))
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://edu-agent-rag.local",
        "X-Title": "Edu_Agent_Rag Semantic Chunking",
    }

    tep_cache.parent.mkdir(parents=True, exist_ok=True)
    print(
        f"[Semantic bge-m3] Tổng câu duy nhất: {len(danh_sach_cau_duy_nhat)} | Cache sẵn: {len(danh_sach_cau_duy_nhat) - len(can_nhung)} | Gọi API: {len(can_nhung)}"
    )

    for chi_so in range(0, len(can_nhung), batch_size):
        # Cú pháp [chi_so : chi_so + batch_size] cắt 1 lô câu gửi lên API
        lo = can_nhung[chi_so : chi_so + batch_size]
        lo_text = [cau for _, cau in lo]  # Lấy danh sách chuỗi văn bản trong lô

        cac_vec_lo: list[list[float]] = []
        loi_cuoi: Exception | None = None
        for lan_thu in range(1, max_retries + 2):
            try:
                phan_hoi = requests.post(
                    url,
                    headers=headers,
                    json={"model": model_name, "input": lo_text},
                    timeout=timeout_sec,
                )
                if phan_hoi.status_code != 200:
                    raise RuntimeError(f"HTTP {phan_hoi.status_code}: {phan_hoi.text[:200]}")
                data_list = phan_hoi.json().get("data") or []
                # Sắp xếp đúng thứ tự index (lambda x: x["index"] lấy chỉ số ban đầu)
                data_list.sort(key=lambda x: int(x.get("index", 0)))
                cac_vec_lo = [m["embedding"] for m in data_list]
                if len(cac_vec_lo) != len(lo_text):
                    raise ValueError("Số vector trả về không khớp kích thước lô.")
                break
            except Exception as err:
                loi_cuoi = err
                if lan_thu <= max_retries:
                    time.sleep(backoff_sec * lan_thu)
        else:
            raise RuntimeError(f"Nhúng câu Semantic bge-m3 thất bại: {loi_cuoi}")

        # Ghi cache ngay sau mỗi batch để không mất tiến độ nếu gián đoạn
        with tep_cache.open("a", encoding="utf-8") as f_cache:
            for (ma_hash, _), vec in zip(lo, cac_vec_lo):
                cache_vector[ma_hash] = vec
                f_cache.write(json.dumps({"hash": ma_hash, "vec": vec}) + "\n")

        da_xong = min(chi_so + len(lo), len(can_nhung))
        if da_xong % (batch_size * 5) == 0 or da_xong == len(can_nhung):
            print(f"  -> Đã nhúng câu Semantic: {da_xong}/{len(can_nhung)}")

    return cache_vector


def tach_semantic_tu_parent(
    parent_chunk: dict[str, Any],
    cau_hinh_chunk: dict[str, Any],
    ban_do_vector_cau: dict[str, list[float]] | None = None,
) -> list[dict[str, Any]]:
    """Tách 1 Parent Chunk dài thành các Semantic Chunk (đúng 5 field) bằng ngưỡng TOKEN & cosine bge-m3.

    - Giữ trọn ngữ cảnh pháp lý bằng cách gắn `[Tên văn bản | Điều X - Khoản Y]` (+ câu dẫn Khoản nếu tách từ Điểm)
      vào đầu mỗi Semantic Chunk mà KHÔNG sinh thêm bất kỳ field mới nào.
    """
    parent_text = parent_chunk["text"]
    min_parent_tokens = int(cau_hinh_chunk.get("semantic_min_parent_tokens", 140))
    nguong_cosine = float(cau_hinh_chunk.get("semantic_similarity_threshold", 0.60))
    min_tokens = int(cau_hinh_chunk.get("semantic_min_tokens", 45))
    max_tokens = int(cau_hinh_chunk.get("semantic_max_tokens", 280))
    gan_tieu_de = bool(cau_hinh_chunk.get("semantic_prepend_clause_header", True))

    # Nếu Parent ngắn hơn ngưỡng (mặc định 140 tokens ≈ 500 ký tự) -> không tạo Semantic Chunk dư thừa
    if uoc_luong_token_bge_m3(parent_text) < min_parent_tokens:
        return []

    cac_don_vi = tach_cau_nguyen_tu(parent_text, max_tokens=max_tokens)
    if len(cac_don_vi) < 2:
        return []

    # Kiểm tra xem có đủ vector bge-m3 cho toàn bộ đơn vị câu trong Parent này hay không
    dung_cosine_that = False
    cac_vector: list[list[float]] = []
    if ban_do_vector_cau is not None:
        co_du = True
        for dv in cac_don_vi:
            vec = ban_do_vector_cau.get(tinh_sha256_van_ban(dv["text"]))
            if vec is None:
                co_du = False
                break
            cac_vector.append(vec)
        dung_cosine_that = co_du

    # Bước 1: Gom các đơn vị liền kề theo 3 ngưỡng đơn giản (tau=0.60, min_tok=45, max_tok=280)
    cac_cum: list[list[dict[str, Any]]] = []
    bo_dem: list[dict[str, Any]] = [cac_don_vi[0]]
    tok_dem = uoc_luong_token_bge_m3(cac_don_vi[0]["text"])

    for i in range(len(cac_don_vi) - 1):
        dv_tiep = cac_don_vi[i + 1]
        tok_tiep = uoc_luong_token_bge_m3(dv_tiep["text"])
        can_cat = False

        # Nếu nối thêm đơn vị tiếp theo vượt trần max_tokens (280 tok) -> cắt tại ranh giới câu/Điểm
        if tok_dem + tok_tiep > max_tokens:
            can_cat = True
        elif dung_cosine_that:
            # Đo độ tương đồng Cosine giữa câu/Điểm hiện tại và câu/Điểm kế tiếp trên bge-m3
            diem_cos = tinh_cosine(cac_vector[i], cac_vector[i + 1])
            # Nếu chuyển chủ đề (cos < 0.60) VÀ cụm đang gom đã đạt tối thiểu (>= 45 tokens) -> cắt!
            if diem_cos < nguong_cosine and tok_dem >= min_tokens:
                can_cat = True
        else:
            # Chế độ dự phòng offline: cắt khi đạt ~60% max_tokens
            if tok_dem >= int(max_tokens * 0.6):
                can_cat = True

        if can_cat:
            cac_cum.append(bo_dem)
            bo_dem = [dv_tiep]
            tok_dem = tok_tiep
        else:
            bo_dem.append(dv_tiep)
            tok_dem += tok_tiep

    if bo_dem:
        cac_cum.append(bo_dem)

    # Bước 2: Nếu cụm cuối quá ngắn (< min_tokens) -> gộp vào cụm ngay trước đó để không tạo mảnh cụt
    if len(cac_cum) >= 2:
        van_ban_cuoi = "\n".join(x["text"] for x in cac_cum[-1])
        if uoc_luong_token_bge_m3(van_ban_cuoi) < min_tokens:
            cum_du_cuoi = cac_cum.pop()
            # Cú pháp [-1] trỏ tới cụm cuối cùng còn lại sau khi pop()
            cac_cum[-1].extend(cum_du_cuoi)

    # Chỉ xuất Semantic Chunk nếu tách được >= 2 cụm nội dung độc lập
    if len(cac_cum) < 2:
        return []

    # Bước 3: Gắn ngữ cảnh `[Tên luật | Điều X - Khoản Y]` (+ câu dẫn Khoản) cho từng Semantic Chunk
    ten_luat_goc = parent_chunk["original_law_name"]
    tieu_de_parent = parent_chunk["law_clause_title"]
    la_parent_nguyen_dieu = "Khoản" not in tieu_de_parent and tieu_de_parent.startswith("Điều")

    parent_hash = parent_chunk["content_sha256"]
    hash_da_dung: set[str] = {parent_hash}
    cac_doan_sach: list[tuple[str, str]] = []

    for cum in cac_cum:
        noi_dung = "\n".join(x["text"] for x in cum).strip()
        if not noi_dung:
            continue

        # Xác định các số Khoản xuất hiện trong cụm này (giữ thứ tự xuất hiện, khử trùng)
        ds_khoan: list[str] = []
        for muc in cum:
            so_k = muc.get("khoan")
            if so_k and so_k not in ds_khoan:
                ds_khoan.append(so_k)

        # Tạo nhãn Điều - Khoản chính xác (khi Parent là Nguyên 1 Điều như "Điều 85")
        if la_parent_nguyen_dieu and ds_khoan:
            nhan_dieu_khoan = f"{tieu_de_parent} - Khoản {', '.join(ds_khoan)}"
        else:
            nhan_dieu_khoan = tieu_de_parent

        tieu_de_ngu_canh = f"[{ten_luat_goc} | {nhan_dieu_khoan}]"

        # Nếu đơn vị đầu tiên của cụm là Điểm (b), c), d)...) thuộc 1 Khoản có câu dẫn -> gắn kèm câu dẫn!
        cau_dan_dau = str(cum[0].get("lead") or "").strip()
        if gan_tieu_de:
            if cau_dan_dau and cau_dan_dau not in noi_dung:
                van_ban_day_du = f"{tieu_de_ngu_canh}\n{cau_dan_dau}\n{noi_dung}"
            else:
                van_ban_day_du = f"{tieu_de_ngu_canh}\n{noi_dung}"
        else:
            van_ban_day_du = noi_dung

        ma_hash = tinh_sha256_van_ban(van_ban_day_du)
        if ma_hash in hash_da_dung:
            continue
        hash_da_dung.add(ma_hash)
        cac_doan_sach.append((van_ban_day_du, ma_hash))

    if len(cac_doan_sach) < 2:
        return []

    # Sinh tiền tố ID từ parent_chunk_id bằng cách bỏ hậu tố "-parent"
    parent_id = parent_chunk["chunk_id"]
    if parent_id.endswith("-parent"):
        # Cú pháp [:-7] cắt bỏ đúng 7 ký tự "-parent" ở cuối chuỗi
        goc_id = parent_id[:-7]
    else:
        goc_id = parent_id

    ket_qua_semantic: list[dict[str, Any]] = []
    for stt, (doan_sem, ma_hash) in enumerate(cac_doan_sach, start=1):
        # Đúng 5 field tối giản theo hợp đồng Qdrant (KHÔNG thêm field dư)
        ket_qua_semantic.append(
            {
                "chunk_id": f"{goc_id}-sem-{stt:02d}",
                "parent_chunk_id": parent_id,
                "text": doan_sem,
                "status": parent_chunk["status"],
                "content_sha256": ma_hash,
            }
        )

    return ket_qua_semantic


def tach_phan_dau_truoc_dieu_1(
    body: str,
    pre_end: int,
    so_hieu: str,
    loai_van_ban: str,
    max_parent_tokens: int,
    max_annex_tokens: int,
) -> list[dict[str, Any]]:
    """Xử lý chọn lọc phần trước Điều 1:
    1. Bảng/Phụ lục lớn đặt trước Điều 1 (VD: 7 Bảng lương của 204/2004/NĐ-CP) -> tách sạch theo trần bảng <= 900 tok.
    2. Lời nói đầu hợp nhất của 11 Văn bản hợp nhất (VBHN) -> giữ 1 Parent Chunk "Thông tin hợp nhất" (bỏ Quốc hiệu).
    3. Quốc hiệu & loạt dòng "Căn cứ..." lặp lại ở 65 văn bản thường -> bỏ qua để chống nhiễu retrieval.
    """
    if pre_end <= 0:
        return []

    # Cú pháp [:pre_end] cắt lấy phần văn bản nằm trước Điều đầu tiên
    phan_dau = body[:pre_end]
    ket_qua: list[dict[str, Any]] = []

    # --- NGOẠI LỆ 1: Phần trước Điều 1 chứa bảng biểu / phụ lục lớn (VD: 204/2004/NĐ-CP Tệp 1) ---
    co_bang_lon_dau_file = pre_end > 3000 and ("### Bảng" in phan_dau or phan_dau.count("|") >= 12)
    if co_bang_lon_dau_file:
        # Tìm các mốc tiêu đề phụ (VD: "### Bảng tính: TW-Cvu", "### Bảng tính: Bang 1") để đặt tên rõ ràng
        cac_moc_bang = list(re.finditer(r"(?m)^###[ \t]+([^\n]+)$", phan_dau))
        if cac_moc_bang:
            # Giới hạn điểm kết thúc phần bảng trước "Tệp 2" / "Chương I" nếu có
            khop_chuong = re.search(r"(?m)^##[ \t]+(?:Tệp[ \t]+2|Chương[ \t]+I)\b", phan_dau)
            gioi_han_bang = khop_chuong.start() if khop_chuong else pre_end

            for chi_so, moc in enumerate(cac_moc_bang):
                b_start = moc.start()
                if b_start >= gioi_han_bang:
                    break
                if chi_so + 1 < len(cac_moc_bang) and cac_moc_bang[chi_so + 1].start() < gioi_han_bang:
                    b_end = cac_moc_bang[chi_so + 1].start()
                else:
                    b_end = gioi_han_bang

                ten_bang = moc.group(1).strip()
                bang_slug = chuan_hoa_slug(ten_bang)[:28]  # Lấy tối đa 28 ký tự slug cho chunk_id gọn
                cac_phan_b = chia_doan_theo_ngan_sach_token(body, b_start, b_end, max_annex_tokens)
                for stt_b, (vb_b, vt_b) in enumerate(cac_phan_b, start=1):
                    co_nhieu = len(cac_phan_b) > 1
                    ket_qua.append(
                        {
                            "text": vb_b,
                            "char_start": vt_b,
                            "law_clause_title": f"{ten_bang}" + (f" (Phần {stt_b})" if co_nhieu else ""),
                            "id_suffix": f"bang-{bang_slug}" + (f"-p{stt_b}" if co_nhieu else ""),
                            "struct_key": (f"bang-{bang_slug}", None, f"p{stt_b}" if co_nhieu else None),
                        }
                    )
            return ket_qua

        # Nếu có bảng lớn nhưng không có tiêu đề ### -> chia theo trần bảng max_annex_tokens
        khop_bat_dau_bang = re.search(r"(?m)^(?:\||##[ \t]+Tệp)", phan_dau)
        bat_dau_bang = khop_bat_dau_bang.start() if khop_bat_dau_bang else 0
        cac_phan_b = chia_doan_theo_ngan_sach_token(body, bat_dau_bang, pre_end, max_annex_tokens)
        for stt_b, (vb_b, vt_b) in enumerate(cac_phan_b, start=1):
            ket_qua.append(
                {
                    "text": vb_b,
                    "char_start": vt_b,
                    "law_clause_title": f"Bảng biểu đầu văn bản (Phần {stt_b})",
                    "id_suffix": f"pre-bang-{stt_b:02d}",
                    "struct_key": (f"pre-bang-{stt_b}", None, None),
                }
            )
        return ket_qua

    # --- NGOẠI LỆ 2: Văn bản hợp nhất (VBHN) -> giữ sạch "Thông tin hợp nhất" liệt kê các luật sửa đổi ---
    la_vbhn = "VBHN" in so_hieu.upper() or str(loai_van_ban or "").strip().lower() == "văn bản hợp nhất"
    if la_vbhn:
        # Cắt bỏ phần Chương I đứng ngay trước Điều 1 (nếu có) để chỉ giữ khối lời nói đầu hợp nhất
        khop_chuong_1 = re.search(r"(?m)^[ \t]*(?:#{1,6}[ \t]*)?(?:Chương|CHƯƠNG)[ \t]+I\b", phan_dau)
        diem_dung = khop_chuong_1.start() if khop_chuong_1 else pre_end

        # Tìm vị trí dòng nội dung hợp nhất đầu tiên (bỏ qua # tiêu đề, <!-- Trang -->, Quốc hiệu, chữ ký số)
        vi_tri_bat_dau: int | None = None
        con_tro = 0
        for dong in body[:diem_dung].splitlines(keepends=True):
            dong_sach = dong.strip()
            la_dong_hanh_chinh = (
                not dong_sach
                or dong_sach.startswith("#")
                or dong_sach.startswith("<!--")
                or bool(
                    re.match(
                        r"^(?:CỘNG HÒA XÃ HỘI|Độc lập\s*[-–]|Người ký:|Email:|Cơ quan:|Thời gian ký:|Số:|Hà Nội,|VĂN PHÒNG|BỘ\s+[A-ZÀ-Ỹ\s]+$|LUẬT$|BỘ LUẬT$|THÔNG TƯ$|QUY ĐỊNH$)",
                        dong_sach,
                        re.IGNORECASE,
                    )
                )
                or (len(dong_sach) <= 65 and dong_sach.isupper())
            )
            if not la_dong_hanh_chinh:
                vi_tri_bat_dau = con_tro
                break
            con_tro += len(dong)

        if vi_tri_bat_dau is not None and diem_dung > vi_tri_bat_dau:
            vb_hn, vt_hn = cat_khoang_trang_giu_char_start(body, vi_tri_bat_dau, diem_dung)
            # Chỉ giữ nếu lời nói đầu hợp nhất thực sự có thông tin đáng kể (>= 120 ký tự)
            if len(vb_hn) >= 120:
                cac_phan_hn = chia_doan_theo_ngan_sach_token(body, vt_hn, vt_hn + len(vb_hn), max_parent_tokens)
                for stt_hn, (vb_p, vt_p) in enumerate(cac_phan_hn, start=1):
                    co_nhieu = len(cac_phan_hn) > 1
                    ket_qua.append(
                        {
                            "text": vb_p,
                            "char_start": vt_p,
                            "law_clause_title": "Thông tin hợp nhất" + (f" (Phần {stt_hn})" if co_nhieu else ""),
                            "id_suffix": "hop-nhat" + (f"-p{stt_hn}" if co_nhieu else ""),
                            "struct_key": ("hop-nhat", None, f"p{stt_hn}" if co_nhieu else None),
                        }
                    )
        return ket_qua

    # --- 65 VĂN BẢN THƯỜNG: Bỏ Quốc hiệu & danh sách "Căn cứ..." lặp lại để không nhiễu tìm kiếm ---
    return []


def tach_mot_van_ban_luat(
    tep_md: Path,
    thong_tin_public: dict[str, Any],
    ban_do_url_du_phong: dict[str, str],
    cau_hinh_chunk: dict[str, Any],
    thoi_diem_cap_nhat: str,
) -> dict[str, Any]:
    """Tách 1 tệp văn bản luật Markdown thành Parent Chunks (13 field) và Semantic Chunks (5 field)."""
    frontmatter, body = trich_xuat_frontmatter_va_noi_dung(tep_md)

    so_hieu = str(frontmatter.get("so_hieu") or tep_md.stem).strip()
    ten_van_ban = str(frontmatter.get("ten_van_ban") or so_hieu).strip()
    original_law_name = dinh_dang_ten_luat_goc(so_hieu, ten_van_ban)
    issue_date = chuyen_ngay_vn_sang_iso(str(frontmatter.get("ngay_ban_hanh") or ""))

    # Ưu tiên URL trang văn bản chính thức (link_goc), sau đó file_url, cuối cùng NGUON_DAN.md
    source_url = (
        str(frontmatter.get("link_goc") or "").strip()
        or str(frontmatter.get("file_url") or "").strip()
        or ban_do_url_du_phong.get(so_hieu, "")
    )
    public_source_path = str(thong_tin_public["public_source_path"])
    doc_slug = chuan_hoa_slug(so_hieu)

    # Cảnh báo chất lượng OCR (chỉ ghi vào báo cáo audit ngoài Qdrant, KHÔNG thêm field vào chunk!)
    ty_le_co_dau = tinh_ty_le_tieng_viet_co_dau(body)

    # Tìm tất cả ranh giới Điều chính, vị trí Phụ lục cuối văn bản và tập Điều đã bị bãi bỏ (VBHN)
    danh_sach_dieu, vi_tri_phu_luc, dieu_bi_bai_bo = tim_ranh_gioi_dieu_trong_than(body)
    max_parent_tokens = int(cau_hinh_chunk.get("max_parent_tokens", 1200))
    max_annex_tokens = int(cau_hinh_chunk.get("max_annex_tokens", 900))
    min_parent_chars = int(cau_hinh_chunk["min_parent_chars"])

    cac_ung_vien_parent: list[dict[str, Any]] = []
    form_chunks: list[dict[str, Any]] = []
    used_form_ids: dict[str, int] = {}

    from form_extractor import (
        kiem_tra_file_bieu_mau_doc_lap,
        tach_bieu_mau_va_phu_luc_luat,
    )

    if not danh_sach_dieu:
        # Bước kiểm tra Biểu mẫu / Mẫu đơn độc lập: nếu tệp là đơn điền tay -> trích nguyên đơn, KHÔNG nạp kho luật
        form_doc_lap = kiem_tra_file_bieu_mau_doc_lap(
            body=body,
            doc_slug=doc_slug,
            so_hieu=so_hieu,
            ten_van_ban=ten_van_ban,
            original_law_name=original_law_name,
            public_source_path=public_source_path,
            issue_date=issue_date,
            source_url=source_url,
            updated_at=thoi_diem_cap_nhat,
        )
        if form_doc_lap:
            form_chunks.extend(form_doc_lap)
        else:
            # Trường hợp văn bản đặc biệt không đánh số Điều (VD: bảng/nghị quyết ngắn) -> chia theo ngân sách token
            cac_phan = chia_doan_theo_ngan_sach_token(body, 0, len(body), max_parent_tokens)
            for stt, (van_ban, vi_tri) in enumerate(cac_phan, start=1):
                cac_ung_vien_parent.append(
                    {
                        "text": van_ban,
                        "char_start": vi_tri,
                        "law_clause_title": f"Mục {stt}",
                        "id_suffix": f"sec-{stt:02d}",
                        "struct_key": (f"sec{stt}", None, None),
                    }
                )
    else:
        # Bước phụ đầu file: giữ chọn lọc Bảng biểu trước Điều 1 (VD 204/2004/NĐ-CP) & Lời nói đầu hợp nhất (11 VBHN)
        loai_vb = str(frontmatter.get("loai_van_ban") or "").strip()
        cac_parent_dau_file = tach_phan_dau_truoc_dieu_1(
            body=body,
            pre_end=danh_sach_dieu[0]["start"],
            so_hieu=so_hieu,
            loai_van_ban=loai_vb,
            max_parent_tokens=max_parent_tokens,
            max_annex_tokens=max_annex_tokens,
        )
        cac_ung_vien_parent.extend(cac_parent_dau_file)

        # Duyệt từng Điều trong phần thân chính trước Phụ lục
        for chi_so, muc_dieu in enumerate(danh_sach_dieu):
            d_start = muc_dieu["start"]
            so_dieu = muc_dieu["article_no"]

            if chi_so + 1 < len(danh_sach_dieu):
                d_end = danh_sach_dieu[chi_so + 1]["start"]
            else:
                d_end = vi_tri_phu_luc

            cac_parent_cua_dieu = tach_parent_cho_mot_dieu(
                body=body,
                dieu_start=d_start,
                dieu_end=d_end,
                so_dieu=so_dieu,
                cau_hinh_chunk=cau_hinh_chunk,
            )
            cac_ung_vien_parent.extend(cac_parent_cua_dieu)

        # Trường hợp 4: Phụ lục phía sau -> tách riêng Biểu mẫu/Mẫu đơn (trích nguyên đơn, KHÔNG vào kho luật)
        # và chỉ giữ lại Phụ lục quy định/bảng số liệu pháp luật cho kho luật edu_law_bge_m3
        if vi_tri_phu_luc < len(body):
            cac_form_pl, cac_span_luat_pl = tach_bieu_mau_va_phu_luc_luat(
                body=body,
                vi_tri_phu_luc=vi_tri_phu_luc,
                doc_slug=doc_slug,
                original_law_name=original_law_name,
                public_source_path=public_source_path,
                issue_date=issue_date,
                source_url=source_url,
                updated_at=thoi_diem_cap_nhat,
                used_form_ids=used_form_ids,
            )
            form_chunks.extend(cac_form_pl)

            stt_pl_toan_cuc = 0
            for span_start, span_end, nhan_pl in cac_span_luat_pl:
                cac_phan_pl = chia_doan_theo_ngan_sach_token(body, span_start, span_end, max_annex_tokens)
                for stt_con, (vb_pl, vt_pl) in enumerate(cac_phan_pl, start=1):
                    stt_pl_toan_cuc += 1
                    co_nhieu = len(cac_phan_pl) > 1
                    tieu_de_pl = f"{nhan_pl} (Phần {stt_con})" if co_nhieu else nhan_pl
                    cac_ung_vien_parent.append(
                        {
                            "text": vb_pl,
                            "char_start": vt_pl,
                            "law_clause_title": tieu_de_pl,
                            "id_suffix": f"pl-{stt_pl_toan_cuc:02d}",
                            "struct_key": (f"pl{stt_pl_toan_cuc}", None, None),
                        }
                    )

    # Đóng gói đúng 13 field chuẩn cho từng Parent Chunk (đảm bảo chunk_id duy nhất tuyệt đối)
    parent_chunks: list[dict[str, Any]] = []
    # Ánh xạ nội bộ phục vụ bước gán lifecycle (KHÔNG ghi vào payload Qdrant)
    parent_struct_index: dict[tuple[str, str | None, str | None], str] = {}
    parent_id_to_struct: dict[str, tuple[str, str | None, str | None]] = {}
    id_da_dung: dict[str, int] = {}

    for ung_vien in cac_ung_vien_parent:
        van_ban = ung_vien["text"]
        if len(van_ban) < min_parent_chars:
            continue

        vi_tri_char = int(ung_vien["char_start"])
        # Khẳng định tuyệt đối vị trí char_start khớp nguyên văn trong body
        if body[vi_tri_char : vi_tri_char + len(van_ban)] != van_ban:
            raise AssertionError(
                f"Lệch char_start trong {tep_md.name} tại {ung_vien['law_clause_title']}!"
            )

        id_co_ban = f"{doc_slug}-{ung_vien['id_suffix']}-parent"
        # Nếu cùng một văn bản có 2 Điều đánh số trùng (VD: Phụ lục có Điều 1 riêng) -> thêm hậu tố -v2, -v3
        if id_co_ban in id_da_dung:
            id_da_dung[id_co_ban] += 1
            chunk_id = f"{doc_slug}-{ung_vien['id_suffix']}-v{id_da_dung[id_co_ban]}-parent"
        else:
            id_da_dung[id_co_ban] = 1
            chunk_id = id_co_ban

        parent_payload = {
            "chunk_id": chunk_id,
            "text": van_ban,
            "public_source_path": public_source_path,
            "law_clause_title": ung_vien["law_clause_title"],
            "original_law_name": original_law_name,
            "status": "active",
            "issue_date": issue_date,
            "source_url": source_url,
            "updated_at": thoi_diem_cap_nhat,
            "law_references": trich_xuat_tham_chieu_luat(van_ban, so_hieu),
            "replaced_by_chunk_id": None,
            "char_start": vi_tri_char,
            "content_sha256": tinh_sha256_van_ban(van_ban),
        }
        parent_chunks.append(parent_payload)

        struct_key = ung_vien["struct_key"]
        if struct_key not in parent_struct_index:
            parent_struct_index[struct_key] = chunk_id
        parent_id_to_struct[chunk_id] = struct_key

    return {
        "so_hieu": so_hieu,
        "stem": tep_md.stem,
        "markdown_file": str(tep_md),
        "body_char_length": len(body),
        "vn_diacritics_ratio": round(ty_le_co_dau, 4),
        "article_count": len(danh_sach_dieu),
        "repealed_articles": dieu_bi_bai_bo,
        "parent_chunks": parent_chunks,
        "form_chunks": form_chunks,
        "parent_struct_index": parent_struct_index,
        "parent_id_to_struct": parent_id_to_struct,
    }


def ap_dung_vong_doi_van_ban(
    ket_qua_cac_van_ban: list[dict[str, Any]],
    tep_lifecycle: Path,
) -> dict[str, Any]:
    """Áp dụng trạng thái expired/amended và gắn replaced_by_chunk_id giữa văn bản gốc và VBHN."""
    thong_ke = {
        "expired_parent_count": 0,
        "repealed_article_expired_count": 0,
        "amended_mapped_count": 0,
        "amended_unmapped_count": 0,
    }

    if not tep_lifecycle.exists():
        return thong_ke

    du_lieu_vong_doi = yaml.safe_load(tep_lifecycle.read_text(encoding="utf-8")) or {}

    # Lập chỉ mục theo số hiệu văn bản để tra cứu nhanh
    theo_so_hieu: dict[str, dict[str, Any]] = {}
    for doc in ket_qua_cac_van_ban:
        theo_so_hieu[doc["so_hieu"]] = doc

    # Bước 1: Đánh dấu status = "expired" cho toàn bộ văn bản (và biểu mẫu kèm theo) đã hết hiệu lực
    for muc_het_hl in du_lieu_vong_doi.get("expired_laws") or []:
        ma_het_hl = str(muc_het_hl.get("so_hieu") or "").strip()
        if ma_het_hl in theo_so_hieu:
            for parent in theo_so_hieu[ma_het_hl]["parent_chunks"]:
                parent["status"] = "expired"
                thong_ke["expired_parent_count"] += 1
            for form in theo_so_hieu[ma_het_hl].get("form_chunks") or []:
                form["status"] = "expired"

    # Bước 2: Ánh xạ văn bản gốc -> Văn bản hợp nhất (VBHN) qua cấu trúc (Điều, Khoản, Điểm)
    for anh_xa in du_lieu_vong_doi.get("consolidated_mappings") or []:
        ma_goc = str(anh_xa.get("source_so_hieu") or "").strip()
        ma_dich = str(anh_xa.get("target_so_hieu") or "").strip()
        if ma_goc not in theo_so_hieu or ma_dich not in theo_so_hieu:
            continue

        doc_goc = theo_so_hieu[ma_goc]
        doc_dich = theo_so_hieu[ma_dich]
        chi_muc_dich: dict[tuple[str, str | None, str | None], str] = doc_dich["parent_struct_index"]
        tap_dieu_bai_bo: set[str] = doc_dich.get("repealed_articles", set())

        # Chỉ mục dự phòng theo (Điều, Khoản) bất kể Điểm/Phần và theo riêng Điều (ưu tiên Khoản thật hơn intro)
        chi_muc_khoan_dich: dict[tuple[str, str], str] = {}
        chi_muc_dieu_dich: dict[str, str] = {}
        for khoa_cau_truc, target_cid in chi_muc_dich.items():
            so_dieu_d, so_khoan_d, _ = khoa_cau_truc
            if so_khoan_d is not None and so_khoan_d != "intro":
                if (so_dieu_d, so_khoan_d) not in chi_muc_khoan_dich:
                    chi_muc_khoan_dich[(so_dieu_d, so_khoan_d)] = target_cid
                if so_dieu_d not in chi_muc_dieu_dich:
                    chi_muc_dieu_dich[so_dieu_d] = target_cid
        # Bổ sung các Điều chỉ có 1 chunk (không tách Khoản)
        for khoa_cau_truc, target_cid in chi_muc_dich.items():
            so_dieu_d = khoa_cau_truc[0]
            if so_dieu_d not in chi_muc_dieu_dich:
                chi_muc_dieu_dich[so_dieu_d] = target_cid

        for parent in doc_goc["parent_chunks"]:
            if parent["status"] == "expired":
                continue

            struct_key = doc_goc["parent_id_to_struct"].get(parent["chunk_id"])
            target_id: str | None = None

            if struct_key is not None:
                so_dieu, so_khoan, diem = struct_key
                # Nếu Điều này đã bị bãi bỏ chính thức trong VBHN -> đánh dấu status = "expired" để Qdrant lọc bỏ luôn!
                if so_dieu in tap_dieu_bai_bo:
                    parent["status"] = "expired"
                    parent["replaced_by_chunk_id"] = None
                    thong_ke["repealed_article_expired_count"] += 1
                    continue

                # Ưu tiên khớp: (Điều, Khoản, Điểm) -> (Điều, Khoản, None) -> (Điều, Khoản) -> (Điều, None, None) -> Điều
                if (so_dieu, so_khoan, diem) in chi_muc_dich:
                    target_id = chi_muc_dich[(so_dieu, so_khoan, diem)]
                elif (so_dieu, so_khoan, None) in chi_muc_dich:
                    target_id = chi_muc_dich[(so_dieu, so_khoan, None)]
                elif so_khoan is not None and (so_dieu, so_khoan) in chi_muc_khoan_dich:
                    target_id = chi_muc_khoan_dich[(so_dieu, so_khoan)]
                elif (so_dieu, None, None) in chi_muc_dich:
                    target_id = chi_muc_dich[(so_dieu, None, None)]
                elif so_dieu in chi_muc_dieu_dich:
                    target_id = chi_muc_dieu_dich[so_dieu]

            if target_id and target_id != parent["chunk_id"]:
                parent["status"] = "amended"
                parent["replaced_by_chunk_id"] = target_id
                thong_ke["amended_mapped_count"] += 1
            else:
                parent["status"] = "amended"
                parent["replaced_by_chunk_id"] = None
                thong_ke["amended_unmapped_count"] += 1

    return thong_ke


def kiem_tra_hop_dong_metadata(
    parent_chunks: list[dict[str, Any]],
    semantic_chunks: list[dict[str, Any]],
) -> None:
    """Kiểm định nghiêm ngặt 100% chunk theo đúng hợp đồng 13 field Parent / 5 field Semantic."""
    ban_do_parent: dict[str, dict[str, Any]] = {}

    # Kiểm tra toàn bộ Parent Chunks
    for p in parent_chunks:
        cac_khoa = set(p.keys())
        if cac_khoa != PARENT_REQUIRED_KEYS:
            thua = sorted(cac_khoa - PARENT_REQUIRED_KEYS)
            thieu = sorted(PARENT_REQUIRED_KEYS - cac_khoa)
            raise ValueError(
                f"Parent Chunk {p.get('chunk_id')} vi phạm hợp đồng 13 field! Thừa={thua}, Thiếu={thieu}"
            )

        if p["status"] not in VALID_STATUSES:
            raise ValueError(f"Trạng thái status không hợp lệ ở {p['chunk_id']}: {p['status']}")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", p["issue_date"]):
            raise ValueError(f"Ngày ban hành không phải YYYY-MM-DD ở {p['chunk_id']}: {p['issue_date']}")
        if not isinstance(p["char_start"], int) or p["char_start"] < 0:
            raise ValueError(f"char_start không hợp lệ ở {p['chunk_id']}: {p['char_start']}")
        if not isinstance(p["law_references"], list):
            raise ValueError(f"law_references phải là list ở {p['chunk_id']}")
        if len(p["content_sha256"]) != 64:
            raise ValueError(f"content_sha256 phải đủ 64 ký tự hex ở {p['chunk_id']}")
        if p["chunk_id"] in ban_do_parent:
            raise ValueError(f"Trùng lặp Parent chunk_id: {p['chunk_id']}")

        ban_do_parent[p["chunk_id"]] = p

    # Kiểm tra tính toàn vẹn của mọi liên kết replaced_by_chunk_id
    for cid, p in ban_do_parent.items():
        dich_thay_the = p["replaced_by_chunk_id"]
        if dich_thay_the is not None:
            if dich_thay_the == cid:
                raise ValueError(f"Vòng lặp tự thay thế tại chunk: {cid}")
            if dich_thay_the not in ban_do_parent:
                raise ValueError(f"replaced_by_chunk_id không tồn tại: {cid} -> {dich_thay_the}")
            if ban_do_parent[dich_thay_the]["status"] == "expired":
                raise ValueError(f"replaced_by_chunk_id trỏ tới chunk hết hiệu lực: {cid} -> {dich_thay_the}")

    # Kiểm tra toàn bộ Semantic Chunks
    sem_id_da_thay: set[str] = set()
    for s in semantic_chunks:
        cac_khoa = set(s.keys())
        if cac_khoa != SEMANTIC_REQUIRED_KEYS:
            thua = sorted(cac_khoa - SEMANTIC_REQUIRED_KEYS)
            thieu = sorted(SEMANTIC_REQUIRED_KEYS - cac_khoa)
            raise ValueError(
                f"Semantic Chunk {s.get('chunk_id')} vi phạm hợp đồng 5 field! Thừa={thua}, Thiếu={thieu}"
            )

        if s["chunk_id"] in sem_id_da_thay or s["chunk_id"] in ban_do_parent:
            raise ValueError(f"Trùng lặp Semantic chunk_id: {s['chunk_id']}")
        sem_id_da_thay.add(s["chunk_id"])

        pid = s["parent_chunk_id"]
        if pid not in ban_do_parent:
            raise ValueError(f"Semantic Chunk {s['chunk_id']} trỏ tới parent_chunk_id không tồn tại: {pid}")
        if s["status"] != ban_do_parent[pid]["status"]:
            raise ValueError(
                f"Lệch status giữa Semantic {s['chunk_id']} ({s['status']}) và Parent {pid} ({ban_do_parent[pid]['status']})"
            )


def chay_chunking_toan_bo_kho(
    thu_muc_goc_du_an: Path,
    duong_dan_config: Path | None = None,
    xuat_jsonl: bool = True,
    offline_semantic: bool = False,
) -> dict[str, Any]:
    """Chạy toàn bộ quy trình tách Parent + Semantic Chunk cho tất cả 77 văn bản trong kho."""
    if duong_dan_config is None:
        duong_dan_config = thu_muc_goc_du_an / "ingestion_chunk" / "config.yaml"

    nap_env_neu_can(thu_muc_goc_du_an / ".env")
    cau_hinh = yaml.safe_load(duong_dan_config.read_text(encoding="utf-8"))
    duong_dan = cau_hinh["paths"]
    cau_hinh_chunk = cau_hinh["chunking"]
    cau_hinh_emb = cau_hinh.get("embedding") or {}

    thu_muc_md = thu_muc_goc_du_an / duong_dan["raw_markdown_dir"]
    tep_nguon_dan = thu_muc_goc_du_an / duong_dan["nguon_dan_file"]
    tep_lifecycle = thu_muc_goc_du_an / duong_dan["lifecycle_file"]
    tep_manifest = thu_muc_goc_du_an / duong_dan["public_manifest_file"]
    tep_sentence_cache = thu_muc_goc_du_an / duong_dan.get(
        "sentence_cache_file", "ingestion_chunk/output/sentence_emb_cache.jsonl"
    )

    # Đảm bảo manifest public/laws/ đã được đồng bộ trước khi chunking
    if not tep_manifest.exists():
        raise FileNotFoundError(
            f"Chưa thấy manifest public tại {tep_manifest}. Hãy chạy sync_public_sources.py trước!"
        )

    manifest = json.loads(tep_manifest.read_text(encoding="utf-8"))
    ban_do_public: dict[str, dict[str, Any]] = manifest["documents"]
    ban_do_url_du_phong = doc_url_du_phong_tu_nguon_dan(tep_nguon_dan)
    thoi_diem_hien_tai = datetime.now(VN_TZ).isoformat(timespec="seconds")

    danh_sach_md = sorted(thu_muc_md.rglob("*.md"))
    ket_qua_tung_van_ban: list[dict[str, Any]] = []
    danh_sach_ocr_thieu_dau: list[dict[str, Any]] = []

    # Bước 1: Tách Parent Chunk cho từng văn bản
    for tep_md in danh_sach_md:
        ten_stem = tep_md.stem
        if ten_stem not in ban_do_public:
            raise KeyError(f"Tài liệu {ten_stem} chưa có trong public_manifest.json!")

        doc_result = tach_mot_van_ban_luat(
            tep_md=tep_md,
            thong_tin_public=ban_do_public[ten_stem],
            ban_do_url_du_phong=ban_do_url_du_phong,
            cau_hinh_chunk=cau_hinh_chunk,
            thoi_diem_cap_nhat=thoi_diem_hien_tai,
        )
        ket_qua_tung_van_ban.append(doc_result)

        # Ghi nhận các bản OCR có tỷ lệ tiếng Việt có dấu thấp để cảnh báo rõ trong báo cáo audit
        if doc_result["vn_diacritics_ratio"] < 0.05:
            danh_sach_ocr_thieu_dau.append(
                {
                    "so_hieu": doc_result["so_hieu"],
                    "stem": doc_result["stem"],
                    "vn_diacritics_ratio": doc_result["vn_diacritics_ratio"],
                    "parent_chunks": len(doc_result["parent_chunks"]),
                }
            )

    # Bước 2: Áp dụng vòng đời văn bản (expired / amended + replaced_by_chunk_id)
    thong_ke_vong_doi = ap_dung_vong_doi_van_ban(ket_qua_tung_van_ban, tep_lifecycle)

    # Bước 3A: Gom toàn bộ Parent Chunk luật và Form Template Chunk riêng biệt
    tat_ca_parent: list[dict[str, Any]] = []
    tat_ca_form: list[dict[str, Any]] = []
    for doc_result in ket_qua_tung_van_ban:
        tat_ca_parent.extend(doc_result["parent_chunks"])
        tat_ca_form.extend(doc_result.get("form_chunks") or [])

    che_do_semantic = "rule_based" if offline_semantic else str(cau_hinh_chunk.get("semantic_mode", "bge_m3"))
    ban_do_vector_cau: dict[str, list[float]] | None = None

    if che_do_semantic == "bge_m3":
        ten_bien_key = str(cau_hinh_emb.get("api_key_env", "OPENROUTER_API_KEY"))
        api_key = os.getenv(ten_bien_key, "").strip()
        if not api_key:
            print(f"[Cảnh báo] Thiếu {ten_bien_key}, chuyển tạm sang chế độ semantic rule_based offline.")
            che_do_semantic = "rule_based"
        else:
            min_parent_tokens = int(cau_hinh_chunk.get("semantic_min_parent_tokens", 140))
            max_sem_tokens = int(cau_hinh_chunk.get("semantic_max_tokens", 280))
            tap_cau_can_nhung: list[str] = []
            da_thay_hash: set[str] = set()
            for p in tat_ca_parent:
                if uoc_luong_token_bge_m3(p["text"]) < min_parent_tokens:
                    continue
                cac_don_vi = tach_cau_nguyen_tu(p["text"], max_tokens=max_sem_tokens)
                if len(cac_don_vi) < 2:
                    continue
                for dv in cac_don_vi:
                    h = tinh_sha256_van_ban(dv["text"])
                    if h not in da_thay_hash:
                        da_thay_hash.add(h)
                        tap_cau_can_nhung.append(dv["text"])

            ban_do_vector_cau = nhung_cau_hang_loat_co_cache(
                danh_sach_cau_duy_nhat=tap_cau_can_nhung,
                cau_hinh_emb=cau_hinh_emb,
                tep_cache=tep_sentence_cache,
                api_key=api_key,
            )

    # Bước 3B: Sinh Semantic Chunk (đúng 5 field, đã gắn ngữ cảnh Điểm-Điều-Khoản + câu dẫn)
    tat_ca_semantic: list[dict[str, Any]] = []
    for parent in tat_ca_parent:
        cac_semantic = tach_semantic_tu_parent(
            parent_chunk=parent,
            cau_hinh_chunk=cau_hinh_chunk,
            ban_do_vector_cau=ban_do_vector_cau,
        )
        tat_ca_semantic.extend(cac_semantic)

    # Bước 4: Kiểm định nghiêm ngặt 100% hợp đồng 13 field Parent, 5 field Semantic & 16 field Biểu mẫu
    kiem_tra_hop_dong_metadata(tat_ca_parent, tat_ca_semantic)
    from form_extractor import kiem_tra_hop_dong_form_chunks, luu_cac_file_bieu_mau_doc_lap

    loi_form = kiem_tra_hop_dong_form_chunks(tat_ca_form)
    if loi_form:
        raise ValueError(f"Biểu mẫu vi phạm hợp đồng 16 field: {'; '.join(loi_form[:5])}")

    # Bước 5: Thống kê báo cáo chất lượng
    dem_status_parent: dict[str, int] = {"active": 0, "amended": 0, "expired": 0}
    for p in tat_ca_parent:
        dem_status_parent[p["status"]] += 1

    dem_status_semantic: dict[str, int] = {"active": 0, "amended": 0, "expired": 0}
    for s in tat_ca_semantic:
        dem_status_semantic[s["status"]] += 1

    dem_status_form: dict[str, int] = {"active": 0, "amended": 0, "expired": 0}
    for f in tat_ca_form:
        dem_status_form[f["status"]] += 1

    bao_cao = {
        "generated_at": thoi_diem_hien_tai,
        "semantic_mode_used": che_do_semantic,
        "semantic_similarity_threshold": float(cau_hinh_chunk.get("semantic_similarity_threshold", 0.60)),
        "total_documents": len(ket_qua_tung_van_ban),
        "total_parent_chunks": len(tat_ca_parent),
        "total_semantic_chunks": len(tat_ca_semantic),
        "total_form_chunks": len(tat_ca_form),
        "total_qdrant_points": len(tat_ca_parent) + len(tat_ca_semantic),
        "parent_schema_fields": len(PARENT_REQUIRED_KEYS),
        "semantic_schema_fields": len(SEMANTIC_REQUIRED_KEYS),
        "parent_status_counts": dem_status_parent,
        "semantic_status_counts": dem_status_semantic,
        "form_status_counts": dem_status_form,
        "lifecycle_stats": thong_ke_vong_doi,
        "low_diacritics_ocr_warnings": danh_sach_ocr_thieu_dau,
        "schema_validation": "PASS",
    }

    # Bước 6: Xuất JSONL luật + JSONL/tệp đơn độc lập biểu mẫu + báo cáo kiểm định vào ingestion_chunk/output/
    if xuat_jsonl:
        tep_parents = thu_muc_goc_du_an / duong_dan["parents_jsonl_file"]
        tep_semantics = thu_muc_goc_du_an / duong_dan["semantics_jsonl_file"]
        tep_forms = thu_muc_goc_du_an / duong_dan.get("forms_jsonl_file", "ingestion_chunk/output/form_templates.jsonl")
        tep_report = thu_muc_goc_du_an / duong_dan["audit_report_file"]
        tep_parents.parent.mkdir(parents=True, exist_ok=True)

        with tep_parents.open("w", encoding="utf-8") as f_p:
            for p in tat_ca_parent:
                f_p.write(json.dumps(p, ensure_ascii=False) + "\n")

        with tep_semantics.open("w", encoding="utf-8") as f_s:
            for s in tat_ca_semantic:
                f_s.write(json.dumps(s, ensure_ascii=False) + "\n")

        with tep_forms.open("w", encoding="utf-8") as f_f:
            for form in tat_ca_form:
                f_f.write(json.dumps(form, ensure_ascii=False) + "\n")

        luu_cac_file_bieu_mau_doc_lap(tat_ca_form, thu_muc_goc_du_an, xoa_file_cu=True)
        tep_report.write_text(json.dumps(bao_cao, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "report": bao_cao,
        "parent_chunks": tat_ca_parent,
        "semantic_chunks": tat_ca_semantic,
        "form_chunks": tat_ca_form,
    }


if __name__ == "__main__":
    goc_du_an = Path(__file__).resolve().parent.parent
    ket_qua = chay_chunking_toan_bo_kho(goc_du_an, xuat_jsonl=True)
    print(json.dumps(ket_qua["report"], ensure_ascii=False, indent=2))
