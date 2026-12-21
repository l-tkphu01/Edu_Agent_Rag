"""Lớp trừu tượng kho lưu trữ Chunk (MockInMemoryChunkStore & QdrantChunkStore).

Thiết kế tách riêng giao diện đọc/ghi kho giúp:
1. Khi kiểm thử (test_nodes/): dùng MockInMemoryChunkStore 100% trong RAM,
   TUYỆT ĐỐI KHÔNG chạm và KHÔNG lưu bất cứ gì vào Qdrant thật hay file YAML thật.
2. Khi vận hành thực tế: đổi sang QdrantChunkStore kết nối edu_law_bge_m3 mà
   không cần sửa bất kỳ dòng code nào của DeepSeek Agent, Validator hay Graph.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

# Thêm thư mục gốc và ingestion_chunk vào sys.path để tái sử dụng tiện ích dùng chung, UUIDv5, BM25 và schema 13/5 field
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_INGESTION_DIR = _PROJECT_ROOT / "ingestion_chunk"
# Duyệt từng đường dẫn cần thiết để bảo đảm import hoạt động dù chạy từ thư mục nào
for _duong_dan in (str(_PROJECT_ROOT), str(_INGESTION_DIR)):
    if _duong_dan not in sys.path:
        sys.path.insert(0, _duong_dan)

from agent_node.backend_utils import normalize_vn_text
from bm25_vietnamese import ma_hoa_bm25_sparse, tao_chuoi_dau_vao_vector
from form_extractor import FORM_REQUIRED_KEYS, tao_chuoi_dau_vao_vector_form
from legal_chunker import (
    PARENT_REQUIRED_KEYS,
    SEMANTIC_REQUIRED_KEYS,
    tao_uuid5_tu_chunk_id,
)


def bo_dau_tieng_viet(van_ban: str) -> str:
    """Chuyển chuỗi tiếng Việt có dấu sang chữ thường không dấu để đối chiếu chính xác cả bản OCR."""
    # Chuẩn hóa đ/Đ trước khi tách tổ hợp dấu NFD
    da_doi_d = van_ban.replace("đ", "d").replace("Đ", "D")
    tach_dau = unicodedata.normalize("NFD", da_doi_d)
    # Vòng lặp comprehension: chỉ giữ lại các ký tự không phải dấu thanh (Mn = Mark, Nonspacing)
    khong_dau = "".join([ky_tu for ky_tu in tach_dau if unicodedata.category(ky_tu) != "Mn"])
    return khong_dau.lower().strip()


def chuan_hoa_so_hieu_thanh_slug(so_hieu: str) -> str:
    """Đổi số hiệu văn bản (VD: '29/2024/TT-BGDĐT') thành slug chuẩn khớp tiền tố chunk_id ('29-2024-tt-bgddt')."""
    khong_dau = bo_dau_tieng_viet(so_hieu)
    # Thay mọi chuỗi ký tự không phải chữ cái/chữ số thành đúng 1 dấu gạch ngang
    slug = re.sub(r"[^a-z0-9]+", "-", khong_dau).strip("-")
    return slug


def trich_so_hieu_tu_ten_luat(original_law_name: str) -> str:
    """Lấy số hiệu gốc nằm trong cặp ngoặc đơn cuối cùng của original_law_name."""
    # Ví dụ: "Luật Nhà giáo (73/2025/QH15)" -> "73/2025/QH15"
    khop = re.search(r"\(([^()]+)\)\s*$", original_law_name.strip())
    if khop:
        return khop.group(1).strip()
    return ""


def _tach_so_dieu_khoan_tu_title(law_clause_title: str) -> tuple[str | None, str | None]:
    """Tách số Điều và số Khoản (nếu có) từ law_clause_title (hỗ trợ cả Unicode NFD/NFC và không dấu)."""
    dieu: str | None = None
    khoan: str | None = None
    # Chuẩn hóa NFC rồi bỏ dấu tiếng Việt trước khi khớp regex để xử lý chuẩn cả tổ hợp NFD
    tieu_de_khong_dau = bo_dau_tieng_viet(normalize_vn_text(law_clause_title))

    # Tìm số Điều theo ranh giới từ (VD: "dieu 6", "dieu 35a")
    khop_dieu = re.search(r"\bdieu\s+(\d+[a-z]?)\b", tieu_de_khong_dau)
    if khop_dieu:
        dieu = khop_dieu.group(1)

    # Tìm số Khoản theo ranh giới từ (VD: "khoan 2", "khoan 3a")
    khop_khoan = re.search(r"\bkhoan\s+(\d+[a-z]?)\b", tieu_de_khong_dau)
    if khop_khoan:
        khoan = khop_khoan.group(1)

    return (dieu, khoan)


def _chuan_hoa_so_dieu_input(article_no: str | None) -> str | None:
    """Làm sạch tham số article_no từ DeepSeek (VD: 'Điều 6.' hoặc '66:' -> '6', '66')."""
    # Nếu caller không truyền số Điều thì trả về None
    if article_no is None:
        return None
    sach = bo_dau_tieng_viet(normalize_vn_text(article_no))
    # Gỡ chữ "dieu " ở đầu nếu LLM truyền cả chữ "Điều 66" thay vì chỉ "66"
    sach = re.sub(r"^dieu\s+", "", sach).strip()
    # Loại bỏ dấu chấm, hai chấm hoặc gạch ngang thừa ở cuối (VD: "6." -> "6")
    sach = sach.rstrip(".:- ").strip()
    # Nếu rỗng sau khi làm sạch thì trả về None
    if not sach:
        return None
    return sach


def _chuan_hoa_so_khoan_input(clause_no: str | None) -> str | None:
    """Làm sạch tham số clause_no từ DeepSeek (VD: 'Khoản 3.' hoặc '3:' -> '3')."""
    # Nếu caller không truyền số Khoản thì trả về None
    if clause_no is None:
        return None
    sach = bo_dau_tieng_viet(normalize_vn_text(clause_no))
    # Gỡ chữ "khoan " ở đầu nếu LLM truyền cả chữ "Khoản 3"
    sach = re.sub(r"^khoan\s+", "", sach).strip()
    # Loại bỏ dấu chấm, hai chấm hoặc gạch ngang thừa ở cuối (VD: "3." -> "3")
    sach = sach.rstrip(".:- ").strip()
    # Nếu rỗng sau khi làm sạch thì trả về None
    if not sach:
        return None
    return sach


def _chunk_thuoc_luat_chinh_xac(parent: dict[str, Any], law_slug: str) -> bool:
    """Kiểm tra chính xác 1 Parent Chunk thuộc đúng văn bản law_slug (chống đụng độ tiền tố ngắn).

    Ưu tiên so khớp chính xác số hiệu trong ngoặc đơn cuối original_law_name trước;
    chỉ fallback sang chunk_id theo ranh giới cấu trúc khi không có số hiệu trong tên luật.
    """
    # Từ chối ngay law_slug rỗng để không bao giờ khớp nhầm văn bản lạ
    if not law_slug:
        return False

    # Cách 1 (ưu tiên): Khớp chính xác số hiệu trong ngoặc đơn cuối original_law_name
    # Toán tử 'or ""' tránh None khi đọc original_law_name
    so_hieu_cuoi = trich_so_hieu_tu_ten_luat(str(parent.get("original_law_name") or ""))
    if so_hieu_cuoi:
        return chuan_hoa_so_hieu_thanh_slug(so_hieu_cuoi) == law_slug

    # Cách 2 (fallback khi original_law_name không ghi số hiệu trong ngoặc):
    # Bắt buộc khớp đúng ranh giới hậu tố điều/phụ lục/chương/mục/parent sau law_slug
    cid = str(parent.get("chunk_id") or "").lower()
    return bool(re.match(rf"^{re.escape(law_slug)}-(?:d\d+|pl|chuong|muc|parent)", cid))


def _la_parent_payload(payload: dict[str, Any] | None) -> bool:
    """Kiểm tra payload lấy từ Qdrant có đúng là Parent Chunk (không chứa parent_chunk_id) hay không."""
    # Parent Chunk theo hợp đồng 13 field luôn KHÔNG có khóa parent_chunk_id (hoặc bằng None)
    return bool(payload) and payload.get("parent_chunk_id") is None


def _tach_token_khong_dau(van_ban: str) -> list[str]:
    """Tách danh sách từ không dấu (>= 2 ký tự) phục vụ tìm kiếm dự phòng trên bản OCR thiếu dấu."""
    khong_dau = bo_dau_tieng_viet(van_ban)
    return re.findall(r"[a-z0-9]{2,}", khong_dau)


class MockInMemoryChunkStore:
    """Kho Chunk chạy 100% trong RAM phục vụ kiểm thử — KHÔNG chạm Qdrant thật & KHÔNG ghi đĩa thật."""

    def __init__(
        self,
        parent_chunks: list[dict[str, Any]] | None = None,
        semantic_chunks: list[dict[str, Any]] | None = None,
        form_chunks: list[dict[str, Any]] | None = None,
    ):
        # Đánh dấu rõ đây là kho mock trong RAM để các bước apply không ghi xuống file thật
        self.is_mock = True
        # Lưu bản sao sâu (deepcopy) để mọi sửa đổi khi test không làm bẩn dữ liệu gốc truyền vào
        self.parents: dict[str, dict[str, Any]] = {}
        self.semantics: dict[str, dict[str, Any]] = {}
        self.forms: dict[str, dict[str, Any]] = {}

        # Nhật ký toàn bộ lệnh tool đã gọi lên kho này (phục vụ kiểm tra test tool-calling DeepSeek)
        self.call_history: list[dict[str, Any]] = []
        # Bộ nhớ đệm lưu audit log và lịch hẹn hiệu lực trong RAM (thay vì ghi file thật)
        self.memory_audit_logs: list[dict[str, Any]] = []
        self.memory_pending_expiries: list[dict[str, Any]] = []
        self.memory_lifecycle_updates: list[dict[str, Any]] = []

        # Nạp danh sách Parent Chunk ban đầu (nếu có)
        if parent_chunks is not None:
            for item in parent_chunks:
                self.parents[item["chunk_id"]] = copy.deepcopy(item)

        # Nạp danh sách Semantic Chunk ban đầu (nếu có)
        if semantic_chunks is not None:
            for item in semantic_chunks:
                self.semantics[item["chunk_id"]] = copy.deepcopy(item)

        # Nạp danh sách Form Template Chunk tách biệt ban đầu (nếu có)
        if form_chunks is not None:
            for item in form_chunks:
                self.forms[item["chunk_id"]] = copy.deepcopy(item)

    @classmethod
    def from_jsonl_files(
        cls,
        parents_jsonl: Path,
        semantics_jsonl: Path,
        include_law_slugs: list[str] | None = None,
        exclude_law_slugs: list[str] | None = None,
        override_status_by_slug: dict[str, str] | None = None,
    ) -> "MockInMemoryChunkStore":
        """Nạp kho Mock từ bộ chunk thật đã tách sẵn trong ingestion_chunk/output/ (chỉ đọc, không ghi)."""
        tap_bao_gom = set(include_law_slugs) if include_law_slugs else None  # Chuyển list sang set để tra cứu O(1)
        tap_loai_tru = set(exclude_law_slugs) if exclude_law_slugs else set()  # Các văn bản loại ra để đóng vai "văn bản mới sắp nạp"
        ban_do_override = override_status_by_slug or {}  # Nếu None thì dùng dict rỗng

        cac_parent: list[dict[str, Any]] = []
        cac_parent_id: set[str] = set()

        # Đọc từng dòng Parent Chunk JSONL
        for dong in parents_jsonl.read_text(encoding="utf-8").splitlines():
            if not dong.strip():
                continue
            p = json.loads(dong)
            so_hieu = trich_so_hieu_tu_ten_luat(p.get("original_law_name", ""))
            slug = chuan_hoa_so_hieu_thanh_slug(so_hieu)

            # Bỏ qua nếu không thuộc nhóm cần nạp (khi truyền include_law_slugs)
            if tap_bao_gom is not None and slug not in tap_bao_gom:
                continue
            # Bỏ qua các văn bản đang đóng vai "văn bản mới chưa từng vào CSDL"
            if slug in tap_loai_tru:
                continue

            # Nếu kịch bản test muốn đặt lại trạng thái trước khi sửa (VD: đặt 05/2025 là active trước khi nạp 99/2026)
            if slug in ban_do_override:
                p["status"] = ban_do_override[slug]
                if p["status"] == "active":
                    p["replaced_by_chunk_id"] = None

            cac_parent.append(p)
            cac_parent_id.add(p["chunk_id"])

        # Nạp các Semantic Chunk con tương ứng với những Parent đã chọn
        cac_semantic: list[dict[str, Any]] = []
        ban_do_status_parent: dict[str, str] = {}
        for p in cac_parent:
            ban_do_status_parent[p["chunk_id"]] = p["status"]

        for dong in semantics_jsonl.read_text(encoding="utf-8").splitlines():
            if not dong.strip():
                continue
            s = json.loads(dong)
            pid = s.get("parent_chunk_id")
            if pid in cac_parent_id:
                # Đồng bộ lại status Semantic khớp 100% với Parent sau override
                s["status"] = ban_do_status_parent[pid]
                cac_semantic.append(s)

        return cls(parent_chunks=cac_parent, semantic_chunks=cac_semantic)

    def _chunk_thuoc_luat(self, parent: dict[str, Any], law_slug: str) -> bool:
        """Kiểm tra chính xác 1 Parent Chunk có đúng thuộc văn bản mang số hiệu law_slug hay không."""
        return _chunk_thuoc_luat_chinh_xac(parent, law_slug)

    def find_exact(
        self,
        law_code: str,
        article_no: str | None = None,
        clause_no: str | None = None,
        include_expired: bool = False,
    ) -> list[dict[str, Any]]:
        """Tra cứu chính xác các Parent Chunk theo số hiệu văn bản, số Điều và số Khoản (tùy chọn)."""
        law_slug = chuan_hoa_so_hieu_thanh_slug(law_code)
        dieu_tim = _chuan_hoa_so_dieu_input(article_no)
        khoan_tim = _chuan_hoa_so_khoan_input(clause_no)

        ket_qua: list[dict[str, Any]] = []
        for parent in self.parents.values():
            # Mặc định bỏ qua văn bản đã hết hiệu lực trừ khi yêu cầu rõ
            if not include_expired and parent.get("status") == "expired":
                continue
            if not self._chunk_thuoc_luat(parent, law_slug):
                continue

            dieu_p, khoan_p = _tach_so_dieu_khoan_tu_title(str(parent.get("law_clause_title") or ""))
            # Nếu yêu cầu lọc theo số Điều thì phải khớp đúng số Điều
            if dieu_tim is not None and dieu_p != dieu_tim:
                continue
            # Nếu yêu cầu lọc theo số Khoản: chấp nhận chunk khớp đúng Khoản HOẶC chunk là Nguyên Điều (khoan_p is None)
            if khoan_tim is not None and khoan_p is not None and khoan_p != khoan_tim:
                continue

            ket_qua.append(copy.deepcopy(parent))

        # Sắp xếp kết quả theo char_start tăng dần (để Điều chính của Nghị định luôn đứng trước Phụ lục -v2)
        # Dùng lambda làm hàm ẩn danh lấy khóa "char_start" cho phép sắp xếp
        ket_qua.sort(key=lambda item: (int(item.get("char_start", 0)), str(item.get("chunk_id", ""))))

        self.call_history.append(
            {
                "tool": "find_existing_chunk_exact",
                "args": {"law_code": law_code, "article_no": article_no, "clause_no": clause_no},
                "matched_count": len(ket_qua),
                # Cú pháp [:5] lấy tối đa 5 chunk_id đầu tiên đưa vào log cho gọn
                "matched_ids_sample": [item["chunk_id"] for item in ket_qua[:5]],
            }
        )
        return ket_qua

    def search_hybrid(
        self,
        query: str,
        law_code_filter: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Tìm kiếm lai BM25 tiếng Việt + khớp token không dấu (chạy nhanh trong RAM, hỗ trợ cả OCR thiếu dấu)."""
        law_slug = chuan_hoa_so_hieu_thanh_slug(law_code_filter) if law_code_filter else None  # Nếu không có filter thì để None

        # Mã hóa truy vấn theo bộ BM25 tiếng Việt chuẩn của dự án (trả về dict {'indices', 'values'})
        q_sparse = ma_hoa_bm25_sparse(query, is_query=True)
        q_bm25_map: dict[int, float] = {}
        for chi_so, trong_so in zip(q_sparse["indices"], q_sparse["values"]):
            q_bm25_map[chi_so] = trong_so

        # Tập token không dấu để vẫn bắt trúng văn bản OCR thiếu dấu (VD: 29/2024/TT-BGDĐT)
        q_tokens_nodiac = set(_tach_token_khong_dau(query))

        ung_vien_co_diem: list[tuple[float, dict[str, Any]]] = []
        for parent in self.parents.values():
            if parent.get("status") == "expired":
                continue
            if law_slug is not None and not self._chunk_thuoc_luat(parent, law_slug):
                continue

            chuoi_doc = f"{parent.get('original_law_name', '')} {parent.get('law_clause_title', '')} {parent.get('text', '')}"
            d_sparse = ma_hoa_bm25_sparse(chuoi_doc, is_query=False)
            d_idx = d_sparse["indices"]
            d_val = d_sparse["values"]

            # Tính điểm tích vô hướng chuẩn hóa trên không gian BM25 có dấu
            diem_bm25 = 0.0
            for chi_so, trong_so in zip(d_idx, d_val):
                if chi_so in q_bm25_map:
                    diem_bm25 += q_bm25_map[chi_so] * trong_so
            # Chia cho căn độ dài để tránh thiên vị Điều quá dài
            diem_bm25 = diem_bm25 / (math.sqrt(len(d_idx) + 1.0))

            # Tính thêm tỷ lệ phủ từ khóa không dấu (rất hữu ích khi bản cũ bị OCR mất dấu)
            diem_nodiac = 0.0
            if q_tokens_nodiac:
                doc_tokens_nodiac = set(_tach_token_khong_dau(chuoi_doc))
                so_tu_khop = len(q_tokens_nodiac.intersection(doc_tokens_nodiac))
                diem_nodiac = so_tu_khop / len(q_tokens_nodiac)

            tong_diem = diem_bm25 + (2.5 * diem_nodiac)
            if tong_diem > 0.0:
                ung_vien_co_diem.append((tong_diem, parent))

        # Sắp xếp theo điểm giảm dần (reverse=True); lambda lấy phần tử đầu tiên (tong_diem) của mỗi tuple
        ung_vien_co_diem.sort(key=lambda cap: cap[0], reverse=True)

        # Cú pháp [:limit] cắt lấy tối đa limit kết quả cao điểm nhất
        ket_qua: list[dict[str, Any]] = []
        for diem, parent in ung_vien_co_diem[:limit]:
            ban_sao = copy.deepcopy(parent)
            # Lưu điểm tạm vào trường phụ ngoài payload Qdrant để trả riêng cho kết quả tool
            ban_sao["_search_score"] = round(diem, 4)
            ket_qua.append(ban_sao)

        self.call_history.append(
            {
                "tool": "search_existing_chunks_hybrid",
                "args": {"query": query, "law_code_filter": law_code_filter, "limit": limit},
                "matched_count": len(ket_qua),
                # List comprehension lấy danh sách chunk_id tìm được để lưu log kiểm thử
                "matched_ids": [item["chunk_id"] for item in ket_qua],
            }
        )
        return ket_qua

    def get_by_id(self, chunk_id: str) -> dict[str, Any] | None:
        """Đọc trọn vẹn 13 field của 1 Parent Chunk theo chunk_id (O(1))."""
        tim_thay = self.parents.get(chunk_id)
        self.call_history.append(
            {
                "tool": "get_chunk_full_text",
                "args": {"chunk_id": chunk_id},
                "found": tim_thay is not None,
            }
        )
        if tim_thay is None:
            return None
        return copy.deepcopy(tim_thay)

    def has_parent(self, chunk_id: str) -> bool:
        """Kiểm tra nhanh 1 Parent Chunk có tồn tại trong kho không (không ghi vào tool call_history)."""
        return chunk_id in self.parents

    def point_exists(self, chunk_id: str) -> bool:
        """Kiểm tra một điểm bất kỳ (Parent hoặc Semantic) có đang tồn tại trong kho RAM không."""
        return (chunk_id in self.parents) or (chunk_id in self.semantics)

    def get_parent_silent(self, chunk_id: str) -> dict[str, Any] | None:
        """Đọc Parent Chunk nội bộ (cho validator/applier, không tính là lượt gọi tool của DeepSeek)."""
        tim_thay = self.parents.get(chunk_id)
        if tim_thay is None:
            return None
        return copy.deepcopy(tim_thay)

    def find_by_sha256(self, content_sha256: str) -> dict[str, Any] | None:
        """Tìm xem đã có Parent Chunk nào mang y hệt mã băm SHA-256 này chưa."""
        for parent in self.parents.values():
            if parent.get("content_sha256") == content_sha256:
                return copy.deepcopy(parent)
        return None

    def list_by_law_code(self, law_code: str, include_expired: bool = False) -> list[dict[str, Any]]:
        """Liệt kê toàn bộ Parent Chunk thuộc đúng 1 số hiệu văn bản (nội bộ, dùng cho full_law expiry)."""
        law_slug = chuan_hoa_so_hieu_thanh_slug(law_code)
        ket_qua: list[dict[str, Any]] = []
        for parent in self.parents.values():
            if not include_expired and parent.get("status") == "expired":
                continue
            if self._chunk_thuoc_luat(parent, law_slug):
                ket_qua.append(copy.deepcopy(parent))
        # Sắp xếp theo vị trí xuất hiện trong tài liệu gốc
        ket_qua.sort(key=lambda item: (int(item.get("char_start", 0)), str(item.get("chunk_id", ""))))
        return ket_qua

    def list_children_semantics(self, parent_chunk_id: str) -> list[dict[str, Any]]:
        """Lấy toàn bộ Semantic Chunk con có parent_chunk_id khớp với Parent đang xét."""
        ket_qua: list[dict[str, Any]] = []
        for sem in self.semantics.values():
            if sem.get("parent_chunk_id") == parent_chunk_id:
                ket_qua.append(copy.deepcopy(sem))
        return ket_qua

    def find_incoming_replacements(self, target_chunk_id: str) -> list[dict[str, Any]]:
        """Tìm các chunk đời cũ hơn đang có replaced_by_chunk_id trỏ vào target_chunk_id."""
        ket_qua: list[dict[str, Any]] = []
        for parent in self.parents.values():
            if parent.get("replaced_by_chunk_id") == target_chunk_id:
                ket_qua.append(copy.deepcopy(parent))
        return ket_qua

    def upsert_chunks(
        self,
        parent_chunks: list[dict[str, Any]],
        semantic_chunks: list[dict[str, Any]],
    ) -> dict[str, int]:
        """Ghi mới / cập nhật lô Parent (13 field) và Semantic (5 field) vào bộ nhớ RAM Mock."""
        # Kiểm định cứng trước khi nạp để đảm bảo tuyệt đối không lọt field thừa
        for p in parent_chunks:
            if set(p.keys()) != PARENT_REQUIRED_KEYS:
                raise ValueError(f"Parent {p.get('chunk_id')} sai schema 13 field.")
            self.parents[p["chunk_id"]] = copy.deepcopy(p)

        for s in semantic_chunks:
            if set(s.keys()) != SEMANTIC_REQUIRED_KEYS:
                raise ValueError(f"Semantic {s.get('chunk_id')} sai schema 5 field.")
            self.semantics[s["chunk_id"]] = copy.deepcopy(s)

        return {"upserted_parents": len(parent_chunks), "upserted_semantics": len(semantic_chunks)}

    def update_payload(self, chunk_id: str, payload_patch: dict[str, Any], is_semantic: bool = False) -> None:
        """Cập nhật một phần trường payload (tương đương Qdrant set_payload, tốn $0 re-embed)."""
        kho = self.semantics if is_semantic else self.parents  # Chọn bảng Semantic hoặc Parent theo cờ
        if chunk_id not in kho:
            raise KeyError(f"Không tìm thấy chunk_id để set_payload: {chunk_id}")

        khoa_hop_le = SEMANTIC_REQUIRED_KEYS if is_semantic else PARENT_REQUIRED_KEYS  # Cấm thêm khóa lạ
        for khoa, gia_tri in payload_patch.items():
            if khoa not in khoa_hop_le:
                raise ValueError(f"Cấm thêm field ngoài hợp đồng vào {chunk_id}: {khoa}")
            kho[chunk_id][khoa] = copy.deepcopy(gia_tri)

    def delete_chunks(self, chunk_ids: list[str]) -> int:
        """Xóa các chunk theo danh sách chunk_id (chỉ dùng khi chạy rollback nguyên lô theo batch_id)."""
        so_da_xoa = 0
        for cid in chunk_ids:
            if cid in self.parents:
                del self.parents[cid]
                so_da_xoa += 1
            if cid in self.semantics:
                del self.semantics[cid]
                so_da_xoa += 1
        return so_da_xoa

    def find_form_by_sha256(self, content_sha256: str) -> dict[str, Any] | None:
        """Kiểm tra trong kho biểu mẫu RAM xem đã có mẫu đơn trùng SHA-256 này chưa."""
        for form in self.forms.values():
            if form.get("content_sha256") == content_sha256:
                return copy.deepcopy(form)
        return None

    def upsert_form_chunks(self, form_chunks: list[dict[str, Any]]) -> dict[str, int]:
        """Ghi mới / cập nhật lô Biểu mẫu (16 field) vào kho biểu mẫu RAM tách biệt hoàn toàn kho luật."""
        for form in form_chunks:
            if set(form.keys()) != FORM_REQUIRED_KEYS:
                raise ValueError(f"Biểu mẫu {form.get('chunk_id')} sai schema 16 field.")
            self.forms[form["chunk_id"]] = copy.deepcopy(form)
        return {"upserted_forms": len(form_chunks)}

    def delete_form_chunks(self, form_ids: list[str]) -> int:
        """Xóa các biểu mẫu theo danh sách chunk_id (phục vụ rollback nguyên lô)."""
        so_da_xoa = 0
        for cid in form_ids:
            if cid in self.forms:
                del self.forms[cid]
                so_da_xoa += 1
        return so_da_xoa


