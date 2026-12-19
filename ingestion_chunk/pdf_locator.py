"""Định vị chính xác số trang & tọa độ highlight trong file PDF gốc ở thư mục public/laws/.

Công dụng khi Main LLM trả lời & UI mở hộp "Trích dẫn đoạn gốc luật / File gốc PDF":
- Nhận đúng 1 Parent Chunk (chỉ cần đúng 13 field đã chốt, KHÔNG đòi hỏi thêm field trong Qdrant).
- Ánh xạ `public_source_path` -> tệp gốc thật trên đĩa (`public/laws/...`).
- Mở tệp PDF bằng PyMuPDF (`pymupdf`), áp dụng chiến lược khớp 3 tầng:
  1. `exact_phrase`: khớp cụm cụm nguyên văn (có xử lý ngắt dòng, số chú thích VBHN, cả bản có dấu & không dấu).
  2. `clause_window_overlap`: tìm trang chứa tiêu đề `Điều X`, tính điểm trùng từ trong cửa sổ `[trang_dieu, trang_dieu + 6]`.
  3. `char_ratio_estimate`: dự phòng cho PDF scan chưa có lớp text hoặc tệp không phải PDF (`.docx/.doc/.rtf`).
- Trả về `page` (1-indexed), `total_pages`, `matched_snippet`, `confidence`, và danh sách khung `bboxes`
  chuẩn hóa tỷ lệ `[0.0 .. 1.0]` theo rộng/cao trang để Frontend vẽ khung highlight ngay trên PDF gốc.
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

import pymupdf


# Biểu thức tách số Điều từ law_clause_title (VD: "Điều 85 - Khoản 4" -> "85")
_ARTICLE_NUM_RE = re.compile(r"Điều\s+(\d+[a-zđ]?)", re.IGNORECASE)

# Biểu thức xóa dấu Markdown tiêu đề & thẻ bình luận trang trong đoạn text trước khi dò PDF
_MD_NOISE_RE = re.compile(r"(<!--\s*Trang\s*\d+\s*-->|^\s*#{1,6}\s*|\*{1,2})", re.MULTILINE)

# Biểu thức dọn số chú thích dính liền trong VBHN (VD: "1.79 " -> "1. ", "tạo15" -> "tạo")
_VBHN_FOOTNOTE_KHOAN_RE = re.compile(r"\b(\d{1,2}[a-zđ]?)\.(\d{1,3})\s+")


def chuan_hoa_de_khop(van_ban: str, bo_dau: bool = False) -> str:
    """Chuẩn hóa văn bản (xóa Markdown, gộp khoảng trắng, hạ chữ thường) để so khớp mượt với PDF."""
    sach = _MD_NOISE_RE.sub(" ", van_ban or "")
    sach = _VBHN_FOOTNOTE_KHOAN_RE.sub(r"\1. ", sach)
    sach = sach.replace("\u00a0", " ").replace("\r", " ").replace("\n", " ")
    # Chuẩn hóa mọi dấu ngoặc kép/gạch nối hay khác nhau giữa PDF và Markdown
    sach = sach.replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    sach = re.sub(r"\s+", " ", sach).strip().lower()

    if bo_dau:
        sach = sach.replace("đ", "d")
        # Tách dấu Unicode NFD rồi bỏ toàn bộ ký tự dấu kết hợp (Mn)
        sach = "".join(
            ky_tu
            for ky_tu in unicodedata.normalize("NFD", sach)
            if unicodedata.category(ky_tu) != "Mn"
        )
    return sach


def tach_tu_so_khop(van_ban: str) -> set[str]:
    """Tách tập từ không dấu (độ dài >= 2) dùng để chấm điểm trùng lặp khi khớp mờ theo trang."""
    chuoi_khong_dau = chuan_hoa_de_khop(van_ban, bo_dau=True)
    cac_tu = re.findall(r"[a-z0-9]{2,}", chuoi_khong_dau)
    return set(cac_tu)


@lru_cache(maxsize=32)
def doc_noi_dung_cac_trang_pdf(duong_dan_pdf_str: str) -> dict[str, Any]:
    """Đọc và lưu cache văn bản từng trang của 1 tệp PDF để tăng tốc các lần trích dẫn tiếp theo."""
    tep_pdf = Path(duong_dan_pdf_str)
    cac_trang: list[dict[str, Any]] = []
    tong_ky_tu_lop_text = 0

    with pymupdf.open(tep_pdf) as tai_lieu:
        tong_so_trang = len(tai_lieu)
        for chi_so_trang in range(tong_so_trang):
            trang = tai_lieu[chi_so_trang]
            text_tho = trang.get_text("text") or ""
            tong_ky_tu_lop_text += len(text_tho.strip())
            cac_trang.append(
                {
                    "page": chi_so_trang + 1,
                    "raw_text": text_tho,
                    "norm_vn": chuan_hoa_de_khop(text_tho, bo_dau=False),
                    "norm_ascii": chuan_hoa_de_khop(text_tho, bo_dau=True),
                    "tokens": tach_tu_so_khop(text_tho),
                }
            )

    # Nếu trung bình mỗi trang dưới 25 ký tự -> PDF scan ảnh chưa có lớp text tìm được
    co_lop_text = (tong_ky_tu_lop_text / max(tong_so_trang, 1)) >= 25.0
    return {
        "total_pages": tong_so_trang,
        "has_text_layer": co_lop_text,
        "pages": cac_trang,
    }


def tao_cac_cum_neo_tim_kiem(text_chunk: str) -> list[str]:
    """Tạo danh sách các cụm từ neo ngắn dần từ phần thân đoạn luật để dò chính xác trên trang PDF."""
    sach = _MD_NOISE_RE.sub(" ", text_chunk or "")
    sach = _VBHN_FOOTNOTE_KHOAN_RE.sub(r"\1. ", sach)
    sach = re.sub(r"\s+", " ", sach).strip()

    # Loại bỏ phần tiền tố số Khoản / Điểm ở đầu để tăng tỷ lệ khớp trên bản PDF có đánh số hơi khác
    khong_tien_to = re.sub(r"^(?:Điều\s+\d+[a-zđ]?\.?\s*|\d+[a-zđ]?\.\s*|[a-zđ]\)\s*)", "", sach, flags=re.I).strip()

    cac_neo: list[str] = []
    for nguon in [khong_tien_to, sach]:
        if not nguon:
            continue
        # Lấy các độ dài neo giảm dần: 100, 65, 42 ký tự (cắt gọn theo ranh giới từ)
        for do_dai in [100, 65, 42]:
            if len(nguon) <= do_dai:
                cum = nguon
            else:
                # Cú pháp [:do_dai] lấy do_dai ký tự đầu tiên rồi rsplit lấy trọn từ cuối
                cum = nguon[:do_dai].rsplit(" ", 1)[0].strip()
            if len(cum) >= 20 and cum not in cac_neo:
                cac_neo.append(cum)

    return cac_neo


def tim_khung_toa_do_highlight(
    tep_pdf: Path,
    so_trang_1_based: int,
    text_chunk: str,
    toi_da_khung: int = 8,
) -> list[dict[str, float]]:
    """Dùng PyMuPDF `page.search_for()` lấy tọa độ chuẩn hóa [0..1] của đoạn luật trên đúng trang PDF."""
    sach = _MD_NOISE_RE.sub(" ", text_chunk or "")
    sach = _VBHN_FOOTNOTE_KHOAN_RE.sub(r"\1. ", sach)
    sach = re.sub(r"\s+", " ", sach).strip()

    # Tạo 3 cụm cụm ngắn (5..7 từ) ở đầu, giữa, gần cuối đoạn để tìm chính xác vị trí các dòng trên PDF
    cac_tu = sach.split(" ")
    cac_cum_do: list[str] = []
    if len(cac_tu) >= 5:
        # Cú pháp [:7] lấy 7 từ đầu tiên; [1:8] tránh số thứ tự khoản đầu dòng nếu dính chú thích
        cac_cum_do.append(" ".join(cac_tu[:7]))
        cac_cum_do.append(" ".join(cac_tu[1:8]))
    if len(cac_tu) >= 16:
        cac_cum_do.append(" ".join(cac_tu[8:15]))
    if len(cac_tu) >= 28:
        cac_cum_do.append(" ".join(cac_tu[18:25]))
    if not cac_cum_do and sach:
        cac_cum_do.append(sach[:60])  # Lấy tối đa 60 ký tự đầu nếu đoạn rất ngắn

    cac_khung: list[dict[str, float]] = []
    da_thay_toa_do: set[tuple[float, float, float, float]] = set()

    with pymupdf.open(tep_pdf) as tai_lieu:
        if so_trang_1_based < 1 or so_trang_1_based > len(tai_lieu):
            return []
        trang = tai_lieu[so_trang_1_based - 1]
        chieu_rong = float(trang.rect.width) or 1.0
        chieu_cao = float(trang.rect.height) or 1.0

        for cum in cac_cum_do:
            if not cum.strip():
                continue
            cac_rect = trang.search_for(cum)
            for rect in cac_rect:
                # Chuẩn hóa tọa độ về tỷ lệ phần trăm 0.0 -> 1.0 theo kích thước trang PDF
                x0 = round(max(0.0, rect.x0 / chieu_rong), 4)
                y0 = round(max(0.0, rect.y0 / chieu_cao), 4)
                x1 = round(min(1.0, rect.x1 / chieu_rong), 4)
                y1 = round(min(1.0, rect.y1 / chieu_cao), 4)
                khoa = (x0, y0, x1, y1)
                if khoa not in da_thay_toa_do:
                    da_thay_toa_do.add(khoa)
                    cac_khung.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1})
                if len(cac_khung) >= toi_da_khung:
                    return cac_khung

    return cac_khung


@lru_cache(maxsize=4)
def doc_ban_do_public_sang_markdown(thu_muc_goc_str: str) -> dict[str, Path]:
    """Đọc public_manifest.json để ánh xạ ngược public_source_path -> tệp .md gốc (phục vụ PDF scan)."""
    goc = Path(thu_muc_goc_str)
    tep_manifest = goc / "ingestion_chunk" / "output" / "public_manifest.json"
    if not tep_manifest.exists():
        return {}

    manifest = json.loads(tep_manifest.read_text(encoding="utf-8"))
    ket_qua: dict[str, Path] = {}
    thu_muc_md = goc / "ingestion_chunk" / "raw_data_chunk" / "markdown"
    for thong_tin in (manifest.get("documents") or {}).values():
        pub_path = str(thong_tin.get("public_source_path") or "")
        md_rel = str(thong_tin.get("markdown_rel_path") or "")
        if pub_path and md_rel:
            ket_qua[pub_path] = thu_muc_md / md_rel
    return ket_qua


def uoc_luong_trang_tu_markdown(
    public_source_path: str,
    char_start: int,
    tong_so_trang_pdf: int,
    thu_muc_goc_du_an: Path,
    tong_ky_tu_md: int | None = None,
) -> tuple[int, str, float]:
    """Định vị trang cho PDF scan nhờ thẻ `<!-- Trang N -->` hoặc tỷ lệ `char_start / len(body)` của tệp Markdown."""
    ban_do_md = doc_ban_do_public_sang_markdown(str(thu_muc_goc_du_an.resolve()))
    tep_md = ban_do_md.get(public_source_path)

    if tep_md and tep_md.exists():
        raw_text = tep_md.read_text(encoding="utf-8", errors="replace")
        raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
        khop_fm = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw_text, re.DOTALL)
        # Cú pháp [khop_fm.end():] lấy đúng phần thân văn bản giống hệt cách legal_chunker tính char_start
        body = raw_text[khop_fm.end() :] if khop_fm else raw_text

        # Ưu tiên 1: Nếu tệp .md có sẵn đánh dấu `<!-- Trang N -->` ngay trước vị trí char_start -> lấy đúng số trang N!
        doan_truoc = body[: max(0, char_start)]
        cac_dau_trang = re.findall(r"<!--\s*Trang\s*(\d+)\s*-->", doan_truoc)
        if cac_dau_trang:
            # Cú pháp [-1] lấy thẻ đánh dấu trang gần nhất ngay phía trên đoạn luật
            trang_danh_dau = int(cac_dau_trang[-1])
            trang_hop_le = max(1, min(tong_so_trang_pdf, trang_danh_dau))
            return trang_hop_le, "markdown_page_marker", 0.92

        # Ưu tiên 2: Tính chính xác theo tỷ lệ char_start / len(body)
        if len(body) > 0:
            ty_le = min(0.99, max(0.0, char_start / float(len(body))))
            trang_uoc_luong = max(1, min(tong_so_trang_pdf, int(ty_le * tong_so_trang_pdf) + 1))
            return trang_uoc_luong, "char_ratio_estimate", 0.65

    # Dự phòng cuối cùng nếu truyền trực tiếp tong_ky_tu_md
    if tong_ky_tu_md and tong_ky_tu_md > 0:
        ty_le = min(0.99, max(0.0, char_start / float(tong_ky_tu_md)))
        trang_uoc_luong = max(1, min(tong_so_trang_pdf, int(ty_le * tong_so_trang_pdf) + 1))
        return trang_uoc_luong, "char_ratio_estimate", 0.55

    return 1, "char_ratio_estimate", 0.45


def dinh_vi_trich_dan_trong_pdf(
    parent_chunk: dict[str, Any],
    thu_muc_goc_du_an: Path,
    tong_ky_tu_md: int | None = None,
) -> dict[str, Any]:
    """Tìm chính xác trang & tọa độ highlight trong file gốc ở public/laws/ từ 1 Parent Chunk 13 field."""
    public_source_path = str(parent_chunk.get("public_source_path") or "").strip()
    law_clause_title = str(parent_chunk.get("law_clause_title") or "").strip()
    text_chunk = str(parent_chunk.get("text") or "").strip()
    char_start = int(parent_chunk.get("char_start") or 0)

    # Đổi đường dẫn web "/public/laws/..." thành đường dẫn thật trên ổ đĩa dự án
    duong_dan_tuong_doi = public_source_path.lstrip("/")
    tep_goc = thu_muc_goc_du_an / duong_dan_tuong_doi

    if not tep_goc.exists():
        return {
            "found": False,
            "source_type": "missing",
            "public_source_path": public_source_path,
            "page": None,
            "total_pages": None,
            "has_text_layer": False,
            "match_method": "file_not_found",
            "confidence": 0.0,
            "matched_snippet": text_chunk[:160],  # Lấy 160 ký tự đầu để UI vẫn hiển thị được đoạn trích
            "bboxes": [],
        }

    duoi_tep = tep_goc.suffix.lower()
    # Nếu tài liệu gốc là .docx / .doc / .rtf (4 văn bản không có PDF) -> trả metadata mở file trực tiếp
    if duoi_tep != ".pdf":
        return {
            "found": True,
            "source_type": duoi_tep.lstrip("."),
            "public_source_path": public_source_path,
            "page": None,
            "total_pages": None,
            "has_text_layer": False,
            "match_method": "non_pdf_source",
            "confidence": 1.0,
            "matched_snippet": text_chunk[:180],  # Lấy 180 ký tự đầu làm đoạn xem nhanh
            "bboxes": [],
        }

    du_lieu_pdf = doc_noi_dung_cac_trang_pdf(str(tep_goc.resolve()))
    tong_so_trang = du_lieu_pdf["total_pages"]
    cac_trang = du_lieu_pdf["pages"]

    # Tầng dự phòng cho PDF scan thuần ảnh (không có lớp text) -> dùng thẻ <!-- Trang N --> hoặc tỷ lệ char_start
    if not du_lieu_pdf["has_text_layer"]:
        trang_tim_thay, phuong_phap_scan, tin_cay_scan = uoc_luong_trang_tu_markdown(
            public_source_path=public_source_path,
            char_start=char_start,
            tong_so_trang_pdf=tong_so_trang,
            thu_muc_goc_du_an=thu_muc_goc_du_an,
            tong_ky_tu_md=tong_ky_tu_md,
        )
        return {
            "found": True,
            "source_type": "pdf",
            "public_source_path": public_source_path,
            "page": trang_tim_thay,
            "total_pages": tong_so_trang,
            "has_text_layer": False,
            "match_method": phuong_phap_scan,
            "confidence": tin_cay_scan,
            "matched_snippet": re.sub(r"\s+", " ", text_chunk)[:200],
            "bboxes": [],
        }

    # --- TẦNG 1: Khớp chính xác cụm nguyên văn (có dấu trước, không dấu sau) ---
    cac_neo = tao_cac_cum_neo_tim_kiem(text_chunk)
    trang_khop: int | None = None
    phuong_phap = ""
    do_tin_cay = 0.0

    # Thử khớp có dấu tiếng Việt trước để đạt độ chính xác tuyệt đối
    for neo in cac_neo:
        neo_vn = chuan_hoa_de_khop(neo, bo_dau=False)
        for trang_info in cac_trang:
            if neo_vn in trang_info["norm_vn"]:
                trang_khop = trang_info["page"]
                phuong_phap = "exact_phrase_vn"
                do_tin_cay = 0.98
                break
        if trang_khop is not None:
            break

    # Nếu bản PDF khác bảng mã/dấu nhẹ, thử khớp cụm không dấu
    if trang_khop is None:
        for neo in cac_neo:
            neo_ascii = chuan_hoa_de_khop(neo, bo_dau=True)
            for trang_info in cac_trang:
                if neo_ascii in trang_info["norm_ascii"]:
                    trang_khop = trang_info["page"]
                    phuong_phap = "exact_phrase_ascii"
                    do_tin_cay = 0.93
                    break
            if trang_khop is not None:
                break

    # --- TẦNG 2: Khớp theo cửa sổ trang chứa Điều X + tỷ lệ trùng từ ---
    if trang_khop is None:
        tap_tu_chunk = tach_tu_so_khop(text_chunk)
        khop_so_dieu = _ARTICLE_NUM_RE.search(law_clause_title)
        cac_trang_ung_vien = cac_trang

        # Nếu biết số Điều (VD: Điều 85) thì ưu tiên thu hẹp quanh các trang có "dieu 85"
        if khop_so_dieu:
            so_dieu = chuan_hoa_bo_dau_vn(khop_so_dieu.group(1))
            mau_dieu = re.compile(rf"\bdieu\s+{re.escape(so_dieu)}\b")
            trang_chua_dieu: list[int] = []
            for t in cac_trang:
                if mau_dieu.search(t["norm_ascii"]):
                    trang_chua_dieu.append(t["page"])
            if trang_chua_dieu:
                tap_trang_mo_rong: set[int] = set()
                for p_num in trang_chua_dieu:
                    for p_can in range(p_num, min(tong_so_trang, p_num + 6) + 1):
                        tap_trang_mo_rong.add(p_can)
                # Lọc danh sách trang nằm trong cửa sổ của Điều X
                cac_trang_ung_vien = [t for t in cac_trang if t["page"] in tap_trang_mo_rong]

        diem_cao_nhat = -1.0
        trang_tot_nhat = 1
        if tap_tu_chunk:
            for t in cac_trang_ung_vien:
                so_tu_trung = len(tap_tu_chunk.intersection(t["tokens"]))
                diem = so_tu_trung / float(len(tap_tu_chunk))
                if diem > diem_cao_nhat:
                    diem_cao_nhat = diem
                    trang_tot_nhat = t["page"]

        trang_khop = trang_tot_nhat
        phuong_phap = "clause_window_overlap"
        do_tin_cay = round(min(0.89, max(0.35, diem_cao_nhat)), 2)

    # Tìm tọa độ khung highlight trên đúng trang PDF vừa định vị được
    cac_khung = tim_khung_toa_do_highlight(tep_goc, trang_khop, text_chunk)

    return {
        "found": True,
        "source_type": "pdf",
        "public_source_path": public_source_path,
        "page": trang_khop,
        "total_pages": tong_so_trang,
        "has_text_layer": True,
        "match_method": phuong_phap,
        "confidence": do_tin_cay,
        "matched_snippet": re.sub(r"\s+", " ", text_chunk)[:200],  # Lấy 200 ký tự đầu làm đoạn trích gọn
        "bboxes": cac_khung,
    }


def chay_kiem_thu_mau(thu_muc_goc_du_an: Path, so_luong_mau: int = 10) -> dict[str, Any]:
    """Chạy kiểm thử định vị PDF gốc trên các Parent Chunk thật (ưu tiên các điều luật trọng tâm)."""
    tep_parents = thu_muc_goc_du_an / "ingestion_chunk" / "output" / "parent_chunks.jsonl"
    if not tep_parents.exists():
        raise FileNotFoundError(f"Chưa có tệp {tep_parents}. Hãy chạy legal_chunker.py trước!")

    tat_ca_parent: list[dict[str, Any]] = []
    with tep_parents.open("r", encoding="utf-8") as f:
        for dong in f:
            if dong.strip():
                tat_ca_parent.append(json.loads(dong))

    # Chọn các chunk trọng tâm để đối chiếu trước (Luật Giáo dục Điều 85 Khoản 4, VBHN, Thông tư 01/2026...)
    cac_id_uu_tien = [
        "43-2019-qh14-d85-k4-parent",
        "72-vbhn-vpqh-d85-k4-parent",
        "01-2026-tt-bgddt-d3-k1-parent",
        "73-2025-qh15-d1-parent",
        "87-vbhn-vpqh-d1-parent",
        "04-vbhn-bgddt-d5-k1-parent",
    ]
    ban_do_id = {p["chunk_id"]: p for p in tat_ca_parent}  # Lập dict tra nhanh theo chunk_id
    mau_kiem_thu: list[dict[str, Any]] = []
    for cid in cac_id_uu_tien:
        if cid in ban_do_id:
            mau_kiem_thu.append(ban_do_id[cid])

    # Lấy bổ sung đều khắp các văn bản khác cho đủ so_luong_mau
    if len(mau_kiem_thu) < so_luong_mau and tat_ca_parent:
        buoc_nhay = max(1, len(tat_ca_parent) // max(1, so_luong_mau - len(mau_kiem_thu) + 1))
        for chi_so in range(0, len(tat_ca_parent), buoc_nhay):
            ung_vien = tat_ca_parent[chi_so]
            if ung_vien not in mau_kiem_thu:
                mau_kiem_thu.append(ung_vien)
            if len(mau_kiem_thu) >= so_luong_mau:
                break

    ket_qua_chi_tiet: list[dict[str, Any]] = []
    so_khop_exact = 0
    so_co_bbox = 0

    for parent in mau_kiem_thu:
        vi_tri = dinh_vi_trich_dan_trong_pdf(parent, thu_muc_goc_du_an)
        if str(vi_tri["match_method"]).startswith("exact_phrase"):
            so_khop_exact += 1
        if len(vi_tri["bboxes"]) > 0:
            so_co_bbox += 1

        ket_qua_chi_tiet.append(
            {
                "chunk_id": parent["chunk_id"],
                "law_clause_title": parent["law_clause_title"],
                "original_law_name": parent["original_law_name"],
                "source_type": vi_tri["source_type"],
                "page": vi_tri["page"],
                "total_pages": vi_tri["total_pages"],
                "has_text_layer": vi_tri["has_text_layer"],
                "match_method": vi_tri["match_method"],
                "confidence": vi_tri["confidence"],
                "bbox_count": len(vi_tri["bboxes"]),
                "public_source_path": vi_tri["public_source_path"],
            }
        )

    return {
        "tested_samples": len(ket_qua_chi_tiet),
        "exact_phrase_matches": so_khop_exact,
        "samples_with_highlight_bboxes": so_co_bbox,
        "details": ket_qua_chi_tiet,
    }


if __name__ == "__main__":
    bo_phan_tich = argparse.ArgumentParser(description="Kiểm thử định vị trích dẫn trong PDF gốc (public/laws/)")
    bo_phan_tich.add_argument("--sample", type=int, default=10, help="Số lượng Parent Chunk thật để kiểm thử")
    tham_so = bo_phan_tich.parse_args()

    goc_du_an = Path(__file__).resolve().parent.parent
    bao_cao = chay_kiem_thu_mau(goc_du_an, so_luong_mau=tham_so.sample)
    print(json.dumps(bao_cao, ensure_ascii=False, indent=2))
