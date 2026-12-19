"""Đồng bộ các tệp văn bản luật gốc (PDF/DOCX/DOC/RTF) vào thư mục public/laws/.

Nhiệm vụ:
1. Quét toàn bộ 77 file Markdown trong raw_data_chunk/markdown/.
2. Khớp đúng file văn bản gốc tương ứng trong raw_data_chunk/raw/ theo thứ tự ưu tiên:
   <stem>.pdf -> <stem>_1.pdf -> <stem>_congbao.pdf -> *.pdf -> *.docx -> *.doc -> *.rtf.
3. Sao chép (chỉ copy khi file mới hoặc khác dung lượng) vào thư mục e:\\TLCN\\public\\laws\\<chu_de>\\.
4. Xuất tệp manifest ánh xạ stem -> public_source_path chuẩn web ("/public/laws/...") để legal_chunker sử dụng.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import yaml


# Múi giờ Việt Nam (UTC+7) dùng ghi dấu thời gian đồng bộ
VN_TZ = timezone(timedelta(hours=7))


def doc_cau_hinh(duong_dan_config: Path) -> dict[str, Any]:
    """Đọc tệp cấu hình YAML của pipeline chunking."""
    # Kiểm tra file cấu hình có tồn tại hay không trước khi mở
    if not duong_dan_config.exists():
        raise FileNotFoundError(f"Không tìm thấy tệp cấu hình: {duong_dan_config}")

    noi_dung = duong_dan_config.read_text(encoding="utf-8")
    du_lieu = yaml.safe_load(noi_dung)

    # Nếu file YAML rỗng thì trả về dict rỗng thay vì None
    if du_lieu is None:
        return {}
    return du_lieu


def tim_cac_file_ung_vien(thu_muc_raw_chu_de: Path, ten_stem: str) -> list[Path]:
    """Tìm tất cả file gốc trong thư mục chủ đề khớp với tiền tố tên file Markdown."""
    # Nếu thư mục chủ đề không tồn tại thì trả về danh sách rỗng
    if not thu_muc_raw_chu_de.exists():
        return []

    danh_sach_khop: list[Path] = []
    # Duyệt toàn bộ tệp trong thư mục chủ đề đã sắp xếp theo tên để kết quả ổn định
    for tep in sorted(thu_muc_raw_chu_de.iterdir()):
        # Bỏ qua thư mục con nếu có, chỉ xét file thật
        if not tep.is_file():
            continue
        # Khớp chính xác stem hoặc stem có hậu tố (_1, _2, _congbao...)
        if tep.stem == ten_stem or tep.stem.startswith(f"{ten_stem}_"):
            danh_sach_khop.append(tep)

    # Nếu chưa thấy tệp nào khớp stem đầy đủ, thử fallback theo mã văn bản trước phần "_d"
    if not danh_sach_khop and "_d" in ten_stem:
        # Cú pháp split("_d")[0] lấy phần mã số hiệu nằm trước hậu tố "_d<docid>"
        tien_to_so_hieu = ten_stem.split("_d")[0]
        for tep in sorted(thu_muc_raw_chu_de.iterdir()):
            if not tep.is_file():
                continue
            if tep.stem.startswith(tien_to_so_hieu):
                danh_sach_khop.append(tep)

    return danh_sach_khop


def pdf_co_lop_text(tep_pdf: Path) -> bool:
    """Kiểm tra nhanh 5 trang đầu xem tệp PDF có lớp văn bản tìm kiếm được (không phải ảnh scan thuần) hay không."""
    try:
        import pymupdf
    except ImportError:
        # Nếu môi trường chưa cài PyMuPDF thì mặc định chấp nhận file PDF như bình thường
        return True

    try:
        with pymupdf.open(tep_pdf) as tai_lieu:
            so_trang_kiem = min(len(tai_lieu), 5)
            if so_trang_kiem == 0:
                return False
            tong_ky_tu = 0
            for i in range(so_trang_kiem):
                tong_ky_tu += len((tai_lieu[i].get_text("text") or "").strip())
            # Trung bình >= 25 ký tự/trang nghĩa là có lớp text tìm & highlight trực tiếp được
            return (tong_ky_tu / float(so_trang_kiem)) >= 25.0
    except Exception:
        return False


def chon_file_goc_chuan(danh_sach_ung_vien: list[Path], ten_stem: str) -> Path:
    """Chọn đúng 1 tệp gốc chuẩn ưu tiên bản PDF có lớp text tìm/highlight được để hiển thị đối chiếu."""
    # Nếu không có ứng viên nào thì báo lỗi rõ ràng để dừng pipeline sớm
    if not danh_sach_ung_vien:
        raise FileNotFoundError(f"Không tìm thấy tệp gốc nào trong raw/ cho tài liệu: {ten_stem}")

    # Xếp thứ tự các ứng viên PDF theo mức độ chính thống: <stem>.pdf -> <stem>_1.pdf -> *_congbao.pdf -> *.pdf khác
    ten_pdf_chuan = f"{ten_stem}.pdf".lower()
    ten_pdf_phan_1 = f"{ten_stem}_1.pdf".lower()
    cac_pdf_uu_tien: list[Path] = []
    for tep in danh_sach_ung_vien:
        if tep.name.lower() == ten_pdf_chuan:
            cac_pdf_uu_tien.append(tep)
    for tep in danh_sach_ung_vien:
        if tep.name.lower() == ten_pdf_phan_1 and tep not in cac_pdf_uu_tien:
            cac_pdf_uu_tien.append(tep)
    for tep in danh_sach_ung_vien:
        if tep.suffix.lower() == ".pdf" and "congbao" in tep.stem.lower() and tep not in cac_pdf_uu_tien:
            cac_pdf_uu_tien.append(tep)
    for tep in danh_sach_ung_vien:
        if tep.suffix.lower() == ".pdf" and tep not in cac_pdf_uu_tien:
            cac_pdf_uu_tien.append(tep)

    # Nếu có PDF: ưu tiên bản PDF có lớp text tìm được (VD: dùng bản Công báo Chính phủ khi bản ký scan không có lớp chữ)
    if cac_pdf_uu_tien:
        for tep_pdf in cac_pdf_uu_tien:
            if pdf_co_lop_text(tep_pdf):
                return tep_pdf
        # Nếu mọi bản PDF của tài liệu này đều là bản scan ảnh -> dùng bản ưu tiên cao nhất
        return cac_pdf_uu_tien[0]

    # Nếu không có PDF: chọn theo thứ tự .docx -> .doc -> .rtf
    thu_tu_duoi = [".docx", ".doc", ".rtf"]
    for duoi in thu_tu_duoi:
        for tep in danh_sach_ung_vien:
            if tep.suffix.lower() == duoi:
                return tep

    # Trường hợp còn lại (đuôi hiếm): lấy phần tử đầu tiên trong danh sách đã sắp xếp
    return danh_sach_ung_vien[0]


def sao_chep_neu_can(tep_nguon: Path, tep_dich: Path) -> bool:
    """Sao chép tệp gốc sang public/laws/ nếu chưa có hoặc dung lượng/thời gian thay đổi."""
    # Tạo sẵn thư mục cha nếu chưa tồn tại
    tep_dich.parent.mkdir(parents=True, exist_ok=True)

    # Nếu tệp đích đã tồn tại và cùng dung lượng + cùng thời điểm sửa đổi thì bỏ qua cho nhanh
    if tep_dich.exists():
        stat_nguon = tep_nguon.stat()
        stat_dich = tep_dich.stat()
        if stat_nguon.st_size == stat_dich.st_size and int(stat_nguon.st_mtime) == int(stat_dich.st_mtime):
            return False

    # copy2 giữ nguyên metadata thời gian sửa đổi của file gốc
    shutil.copy2(tep_nguon, tep_dich)
    return True


def dong_bo_thu_muc_public(
    thu_muc_goc_du_an: Path,
    duong_dan_config: Path | None = None,
) -> dict[str, Any]:
    """Chạy toàn bộ bước đồng bộ file gốc sang public/laws/ và xuất manifest JSON."""
    # Nếu không truyền đường dẫn config thì dùng file config.yaml mặc định cùng thư mục
    if duong_dan_config is None:
        duong_dan_config = thu_muc_goc_du_an / "ingestion_chunk" / "config.yaml"

    cau_hinh = doc_cau_hinh(duong_dan_config)
    duong_dan = cau_hinh["paths"]

    thu_muc_md = thu_muc_goc_du_an / duong_dan["raw_markdown_dir"]
    thu_muc_raw = thu_muc_goc_du_an / duong_dan["raw_source_dir"]
    thu_muc_public = thu_muc_goc_du_an / duong_dan["public_laws_dir"]
    tien_to_url_public = str(duong_dan["public_url_prefix"]).rstrip("/")
    tep_manifest = thu_muc_goc_du_an / duong_dan["public_manifest_file"]

    # Tìm tất cả tệp Markdown trong kho và sắp xếp theo đường dẫn tương đối
    danh_sach_md = sorted(thu_muc_md.rglob("*.md"))
    if not danh_sach_md:
        raise FileNotFoundError(f"Không có tệp .md nào trong thư mục: {thu_muc_md}")

    thu_muc_public.mkdir(parents=True, exist_ok=True)
    tep_manifest.parent.mkdir(parents=True, exist_ok=True)

    ban_do_tai_lieu: dict[str, dict[str, Any]] = {}
    so_file_da_copy = 0
    so_file_bo_qua = 0
    thong_ke_duoi: dict[str, int] = {}

    # Duyệt từng tệp Markdown để tìm và đồng bộ tệp gốc tương ứng
    for tep_md in danh_sach_md:
        duong_dan_tuong_doi = tep_md.relative_to(thu_muc_md)
        # parts[0] là tên thư mục chủ đề (VD: "01_Nen-tang-giao-duc-va-nha-giao")
        thu_muc_chu_de = duong_dan_tuong_doi.parts[0]
        ten_stem = tep_md.stem

        thu_muc_raw_chu_de = thu_muc_raw / thu_muc_chu_de
        cac_ung_vien = tim_cac_file_ung_vien(thu_muc_raw_chu_de, ten_stem)
        tep_goc_chuan = chon_file_goc_chuan(cac_ung_vien, ten_stem)

        # Đồng bộ tệp gốc chuẩn vào public/laws/<chu_de>/<ten_file>
        tep_dich_chuan = thu_muc_public / thu_muc_chu_de / tep_goc_chuan.name
        da_copy = sao_chep_neu_can(tep_goc_chuan, tep_dich_chuan)
        if da_copy:
            so_file_da_copy += 1
        else:
            so_file_bo_qua += 1

        # Nếu văn bản gốc chia thành nhiều phần cùng đuôi (VD: _1.pdf và _2.pdf, hoặc _1..4.rtf),
        # đồng bộ luôn các tệp phụ đi kèm để người dùng không bị thiếu phụ lục khi đối chiếu
        danh_sach_file_phu_public: list[str] = []
        for tep_phu in cac_ung_vien:
            if tep_phu == tep_goc_chuan:
                continue
            # Chỉ sao chép thêm các phần _2.pdf, _3.pdf hoặc các phần cùng đuôi non-PDF (_2.rtf...)
            la_phan_cung_bo = (
                tep_phu.suffix.lower() == tep_goc_chuan.suffix.lower()
                and "congbao" not in tep_phu.stem.lower()
            )
            if la_phan_cung_bo:
                tep_dich_phu = thu_muc_public / thu_muc_chu_de / tep_phu.name
                if sao_chep_neu_can(tep_phu, tep_dich_phu):
                    so_file_da_copy += 1
                else:
                    so_file_bo_qua += 1
                danh_sach_file_phu_public.append(
                    f"{tien_to_url_public}/{thu_muc_chu_de}/{tep_phu.name}"
                )

        # Đường dẫn web chuẩn lưu vào metadata `public_source_path` của Parent Chunk
        public_source_path = f"{tien_to_url_public}/{thu_muc_chu_de}/{tep_goc_chuan.name}"
        duoi_tep = tep_goc_chuan.suffix.lower()
        thong_ke_duoi[duoi_tep] = thong_ke_duoi.get(duoi_tep, 0) + 1

        ban_do_tai_lieu[ten_stem] = {
            "topic_folder": thu_muc_chu_de,
            "markdown_rel_path": duong_dan_tuong_doi.as_posix(),
            "public_source_path": public_source_path,
            "public_abs_path": str(tep_dich_chuan.resolve()),
            "raw_source_path": str(tep_goc_chuan.resolve()),
            "source_ext": duoi_tep,
            "file_size_bytes": tep_dich_chuan.stat().st_size,
            "companion_public_paths": danh_sach_file_phu_public,
        }

    manifest = {
        "generated_at": datetime.now(VN_TZ).isoformat(timespec="seconds"),
        "total_documents": len(ban_do_tai_lieu),
        "copied_files": so_file_da_copy,
        "skipped_unchanged_files": so_file_bo_qua,
        "source_ext_counts": thong_ke_duoi,
        "documents": ban_do_tai_lieu,
    }

    tep_manifest.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


if __name__ == "__main__":
    # Xác định thư mục gốc dự án (thư mục cha của ingestion_chunk)
    goc_du_an = Path(__file__).resolve().parent.parent
    ket_qua = dong_bo_thu_muc_public(goc_du_an)
    print(
        json.dumps(
            {
                "status": "OK",
                "total_documents": ket_qua["total_documents"],
                "copied_files": ket_qua["copied_files"],
                "skipped_unchanged_files": ket_qua["skipped_unchanged_files"],
                "source_ext_counts": ket_qua["source_ext_counts"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