class QdrantChunkStore:
    """Kho Chunk kết nối trực tiếp Qdrant Docker thật (edu_law_bge_m3 + edu_form_templates_bge_m3)."""

    def __init__(
        self,
        qdrant_url: str,
        collection_name: str = "edu_law_bge_m3",
        dense_vector_name: str = "dense",
        sparse_vector_name: str = "bm25",
        embedding_config: dict[str, Any] | None = None,
        upsert_batch_size: int = 64,
        form_collection_name: str = "edu_form_templates_bge_m3",
    ):
        """Khởi tạo kết nối QdrantChunkStore với cấu hình collection luật, biểu mẫu và kích thước lô upsert."""
        from qdrant_client import QdrantClient

        self.is_mock = False
        self.qdrant_url = qdrant_url
        self.collection_name = collection_name
        self.form_collection_name = form_collection_name
        self.dense_vector_name = dense_vector_name
        self.sparse_vector_name = sparse_vector_name
        self.embedding_config = embedding_config or {}  # Toán tử 'or {}' dùng dict rỗng khi chưa truyền cấu hình nhúng
        self.upsert_batch_size = max(1, int(upsert_batch_size))
        self.client = QdrantClient(url=qdrant_url, timeout=30)
        self.call_history: list[dict[str, Any]] = []

    def _scroll_parents(self, include_expired: bool = False) -> list[dict[str, Any]]:
        """Đọc danh sách Parent Chunk từ Qdrant (lọc các điểm KHÔNG có trường parent_chunk_id)."""
        from qdrant_client.models import FieldCondition, Filter, IsEmptyCondition, MatchValue, PayloadField

        # Parent Chunk luôn có 13 field và KHÔNG có trường parent_chunk_id
        dieu_kien_must = [IsEmptyCondition(is_empty=PayloadField(key="parent_chunk_id"))]
        dieu_kien_must_not = []
        if not include_expired:
            dieu_kien_must_not.append(FieldCondition(key="status", match=MatchValue(value="expired")))

        bo_loc = Filter(must=dieu_kien_must, must_not=dieu_kien_must_not)
        ket_qua: list[dict[str, Any]] = []
        offset = None

        while True:
            cac_diem, offset = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=bo_loc,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for diem in cac_diem:
                if diem.payload:
                    ket_qua.append(dict(diem.payload))
            if offset is None:
                break

        return ket_qua

    def _chunk_thuoc_luat(self, parent: dict[str, Any], law_slug: str) -> bool:
        """Kiểm tra chính xác 1 Parent Chunk có đúng thuộc văn bản mang số hiệu law_slug hay không."""
        return _chunk_thuoc_luat_chinh_xac(parent, law_slug)

    def find_exact(
        self,
        law_code: str,
        article_no: str | None = None,
        clause_no: str | None = None,
        include_expired: bool = False,
    ) -> list[dict[str, Any]]:
        """Tra cứu chính xác các Parent Chunk trên Qdrant theo số hiệu văn bản, số Điều và số Khoản."""
        law_slug = chuan_hoa_so_hieu_thanh_slug(law_code)
        dieu_tim = _chuan_hoa_so_dieu_input(article_no)
        khoan_tim = _chuan_hoa_so_khoan_input(clause_no)

        ket_qua: list[dict[str, Any]] = []
        for parent in self._scroll_parents(include_expired=include_expired):
            if not self._chunk_thuoc_luat(parent, law_slug):
                continue
            dieu_p, khoan_p = _tach_so_dieu_khoan_tu_title(str(parent.get("law_clause_title") or ""))
            if dieu_tim is not None and dieu_p != dieu_tim:
                continue
            if khoan_tim is not None and khoan_p is not None and khoan_p != khoan_tim:
                continue
            ket_qua.append(parent)

        ket_qua.sort(key=lambda item: (int(item.get("char_start", 0)), str(item.get("chunk_id", ""))))
        self.call_history.append(
            {
                "tool": "find_existing_chunk_exact",
                "args": {"law_code": law_code, "article_no": article_no, "clause_no": clause_no},
                "matched_count": len(ket_qua),
            }
        )
        return ket_qua

    def search_hybrid(
        self,
        query: str,
        law_code_filter: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Truy vấn Qdrant bằng Sparse BM25 (+ Dense bge-m3 nếu có cấu hình embedding) với bộ lọc status != expired."""
        from qdrant_client.models import (
            FieldCondition,
            Filter,
            Fusion,
            FusionQuery,
            IsEmptyCondition,
            MatchValue,
            PayloadField,
            Prefetch,
            SparseVector,
        )

        bo_loc = Filter(
            must=[IsEmptyCondition(is_empty=PayloadField(key="parent_chunk_id"))],
            must_not=[FieldCondition(key="status", match=MatchValue(value="expired"))],
        )
        q_sparse = ma_hoa_bm25_sparse(query, is_query=True)
        sparse_vec = SparseVector(indices=q_sparse["indices"], values=q_sparse["values"])

        # Thử nhúng Dense bằng OpenRouter bge-m3 nếu đã truyền cấu hình embedding và có OPENROUTER_API_KEY
        dense_vec: list[float] | None = None
        api_key = os.getenv(str(self.embedding_config.get("api_key_env", "OPENROUTER_API_KEY")), "").strip()
        if self.embedding_config and api_key:
            from ingest_qdrant import goi_openrouter_embedding_batch

            dense_vec = goi_openrouter_embedding_batch([query], self.embedding_config, api_key)[0]

        gioi_han_truy = limit * 4 if law_code_filter else limit  # Lấy dư nếu cần lọc lại theo số hiệu luật
        if dense_vec is not None:
            phan_hoi = self.client.query_points(
                collection_name=self.collection_name,
                prefetch=[
                    Prefetch(query=dense_vec, using=self.dense_vector_name, filter=bo_loc, limit=gioi_han_truy),
                    Prefetch(query=sparse_vec, using=self.sparse_vector_name, filter=bo_loc, limit=gioi_han_truy),
                ],
                query=FusionQuery(fusion=Fusion.RRF),
                limit=gioi_han_truy,
                with_payload=True,
            )
        else:
            phan_hoi = self.client.query_points(
                collection_name=self.collection_name,
                query=sparse_vec,
                using=self.sparse_vector_name,
                query_filter=bo_loc,
                limit=gioi_han_truy,
                with_payload=True,
            )

        law_slug = chuan_hoa_so_hieu_thanh_slug(law_code_filter) if law_code_filter else None
        ket_qua: list[dict[str, Any]] = []
        for diem in phan_hoi.points:
            if not diem.payload:
                continue
            payload = dict(diem.payload)
            if law_slug is not None and not self._chunk_thuoc_luat(payload, law_slug):
                continue
            payload["_search_score"] = round(float(diem.score), 4)
            ket_qua.append(payload)
            if len(ket_qua) >= limit:
                break

        self.call_history.append(
            {
                "tool": "search_existing_chunks_hybrid",
                "args": {"query": query, "law_code_filter": law_code_filter, "limit": limit},
                "matched_count": len(ket_qua),
            }
        )
        return ket_qua

    def get_by_id(self, chunk_id: str) -> dict[str, Any] | None:
        """Tra cứu O(1) trọn vẹn 13 field của 1 Parent Chunk trên Qdrant qua UUIDv5 (loại trừ Semantic)."""
        point_id = tao_uuid5_tu_chunk_id(chunk_id)
        cac_diem = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id],
            with_payload=True,
            with_vectors=False,
        )
        # Kiểm tra đúng là Parent Chunk (không có parent_chunk_id) để không trả nhầm Semantic Chunk
        found = bool(cac_diem and _la_parent_payload(cac_diem[0].payload))
        self.call_history.append({"tool": "get_chunk_full_text", "args": {"chunk_id": chunk_id}, "found": found})
        # Nếu không tồn tại hoặc là Semantic Chunk thì trả về None
        if not found:
            return None
        return dict(cac_diem[0].payload)

    def has_parent(self, chunk_id: str) -> bool:
        """Kiểm tra 1 Parent Chunk có tồn tại trên Qdrant không (đọc payload để không nhận nhầm Semantic)."""
        point_id = tao_uuid5_tu_chunk_id(chunk_id)
        cac_diem = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id],
            with_payload=True,
            with_vectors=False,
        )
        return bool(cac_diem and _la_parent_payload(cac_diem[0].payload))

    def point_exists(self, chunk_id: str) -> bool:
        """Kiểm tra điểm bất kỳ (Parent hoặc Semantic) có tồn tại trên Qdrant không (phục vụ rollback set_payload)."""
        point_id = tao_uuid5_tu_chunk_id(chunk_id)
        cac_diem = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id],
            with_payload=False,
            with_vectors=False,
        )
        return len(cac_diem) > 0

    def get_parent_silent(self, chunk_id: str) -> dict[str, Any] | None:
        """Đọc Parent Chunk nội bộ từ Qdrant (loại trừ Semantic Chunk, không ghi call_history)."""
        point_id = tao_uuid5_tu_chunk_id(chunk_id)
        cac_diem = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id],
            with_payload=True,
            with_vectors=False,
        )
        # Chỉ trả về nếu điểm tồn tại và đúng là Parent Chunk (parent_chunk_id is None)
        if not cac_diem or not _la_parent_payload(cac_diem[0].payload):
            return None
        return dict(cac_diem[0].payload)

    def find_by_sha256(self, content_sha256: str) -> dict[str, Any] | None:
        """Kiểm tra trên Qdrant xem đã có Parent Chunk nào mang y hệt mã băm SHA-256 này chưa."""
        from qdrant_client.models import FieldCondition, Filter, IsEmptyCondition, MatchValue, PayloadField

        bo_loc = Filter(
            must=[
                IsEmptyCondition(is_empty=PayloadField(key="parent_chunk_id")),
                FieldCondition(key="content_sha256", match=MatchValue(value=content_sha256)),
            ]
        )
        cac_diem, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=bo_loc,
            limit=1,
            with_payload=True,
            with_vectors=False,
        )
        if cac_diem and cac_diem[0].payload:
            return dict(cac_diem[0].payload)
        return None

    def list_by_law_code(self, law_code: str, include_expired: bool = False) -> list[dict[str, Any]]:
        """Liệt kê toàn bộ Parent Chunk thuộc đúng 1 số hiệu văn bản trên Qdrant."""
        law_slug = chuan_hoa_so_hieu_thanh_slug(law_code)
        ket_qua = [p for p in self._scroll_parents(include_expired=include_expired) if self._chunk_thuoc_luat(p, law_slug)]
        ket_qua.sort(key=lambda item: (int(item.get("char_start", 0)), str(item.get("chunk_id", ""))))
        return ket_qua

    def list_children_semantics(self, parent_chunk_id: str) -> list[dict[str, Any]]:
        """Lấy toàn bộ Semantic Chunk con của 1 Parent trên Qdrant thông qua payload index parent_chunk_id."""
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        bo_loc = Filter(must=[FieldCondition(key="parent_chunk_id", match=MatchValue(value=parent_chunk_id))])
        ket_qua: list[dict[str, Any]] = []
        offset = None
        while True:
            cac_diem, offset = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=bo_loc,
                limit=128,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for diem in cac_diem:
                if diem.payload:
                    ket_qua.append(dict(diem.payload))
            if offset is None:
                break
        return ket_qua

    def find_incoming_replacements(self, target_chunk_id: str) -> list[dict[str, Any]]:
        """Tìm các chunk đời cũ hơn đang trỏ replaced_by_chunk_id tới target_chunk_id trên Qdrant."""
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        bo_loc = Filter(must=[FieldCondition(key="replaced_by_chunk_id", match=MatchValue(value=target_chunk_id))])
        cac_diem, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=bo_loc,
            limit=64,
            with_payload=True,
            with_vectors=False,
        )
        # List comprehension lấy payload các điểm tìm được
        return [dict(diem.payload) for diem in cac_diem if diem.payload]

    def upsert_chunks(
        self,
        parent_chunks: list[dict[str, Any]],
        semantic_chunks: list[dict[str, Any]],
    ) -> dict[str, int]:
        """Nhúng OpenRouter baai/bge-m3 + BM25 rồi upsert hàng loạt lên Qdrant thật."""
        from ingest_qdrant import goi_openrouter_embedding_batch
        from qdrant_client.models import PointStruct, SparseVector

        tat_ca: list[tuple[dict[str, Any], bool]] = []
        ban_do_parent: dict[str, dict[str, Any]] = {}
        for p in parent_chunks:
            if set(p.keys()) != PARENT_REQUIRED_KEYS:
                raise ValueError(f"Parent {p.get('chunk_id')} sai schema 13 field.")
            tat_ca.append((p, False))
            ban_do_parent[p["chunk_id"]] = p
        for s in semantic_chunks:
            if set(s.keys()) != SEMANTIC_REQUIRED_KEYS:
                raise ValueError(f"Semantic {s.get('chunk_id')} sai schema 5 field.")
            tat_ca.append((s, True))

        if not tat_ca:
            return {"upserted_parents": 0, "upserted_semantics": 0}

        api_key = os.getenv(str(self.embedding_config.get("api_key_env", "OPENROUTER_API_KEY")), "").strip()
        if not api_key:
            raise RuntimeError("Thiếu OPENROUTER_API_KEY để nhúng chunk mới lên Qdrant thật.")

        # Tạo chuỗi đầu vào vector sạch (gỡ <!-- Trang N -->, không sửa payload['text'] gốc)
        chuoi_nhung: list[str] = []
        for chunk, la_sem in tat_ca:
            if la_sem:
                pid = str(chunk.get("parent_chunk_id") or "")
                parent_goc = ban_do_parent.get(pid) or self.get_parent_silent(pid) or {}
                chuoi_nhung.append(
                    tao_chuoi_dau_vao_vector(
                        original_law_name=str(parent_goc.get("original_law_name") or ""),
                        law_clause_title=str(parent_goc.get("law_clause_title") or ""),
                        text=str(chunk.get("text") or ""),
                    )
                )
            else:
                chuoi_nhung.append(
                    tao_chuoi_dau_vao_vector(
                        original_law_name=str(chunk.get("original_law_name") or ""),
                        law_clause_title=str(chunk.get("law_clause_title") or ""),
                        text=str(chunk.get("text") or ""),
                    )
                )

        # Nhúng và upsert theo lô để an toàn khi nạp văn bản có nhiều điều khoản
        # Toán tử 'or' ưu tiên batch_size từ embedding_config, sau đó tới upsert_batch_size rồi mặc định 64
        batch_size = max(1, int(self.embedding_config.get("batch_size") or getattr(self, "upsert_batch_size", 64) or 64))
        for chi_so in range(0, len(tat_ca), batch_size):
            # Cú pháp [chi_so : chi_so + batch_size] lấy đúng 1 lô phần tử liên tiếp
            lo_item = tat_ca[chi_so : chi_so + batch_size]
            lo_text = chuoi_nhung[chi_so : chi_so + batch_size]
            vectors_dense = goi_openrouter_embedding_batch(lo_text, self.embedding_config, api_key)
            cac_diem: list[PointStruct] = []
            for (chunk, _), vec_dense, van_ban_vec in zip(lo_item, vectors_dense, lo_text):
                s_sparse = ma_hoa_bm25_sparse(van_ban_vec, is_query=False)
                cac_diem.append(
                    PointStruct(
                        id=tao_uuid5_tu_chunk_id(chunk["chunk_id"]),
                        vector={
                            self.dense_vector_name: vec_dense,
                            self.sparse_vector_name: SparseVector(
                                indices=s_sparse["indices"],
                                values=s_sparse["values"],
                            ),
                        },
                        payload=chunk,
                    )
                )
            self.client.upsert(collection_name=self.collection_name, points=cac_diem, wait=True)

        return {"upserted_parents": len(parent_chunks), "upserted_semantics": len(semantic_chunks)}

    def update_payload(self, chunk_id: str, payload_patch: dict[str, Any], is_semantic: bool = False) -> None:
        """Gọi Qdrant set_payload() cập nhật trực tiếp metadata mà tốn $0 re-embed."""
        khoa_hop_le = SEMANTIC_REQUIRED_KEYS if is_semantic else PARENT_REQUIRED_KEYS
        for khoa in payload_patch.keys():
            if khoa not in khoa_hop_le:
                raise ValueError(f"Cấm thêm field ngoài hợp đồng vào {chunk_id}: {khoa}")

        self.client.set_payload(
            collection_name=self.collection_name,
            payload=payload_patch,
            points=[tao_uuid5_tu_chunk_id(chunk_id)],
            wait=True,
        )

    def delete_chunks(self, chunk_ids: list[str]) -> int:
        """Xóa danh sách điểm trên Qdrant theo chunk_id (chỉ dùng cho rollback nguyên lô)."""
        if not chunk_ids:
            return 0
        from qdrant_client.models import PointIdsList

        # List comprehension chuyển từng chunk_id sang UUIDv5 Point ID
        cac_uuid = [tao_uuid5_tu_chunk_id(cid) for cid in chunk_ids]
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=PointIdsList(points=cac_uuid),
            wait=True,
        )
        return len(cac_uuid)

    def _dam_bao_collection_bieu_mau(self) -> None:
        """Tự khởi tạo collection `edu_form_templates_bge_m3` nếu chưa tồn tại trên Qdrant Docker."""
        if self.client.collection_exists(self.form_collection_name):
            return
        from ingest_qdrant import khoi_tao_collection_bieu_mau

        cau_hinh_tam = {
            "qdrant": {
                "form_collection_name": self.form_collection_name,
                "dense_vector_name": self.dense_vector_name,
                "sparse_vector_name": self.sparse_vector_name,
            },
            "embedding": {
                "dimensions": int(self.embedding_config.get("dimensions", 1024)),
            },
        }
        khoi_tao_collection_bieu_mau(self.client, cau_hinh_tam, recreate=False)

    def find_form_by_sha256(self, content_sha256: str) -> dict[str, Any] | None:
        """Kiểm tra trên collection biểu mẫu xem đã có mẫu đơn trùng SHA-256 này chưa."""
        if not self.client.collection_exists(self.form_collection_name):
            return None
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        bo_loc = Filter(must=[FieldCondition(key="content_sha256", match=MatchValue(value=content_sha256))])
        cac_diem, _ = self.client.scroll(
            collection_name=self.form_collection_name,
            scroll_filter=bo_loc,
            limit=1,
            with_payload=True,
            with_vectors=False,
        )
        if cac_diem and cac_diem[0].payload:
            return dict(cac_diem[0].payload)
        return None

    def upsert_form_chunks(self, form_chunks: list[dict[str, Any]]) -> dict[str, int]:
        """Nhúng OpenRouter baai/bge-m3 + BM25 rồi upsert biểu mẫu vào collection riêng `edu_form_templates_bge_m3`."""
        if not form_chunks:
            return {"upserted_forms": 0}
        from ingest_qdrant import goi_openrouter_embedding_batch
        from qdrant_client.models import PointStruct, SparseVector

        for form in form_chunks:
            if set(form.keys()) != FORM_REQUIRED_KEYS:
                raise ValueError(f"Biểu mẫu {form.get('chunk_id')} sai schema 16 field.")

        self._dam_bao_collection_bieu_mau()
        api_key = os.getenv(str(self.embedding_config.get("api_key_env", "OPENROUTER_API_KEY")), "").strip()
        if not api_key:
            raise RuntimeError("Thiếu OPENROUTER_API_KEY để nhúng biểu mẫu mới lên Qdrant thật.")

        chuoi_nhung = [tao_chuoi_dau_vao_vector_form(f) for f in form_chunks]  # Tạo chuỗi sạch bỏ dấu chấm dài
        batch_size = max(1, int(self.embedding_config.get("batch_size") or getattr(self, "upsert_batch_size", 64) or 64))
        for chi_so in range(0, len(form_chunks), batch_size):
            lo_form = form_chunks[chi_so : chi_so + batch_size]
            lo_text = chuoi_nhung[chi_so : chi_so + batch_size]
            vectors_dense = goi_openrouter_embedding_batch(lo_text, self.embedding_config, api_key)
            cac_diem: list[PointStruct] = []
            for form, vec_dense, van_ban_vec in zip(lo_form, vectors_dense, lo_text):
                s_sparse = ma_hoa_bm25_sparse(van_ban_vec, is_query=False)
                cac_diem.append(
                    PointStruct(
                        id=tao_uuid5_tu_chunk_id(form["chunk_id"]),
                        vector={
                            self.dense_vector_name: vec_dense,
                            self.sparse_vector_name: SparseVector(
                                indices=s_sparse["indices"],
                                values=s_sparse["values"],
                            ),
                        },
                        payload=form,
                    )
                )
            self.client.upsert(collection_name=self.form_collection_name, points=cac_diem, wait=True)

        return {"upserted_forms": len(form_chunks)}

    def delete_form_chunks(self, form_ids: list[str]) -> int:
        """Xóa các biểu mẫu theo danh sách chunk_id trong collection biểu mẫu (khi rollback nguyên lô)."""
        if not form_ids or not self.client.collection_exists(self.form_collection_name):
            return 0
        from qdrant_client.models import PointIdsList

        cac_uuid = [tao_uuid5_tu_chunk_id(cid) for cid in form_ids]  # Chuyển từng form chunk_id sang UUIDv5
        self.client.delete(
            collection_name=self.form_collection_name,
            points_selector=PointIdsList(points=cac_uuid),
            wait=True,
        )
        return len(cac_uuid)
