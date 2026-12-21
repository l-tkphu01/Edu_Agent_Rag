"""Định nghĩa đúng 4 LangChain Tools Read-Only + Propose cho DeepSeek tự chọn gọi.

Nguyên tắc bảo mật cốt lõi:
- DeepSeek KHÔNG có bất kỳ tool nào được quyền ghi, sửa hoặc xóa trên Qdrant.
- 3 tool đầu chỉ phục vụ tra cứu kho hiện tại (find_existing_chunk_exact,
  search_existing_chunks_hybrid, get_chunk_full_text).
- Tool thứ 4 (submit_update_actions) chỉ nhận JSON kế hoạch, kiểm định cấu trúc
  sơ bộ và trả lỗi ngay nếu thiếu trường bắt buộc để DeepSeek tự sửa.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

# Thêm thư mục gốc dự án vào sys.path để tái sử dụng helper parse_iso_date_strict dùng chung
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from agent_node.backend_utils import parse_iso_date_strict


# Danh sách 6 loại hành động duy nhất được phép trong hợp đồng đặc tả Mục 5
ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {
        "INSERT_NEW",
        "REPLACE_FULL_ARTICLE",
        "AMEND_PARTIAL_ATTACH_REF",
        "EXPIRE_EXISTING",
        "DEFER_PENDING_EFFECTIVE",
        "SKIP_DUPLICATE",
    }
)


class FindExactArgs(BaseModel):
    """Lược đồ tham số cho tool find_existing_chunk_exact."""

    law_code: str = Field(
        description="Số hiệu văn bản luật cần tìm (VD: '05/2025/TT-BGDĐT', '41/2024/QH15', '142/2025/NĐ-CP', '29/2024/TT-BGDĐT')."
    )
    article_no: str | None = Field(
        default=None,
        description="Số Điều cần tìm (VD: '6', '12', '35', '66'). Để null nếu muốn kiểm tra toàn bộ văn bản (VD: khi thay thế cả Thông tư/Nghị định).",
    )
    clause_no: str | None = Field(
        default=None,
        description="Số Khoản cụ thể nếu cần (VD: '3', '4'). Để null nếu muốn lấy nguyên Điều hoặc toàn bộ các Khoản của Điều đó.",
    )


class SearchHybridArgs(BaseModel):
    """Lược đồ tham số cho tool search_existing_chunks_hybrid."""

    query: str = Field(
        description="Từ khóa hoặc mô tả ngắn nội dung quy định cũ cần tìm (nên gồm tên chủ đề và cụm từ khóa pháp lý)."
    )
    law_code_filter: str | None = Field(
        default=None,
        description="Số hiệu văn bản luật để thu hẹp phạm vi tìm kiếm (tùy chọn, để null nếu không chắc số hiệu).",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Số lượng chunk cũ tối đa trả về (mặc định 5, tối đa 10).",
    )


class GetChunkFullTextArgs(BaseModel):
    """Lược đồ tham số cho tool get_chunk_full_text."""

    chunk_id: str = Field(
        description="Mã chunk_id chính xác của Parent Chunk cũ cần đọc trọn nội dung (lấy từ kết quả của 2 tool tra cứu)."
    )


class OldChunkPayloadPatchModel(BaseModel):
    """Bản vá metadata dự kiến áp dụng lên chunk cũ (chỉ dùng các trường trong hợp đồng 13 field)."""

    status: Literal["active", "amended", "expired"] | None = Field(
        default=None,
        description="Trạng thái mới cho chunk cũ: 'amended' (thay toàn bộ Điều), 'active' (sửa 1 phần Khoản/Điểm), 'expired' (bãi bỏ/thay thế hết hiệu lực).",
    )
    replaced_by_chunk_id: str | None = Field(
        default=None,
        description="Chỉ điền new_chunk_id khi action là REPLACE_FULL_ARTICLE. Để null với AMEND_PARTIAL_ATTACH_REF hoặc EXPIRE_EXISTING.",
    )
    add_law_references: list[str] = Field(
        default_factory=list,
        description="Danh sách chunk_id mới cần gắn thêm vào trường law_references của chunk cũ (bắt buộc khi action là AMEND_PARTIAL_ATTACH_REF).",
    )


class UpdateActionModel(BaseModel):
    """Cấu trúc 1 hành động cập nhật chuẩn hóa theo Mục 5 tài liệu đặc tả."""

    action: Literal[
        "INSERT_NEW",
        "REPLACE_FULL_ARTICLE",
        "AMEND_PARTIAL_ATTACH_REF",
        "EXPIRE_EXISTING",
        "DEFER_PENDING_EFFECTIVE",
        "SKIP_DUPLICATE",
    ] = Field(description="Loại hành động chuẩn hóa trong danh mục 6 loại.")
    new_chunk_id: str = Field(
        description="Mã chunk_id của Parent Chunk mới đang phân tích (lấy nguyên văn từ thẻ <legal_document>)."
    )
    target_old_chunk_ids: list[str] = Field(
        default_factory=list,
        description="Danh sách chunk_id cũ có thật trong kho bị tác động (chỉ lấy từ kết quả tool đã gọi; để [] nếu INSERT_NEW hoặc văn bản cũ không có trong kho).",
    )
    target_law_code: str | None = Field(
        default=None,
        description="Số hiệu văn bản cũ bị tác động (VD: '05/2025/TT-BGDĐT', '293/2025/NĐ-CP').",
    )
    expiry_scope: Literal["full_law", "specific_articles"] | None = Field(
        default=None,
        description="Bắt buộc với EXPIRE_EXISTING và DEFER_PENDING_EFFECTIVE: 'full_law' nếu thay thế/hết hiệu lực cả văn bản, 'specific_articles' nếu bãi bỏ đích danh từng Điều.",
    )
    effective_date: str | None = Field(
        default=None,
        description="Ngày hiệu lực thi hành dạng YYYY-MM-DD (VD: '2026-11-30', '2027-01-01').",
    )
    old_chunk_payload_patch: OldChunkPayloadPatchModel = Field(
        default_factory=OldChunkPayloadPatchModel,
        description="Các thay đổi dự kiến áp dụng lên metadata của chunk cũ.",
    )
    confidence: float = Field(
        default=0.9,
        ge=0.0,
        le=1.0,
        description="Độ tự tin từ 0.0 đến 1.0.",
    )
    reason: str = Field(
        description="Giải thích ngắn gọn bằng tiếng Việt nêu rõ căn cứ Điều/Khoản và lý do chọn action này."
    )


class SubmitUpdateActionsArgs(BaseModel):
    """Lược đồ tham số cho tool submit_update_actions."""

    actions: list[UpdateActionModel] = Field(
        description="Danh sách toàn bộ các hành động cập nhật sau khi đã tra cứu và đối chiếu xong."
    )


def _cat_xem_truoc(van_ban: str | None, do_dai: int = 280) -> str:
    """Cắt ngắn nội dung chunk để kết quả trả về cho LLM gọn, tiết kiệm token (an toàn cả khi None)."""
    # Toán tử 'or ""' chuyển None thành chuỗi rỗng trước khi chuẩn hóa khoảng trắng
    sach = re.sub(r"\s+", " ", str(van_ban or "")).strip()
    # Nếu chuỗi đã ngắn hơn hoặc bằng giới hạn thì trả nguyên văn
    if len(sach) <= do_dai:
        return sach
    # Cú pháp [:do_dai] lấy từ ký tự đầu tiên (vị trí 0) đến trước vị trí do_dai
    return sach[:do_dai] + "..."


def tao_bo_tools_cho_deepseek(
    store: Any,
    kho_ket_qua_tam: dict[str, Any] | None = None,
) -> list[StructuredTool]:
    """Khởi tạo đúng 4 Tool LangChain gắn với một instance kho (Mock RAM hoặc Qdrant thật).

    Tham số:
        store: Đối tượng MockInMemoryChunkStore hoặc QdrantChunkStore.
        kho_ket_qua_tam: Dict nhỏ do graph tạo trong 1 lần chạy để hứng danh sách actions
                         hợp lệ mà DeepSeek vừa nộp qua submit_update_actions.
    """

    def _tool_find_existing_chunk_exact(
        law_code: str,
        article_no: str | None = None,
        clause_no: str | None = None,
    ) -> str:
        """Tra cứu chính xác các Parent Chunk cũ theo số hiệu văn bản, số Điều và số Khoản."""
        cac_chunk = store.find_exact(law_code=law_code, article_no=article_no, clause_no=clause_no)
        # Nếu tìm theo cả văn bản (article_no=None) thì chỉ trả tóm tắt tối đa 15 dòng đầu để tránh tràn ngữ cảnh
        tong_so = len(cac_chunk)
        # Cú pháp [:15] cắt lấy tối đa 15 phần tử đầu tiên của danh sách
        danh_sach_rut_gon = cac_chunk[:15]

        cac_muc: list[dict[str, Any]] = []
        for p in danh_sach_rut_gon:
            cac_muc.append(
                {
                    "chunk_id": p["chunk_id"],
                    "law_clause_title": p["law_clause_title"],
                    "original_law_name": p["original_law_name"],
                    "status": p["status"],
                    "issue_date": p["issue_date"],
                    "law_references": p.get("law_references", []),
                    "replaced_by_chunk_id": p.get("replaced_by_chunk_id"),
                    "text_preview": _cat_xem_truoc(p["text"], 260),
                }
            )

        ket_qua = {
            "found": tong_so > 0,
            "total_matched": tong_so,
            "returned_count": len(cac_muc),
            "note": (
                "Nếu có nhiều ứng viên cùng số Điều (VD: -parent và -v2-parent), hãy gọi get_chunk_full_text để đọc đầy đủ trước khi chọn."
                if tong_so > 1 and article_no is not None
                else ""
            ),
            "chunks": cac_muc,
        }
        return json.dumps(ket_qua, ensure_ascii=False)

    def _tool_search_existing_chunks_hybrid(
        query: str,
        law_code_filter: str | None = None,
        limit: int = 5,
    ) -> str:
        """Tìm kiếm gần nghĩa (Dense + BM25 / không dấu cho bản OCR) các Parent Chunk cũ đang hiệu lực."""
        cac_chunk = store.search_hybrid(query=query, law_code_filter=law_code_filter, limit=limit)
        cac_muc: list[dict[str, Any]] = []
        for p in cac_chunk:
            cac_muc.append(
                {
                    "chunk_id": p["chunk_id"],
                    "law_clause_title": p["law_clause_title"],
                    "original_law_name": p["original_law_name"],
                    "status": p["status"],
                    "score": p.get("_search_score", 0.0),
                    "text_preview": _cat_xem_truoc(p["text"], 280),
                }
            )
        return json.dumps({"found": len(cac_muc) > 0, "chunks": cac_muc}, ensure_ascii=False)

    def _tool_get_chunk_full_text(chunk_id: str) -> str:
        """Đọc trọn vẹn 13 field của 1 Parent Chunk cũ để đối chiếu sửa toàn bộ Điều hay sửa 1 phần."""
        p = store.get_by_id(chunk_id=chunk_id)
        if p is None:
            return json.dumps(
                {"found": False, "error": f"Không tồn tại chunk_id '{chunk_id}' trong kho hiện tại."},
                ensure_ascii=False,
            )
        return json.dumps({"found": True, "chunk": p}, ensure_ascii=False)

    def _tool_submit_update_actions(actions: list[dict[str, Any]]) -> str:
        """Nhận danh sách JSON hành động đề xuất, kiểm định sơ bộ và ghi nhận cho bước kiểm duyệt Human."""
        loi_so_bo: list[str] = []
        danh_sach_da_chuan: list[dict[str, Any]] = []

        for chi_so, muc in enumerate(actions):
            # Nếu Pydantic trả model instance thì đổi về dict thuần JSON-serializable
            muc_dict = muc.model_dump() if hasattr(muc, "model_dump") else dict(muc)
            loai = str(muc_dict.get("action") or "")
            new_cid = str(muc_dict.get("new_chunk_id") or "").strip()
            old_ids = list(muc_dict.get("target_old_chunk_ids") or [])

            if loai not in ALLOWED_ACTIONS:
                loi_so_bo.append(f"Action #{chi_so}: loại '{loai}' không hợp lệ.")
                continue

            if not new_cid:
                loi_so_bo.append(f"Action #{chi_so}: thiếu new_chunk_id.")
                continue

            # Kiểm tra các action tác động lên chunk cũ phải có target có thật trong kho
            if loai in ("REPLACE_FULL_ARTICLE", "AMEND_PARTIAL_ATTACH_REF"):
                if not old_ids:
                    loi_so_bo.append(
                        f"Action #{chi_so} ({loai} cho {new_cid}): bắt buộc phải có target_old_chunk_ids có thật trong kho."
                    )
                for oid in old_ids:
                    if not store.has_parent(oid):
                        loi_so_bo.append(
                            f"Action #{chi_so}: target_old_chunk_id '{oid}' KHÔNG tồn tại trong kho! Hãy tra lại bằng tool."
                        )

            if loai in ("EXPIRE_EXISTING", "DEFER_PENDING_EFFECTIVE"):
                scope = muc_dict.get("expiry_scope")
                target_law = str(muc_dict.get("target_law_code") or "").strip()
                if scope not in ("full_law", "specific_articles"):
                    loi_so_bo.append(
                        f"Action #{chi_so} ({loai}): bắt buộc chọn expiry_scope là 'full_law' hoặc 'specific_articles'."
                    )
                if scope == "full_law":
                    if not target_law:
                        loi_so_bo.append(f"Action #{chi_so} ({loai} full_law): thiếu target_law_code.")
                    elif len(store.list_by_law_code(target_law, include_expired=False)) == 0:
                        loi_so_bo.append(
                            f"Action #{chi_so}: văn bản '{target_law}' không có chunk active nào trong kho để tắt hiệu lực."
                        )
                elif scope == "specific_articles":
                    if not old_ids:
                        loi_so_bo.append(f"Action #{chi_so} ({loai} specific_articles): thiếu target_old_chunk_ids.")
                    for oid in old_ids:
                        if not store.has_parent(oid):
                            loi_so_bo.append(
                                f"Action #{chi_so}: target_old_chunk_id '{oid}' KHÔNG tồn tại trong kho!"
                            )

            # Kiểm tra nghiêm ngặt ngày hiệu lực trên lịch thật (YYYY-MM-DD); bắt buộc có với DEFER_PENDING_EFFECTIVE
            ngay_hl = muc_dict.get("effective_date")
            # Toán tử 'or ""' tránh None trước khi cắt khoảng trắng
            ngay_hl_str = str(ngay_hl or "").strip() if ngay_hl is not None else ""
            if loai == "DEFER_PENDING_EFFECTIVE" and not ngay_hl_str:
                loi_so_bo.append(
                    f"Action #{chi_so} (DEFER_PENDING_EFFECTIVE): bắt buộc phải có effective_date hợp lệ dạng YYYY-MM-DD."
                )
            elif ngay_hl_str:
                # Dùng parse_iso_date_strict chặn cả sai format lẫn ngày không có thật trên lịch (VD: 2026-13-45)
                try:
                    parse_iso_date_strict(ngay_hl_str)
                except ValueError:
                    loi_so_bo.append(
                        f"Action #{chi_so}: effective_date '{ngay_hl}' không hợp lệ (bắt buộc YYYY-MM-DD trên lịch thật)."
                    )

            danh_sach_da_chuan.append(muc_dict)

        # Nếu còn lỗi thì báo về cho DeepSeek tự sửa ngay trong vòng lặp tool-calling
        if loi_so_bo:
            return json.dumps(
                {
                    "accepted": False,
                    "errors": loi_so_bo,
                    "instruction": "Hãy sửa đúng các lỗi trên (không bịa chunk_id ngoài kho) rồi gọi lại submit_update_actions.",
                },
                ensure_ascii=False,
            )

        # Lưu kết quả hợp lệ vào kho tạm cục bộ nếu caller có truyền dict hứng kết quả
        if kho_ket_qua_tam is not None:
            kho_ket_qua_tam["submitted_actions"] = danh_sach_da_chuan
            kho_ket_qua_tam["submitted_ok"] = True
        return json.dumps(
            {
                "accepted": True,
                "action_count": len(danh_sach_da_chuan),
                "message": "Đã ghi nhận kế hoạch hành động hợp lệ. Bạn có thể kết thúc trả lời tóm tắt ngắn gọn.",
            },
            ensure_ascii=False,
        )

    # Trả về đúng 4 StructuredTool chuẩn LangChain để bind_tools() cho DeepSeek
    return [
        StructuredTool.from_function(
            func=_tool_find_existing_chunk_exact,
            name="find_existing_chunk_exact",
            description=(
                "Tra cứu chính xác các Parent Chunk cũ đang tồn tại trong kho theo số hiệu văn bản "
                "(VD: '05/2025/TT-BGDĐT', '41/2024/QH15', '142/2025/NĐ-CP'), số Điều (tùy chọn) và số Khoản (tùy chọn). "
                "Ưu tiên gọi tool này trước khi văn bản mới nêu rõ số hiệu luật."
            ),
            args_schema=FindExactArgs,
        ),
        StructuredTool.from_function(
            func=_tool_search_existing_chunks_hybrid,
            name="search_existing_chunks_hybrid",
            description=(
                "Tìm kiếm lai (BM25 + không dấu / Dense) các Parent Chunk cũ đang hiệu lực theo từ khóa nội dung. "
                "Dùng khi find_existing_chunk_exact không tìm thấy, hoặc văn bản cũ là bản OCR thiếu dấu, hoặc chỉ nhắc chủ đề."
            ),
            args_schema=SearchHybridArgs,
        ),
        StructuredTool.from_function(
            func=_tool_get_chunk_full_text,
            name="get_chunk_full_text",
            description=(
                "Đọc trọn vẹn 13 field và toàn bộ nội dung text của 1 Parent Chunk cũ theo chunk_id. "
                "BẮT BUỘC gọi khi có nhiều ứng viên cùng số Điều (VD -parent và -v2-parent) hoặc cần phân biệt sửa toàn bộ Điều hay sửa 1 phần Khoản/Điểm."
            ),
            args_schema=GetChunkFullTextArgs,
        ),
        StructuredTool.from_function(
            func=_tool_submit_update_actions,
            name="submit_update_actions",
            description=(
                "Nộp danh sách JSON các hành động cập nhật (UpdateAction) sau khi đã tra cứu xong. "
                "Mọi target_old_chunk_ids PHẢI có thật trong kho từ kết quả các tool tra cứu ở trên."
            ),
            args_schema=SubmitUpdateActionsArgs,
        ),
    ]
