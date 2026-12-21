"""Bộ mã hóa Sparse Vector BM25 tiếng Việt tất định dành cho Luật Giáo dục.

Dùng chung 100% giữa:
- Pipeline nạp dữ liệu: `ingestion_chunk/ingest_qdrant.py`
- Node truy xuất lai:   `agent_node/3_nodeHybridRetrieve/`

Đặc điểm thiết kế:
1. Bảo toàn nguyên khối số hiệu văn bản luật (VD: `43/2019/qh14`, `81/2021/nđ-cp`, `72/vbhn-vpqh`).
2. Sinh thêm ghép cặp pháp lý (`điều_85`, `dieu_85`, `khoản_4`, `khoan_4`) để khớp đích danh điều luật.
3. Tạo cả token có dấu và token gập không dấu (`u:...`) để khớp tốt cả truy vấn không dấu lẫn bản OCR.
4. Ánh xạ token -> chỉ số nguyên bằng SHA-256 tất định (không cần lưu file từ điển ngoài),
   tương thích trực tiếp với `SparseVectorParams(modifier=models.Modifier.IDF)` trên Qdrant.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter


# Các từ dừng tiếng Việt phổ thông không mang nghĩa phân biệt điều luật
# Lưu ý: giữ lại "không", "trước", "sau", "từ", "đến", "điều", "khoản", "điểm" vì rất quan trọng trong luật
_VN_STOPWORDS: frozenset[str] = frozenset(
    {
        "của",
        "và",
        "các",
        "là",
        "trong",
        "với",
        "được",
        "theo",
        "tại",
        "cho",
        "về",
        "có",
        "này",
        "đó",
        "một",
        "những",
        "như",
        "khi",
        "để",
        "vào",
        "cũng",
        "hoặc",
        "bởi",
        "còn",
        "đã",
        "đang",
        "sẽ",
        "thì",
        "mà",
        "nếu",
        "vì",
        "do",
        "ra",
        "lại",
        "nên",
        "rằng",
        "cua",
        "va",
        "cac",
        "la",
        "voi",
        "duoc",
        "tai",
        "ve",
        "co",
        "nay",
        "do",
        "mot",
        "nhung",
        "nhu",
        "de",
        "vao",
        "cung",
        "hoac",
        "boi",
        "con",
        "da",
        "dang",
        "se",
        "thi",
        "ma",
        "neu",
        "vi",
        "lai",
        "nen",
    }
)

# Biểu thức giữ nguyên số hiệu văn bản luật (VD: 43/2019/QH14, 72/VBHN-VPQH, 05/2025/TT-BGDĐT)
_LEGAL_CODE_TOKEN_RE = re.compile(
    r"\b\d{1,3}/(?:\d{4}/)?(?:qh\d{1,2}|nđ-cp|nd-cp|nq-cp|nq-qh\d{1,2}|nq-ubtvqh\d{1,2}|tt-[a-zđ]{2,10}|ttlt-[a-zđ\-]{3,15}|qđ-ttg|qd-ttg|vbhn-[a-zđ\-]{2,12})\b",
    re.IGNORECASE,
)

# Biểu thức bắt cặp cụm pháp lý "Điều 85", "Khoản 4", "Điểm a"
_CLAUSE_PAIR_RE = re.compile(
    r"\b(điều|dieu|khoản|khoan|điểm|diem|chương|chuong|mục|muc)\s+(\d+[a-zđ]?|[a-zđ]|[ivx]{1,6})\b",
    re.IGNORECASE,
)

# Biểu thức tách từ tiếng Việt chữ cái và số
_WORD_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹđĐ]+")


def chuan_hoa_bo_dau_vn(van_ban: str) -> str:
    """Chuyển chuỗi tiếng Việt về chữ thường không dấu để đối chiếu không phụ thuộc dấu."""
    chuoi_thuong = van_ban.replace("đ", "d").replace("Đ", "d").lower()
    # Tách dấu Unicode (NFD) rồi bỏ toàn bộ ký tự dấu kết hợp (loại "Mn")
    return "".join(
        ky_tu
        for ky_tu in unicodedata.normalize("NFD", chuoi_thuong)
        if unicodedata.category(ky_tu) != "Mn"
    )


def lam_sach_cho_vector(van_ban: str) -> str:
    """Dọn thẻ <!-- Trang N --> và nén chuỗi dấu chấm điền khuyết cho đầu vào vector (không sửa payload gốc)."""
    sach = re.sub(r"<!--\s*Trang\s*\d+\s*-->", " ", van_ban or "")
    sach = re.sub(r"\.{5,}", "...", sach)
    sach = re.sub(r"…{3,}", "...", sach)
    return sach.strip()


def tao_chuoi_dau_vao_vector(
    original_law_name: str,
    law_clause_title: str,
    text: str,
) -> str:
    """Ghép tiêu đề văn bản + tên điều khoản làm ngữ cảnh đầu vào cho Dense (bge-m3) và BM25.

    Lưu ý:
    - Không sửa trường `text` nguyên văn của Parent Chunk trong payload Qdrant.
    - Nếu `text` (của Semantic Chunk) đã có sẵn tiền tố `[Tên luật | Điều - Khoản]` thì không lặp lại lần 2.
    """
    ten_luat = str(original_law_name or "").strip()
    tieu_de_khoan = str(law_clause_title or "").strip()
    noi_dung = lam_sach_cho_vector(str(text or ""))

    # Nếu Semantic Chunk đã mang sẵn tiêu đề ngữ cảnh `[Tên luật | Điều...]` thì dùng thẳng (không lặp lại)
    tien_to_kiem = f"[{ten_luat} | {tieu_de_khoan}"
    if ten_luat and tieu_de_khoan and noi_dung.startswith(tien_to_kiem):
        return noi_dung

    tieu_de_ngan = f"[{ten_luat} | {tieu_de_khoan}]"
    if ten_luat and tieu_de_khoan:
        return f"{tieu_de_ngan}\n{noi_dung}"
    if ten_luat:
        return f"[{ten_luat}]\n{noi_dung}"
    return noi_dung


def tach_tu_phap_ly_tieng_viet(van_ban: str) -> list[str]:
    """Tách văn bản tiếng Việt thành danh sách token tối ưu cho BM25 pháp lý (chuẩn hóa NFC trước khi tách)."""
    # Nếu chuỗi đầu vào rỗng hoặc None thì trả danh sách rỗng ngay
    if not van_ban:
        return []
    # Chuẩn hóa Unicode NFC để chuỗi NFD (macOS/PDF) và NFC luôn tạo 100% cùng tập token BM25
    van_ban_nfc = unicodedata.normalize("NFC", van_ban)
    # Bỏ qua nếu toàn bộ văn bản chỉ gồm khoảng trắng
    if not van_ban_nfc.strip():
        return []

    van_ban_thuong = van_ban_nfc.lower()
    danh_sach_token: list[str] = []

    # 1. Trích nguyên khối số hiệu văn bản luật (cả bản gốc có dấu và bản bỏ dấu)
    for khop_ma in _LEGAL_CODE_TOKEN_RE.finditer(van_ban_thuong):
        ma_goc = khop_ma.group(0).strip()
        danh_sach_token.append(f"law:{ma_goc}")
        ma_khong_dau = chuan_hoa_bo_dau_vn(ma_goc)
        if ma_khong_dau != ma_goc:
            danh_sach_token.append(f"law:{ma_khong_dau}")

    # 2. Trích cặp điều khoản đích danh (VD: "điều 85" -> "clause:dieu_85")
    for khop_cap in _CLAUSE_PAIR_RE.finditer(van_ban_thuong):
        loai_khong_dau = chuan_hoa_bo_dau_vn(khop_cap.group(1))
        gia_tri = chuan_hoa_bo_dau_vn(khop_cap.group(2))
        danh_sach_token.append(f"clause:{loai_khong_dau}_{gia_tri}")

    # 3. Tách từng từ tiếng Việt thông thường + bổ sung bản gập không dấu (tiền tố u:)
    cac_tu = _WORD_TOKEN_RE.findall(van_ban_thuong)
    cac_tu_sach: list[str] = []
    for tu in cac_tu:
        # Bỏ từ dừng phổ thông và ký tự chữ đơn lẻ không phải số
        if tu in _VN_STOPWORDS:
            continue
        if len(tu) == 1 and not tu.isdigit():
            continue

        cac_tu_sach.append(tu)
        danh_sach_token.append(tu)

        tu_khong_dau = chuan_hoa_bo_dau_vn(tu)
        # Thêm token gập không dấu với tiền tố "u:" để không lẫn với token có dấu nhưng vẫn cứu khớp khi thiếu dấu
        if tu_khong_dau != tu and tu_khong_dau not in _VN_STOPWORDS:
            danh_sach_token.append(f"u:{tu_khong_dau}")

    # 4. Sinh bigram tiếng Việt liên tiếp (VD: "học_phí", "sư_phạm", "dạy_thêm") tăng độ chính xác cụm từ
    for chi_so in range(len(cac_tu_sach) - 1):
        tu_truoc = cac_tu_sach[chi_so]
        tu_sau = cac_tu_sach[chi_so + 1]
        # Chỉ ghép bigram giữa các từ có độ dài >= 2 (không ghép số thuần dài)
        if len(tu_truoc) >= 2 and len(tu_sau) >= 2:
            danh_sach_token.append(f"bi:{tu_truoc}_{tu_sau}")

    return danh_sach_token


def bam_token_sang_chi_so(token: str, hash_space: int = 2147483647) -> int:
    """Ánh xạ 1 token sang chỉ số nguyên dương tất định trong [0, hash_space) bằng SHA-256."""
    # Cú pháp [:4] lấy 4 byte đầu tiên (32-bit) của chuỗi băm SHA-256 để chuyển thành số nguyên không dấu
    bon_byte_dau = hashlib.sha256(token.encode("utf-8")).digest()[:4]
    so_nguyen = int.from_bytes(bon_byte_dau, byteorder="big", signed=False)
    return so_nguyen % hash_space


def ma_hoa_bm25_sparse(
    van_ban: str,
    is_query: bool = False,
    k1: float = 1.5,
    b: float = 0.75,
    avg_doc_tokens: float = 180.0,
    hash_space: int = 2147483647,
) -> dict[str, list[int] | list[float]]:
    """Mã hóa văn bản thành Sparse Vector BM25 (`indices`, `values`) dùng cho Qdrant Modifier.IDF."""
    cac_token = tach_tu_phap_ly_tieng_viet(van_ban)
    if not cac_token:
        return {"indices": [], "values": []}

    tan_suat = Counter(cac_token)
    do_dai_tai_lieu = float(len(cac_token))

    # Gộp trọng số theo chỉ số nguyên (phòng trường hợp cực hiếm 2 token trùng hash -> cộng dồn thay vì lỗi Qdrant)
    bang_chi_so: dict[int, float] = {}

    for token, tf in tan_suat.items():
        chi_so = bam_token_sang_chi_so(token, hash_space=hash_space)

        if is_query:
            # Với câu truy vấn: giữ trọng số TF nhẹ + ưu tiên rõ ràng hơn cho số hiệu luật / điều khoản đích danh
            if token.startswith("law:") or token.startswith("clause:"):
                trong_so = float(tf) * 2.0
            else:
                trong_so = float(tf)
        else:
            # Với văn bản lưu kho: tính hệ số bão hòa TF chuẩn công thức BM25 (IDF do Qdrant Modifier.IDF tự nhân)
            mau_so = tf + k1 * (1.0 - b + b * (do_dai_tai_lieu / max(avg_doc_tokens, 1.0)))
            trong_so = (tf * (k1 + 1.0)) / max(mau_so, 1e-6)
            # Tăng nhẹ ưu tiên cho số hiệu luật & điều khoản đích danh
            if token.startswith("law:") or token.startswith("clause:"):
                trong_so *= 1.5

        bang_chi_so[chi_so] = bang_chi_so.get(chi_so, 0.0) + trong_so

    # Qdrant yêu cầu mảng indices sắp xếp tăng dần và không trùng lặp
    cac_chi_so_sap_xep = sorted(bang_chi_so.keys())
    cac_gia_tri = [round(bang_chi_so[i], 6) for i in cac_chi_so_sap_xep]  # Lấy giá trị tương ứng từng chỉ số đã sắp xếp

    return {
        "indices": cac_chi_so_sap_xep,
        "values": cac_gia_tri,
    }


if __name__ == "__main__":
    mau_query = "Điều 85 Khoản 4 Luật Giáo dục 43/2019/QH14 hỗ trợ học phí sinh viên sư phạm"
    ket_qua = ma_hoa_bm25_sparse(mau_query, is_query=True)
    print(f"Tokens count: {len(tach_tu_phap_ly_tieng_viet(mau_query))}")
    print(f"Sparse indices count: {len(ket_qua['indices'])}")
    # Cú pháp [:8] chỉ in 8 phần tử đầu tiên để kiểm tra nhanh
    print("Sample indices:", ket_qua["indices"][:8])
    print("Sample values: ", ket_qua["values"][:8])
