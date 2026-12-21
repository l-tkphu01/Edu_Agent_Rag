"""Định nghĩa State chuẩn LangGraph (TypedDict + Annotated reducer) cho agent_update_chunk.

Tuân thủ RULES.md Mục 2.1:
- Toàn bộ khóa trong State đều là kiểu dữ liệu thuần JSON-serializable.
- Không lưu DB client, HTTP client hay API key vào trong State.
- Dùng add_messages cho lịch sử gọi Tool của DeepSeek và operator.add cho audit_logs.
"""

from __future__ import annotations

from operator import add  # Hàm nối 2 list khi nhiều node cùng ghi log vào audit_logs
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages  # Reducer chuẩn LangGraph cho lịch sử tin nhắn


class UpdateAgentState(TypedDict, total=False):
    """Trạng thái dùng chung xuyên suốt 5 node trong đồ thị agent_update_chunk."""

    # --- 1. Đầu vào của luồng nạp văn bản mới ---
    new_markdown_path: str                     # Đường dẫn tệp .md của văn bản luật mới (nếu đọc từ file)
    new_raw_file_path: str                     # Đường dẫn tệp gốc .pdf/.docx (nếu đọc từ file)
    today_iso: str                             # Ngày hiện tại YYYY-MM-DD để đối chiếu hiệu lực thi hành
    document_effective_date: str               # Ngày hiệu lực văn bản mới (tùy chọn, tự trích nếu bỏ trống)
    new_so_hieu: str                           # Số hiệu văn bản mới (VD: "99/2026/TT-BGDĐT")
    new_original_law_name: str                 # Tên đầy đủ kèm số hiệu của văn bản mới

    # Đầu vào tùy chọn đã tách sẵn chunk (dùng khi test nhanh từng ca khó không cần đọc file đĩa)
    preparsed_parent_chunks: list[dict[str, Any]]
    preparsed_semantic_chunks: list[dict[str, Any]]

    # --- 2. Dữ liệu sau Node 1 (1_parse_new_doc) ---
    new_parent_chunks: list[dict[str, Any]]    # Toàn bộ Parent Chunk luật (13 field) của văn bản mới
    new_semantic_chunks: list[dict[str, Any]]  # Toàn bộ Semantic Chunk luật (5 field) của văn bản mới
    new_form_chunks: list[dict[str, Any]]      # Toàn bộ Biểu mẫu / Mẫu đơn đã trích nguyên vẹn (tách khỏi kho luật)
    form_classifier_meta: dict[str, Any]       # Thống kê phân loại biểu mẫu của Agent DeepSeek
    amendment_candidate_ids: list[str]         # Danh sách chunk_id Nhóm A có tín hiệu sửa đổi/bãi bỏ đưa cho DeepSeek
    direct_new_ids: list[str]                  # Danh sách chunk_id Nhóm B quy định mới thuần túy (không cần gọi DeepSeek)
    duplicate_chunks: list[dict[str, Any]]     # Danh sách chunk trùng content_sha256 với kho hiện tại (nhóm SKIPPED)

    # --- 3. Vòng lặp ReAct / Tool-Calling của DeepSeek (Node 2 <-> Node 3) ---
    # Annotated với add_messages để LangGraph tự động nối tin nhắn mới, không làm mất lịch sử gọi tool
    messages: Annotated[list[AnyMessage], add_messages]
    tool_steps_used: int                       # Đếm số lần đã gọi 3_tool_node trong lô hiện tại để chặn vượt max_tool_steps_per_batch
    agent_model_meta: dict[str, Any]           # Thông tin provider/model/fallback/thời gian gọi DeepSeek
    # Các trường điều phối chia lô Nhóm A & theo dõi nộp tool hoàn toàn trong State (an toàn đa luồng, không dùng closure)
    agent_batches: list[list[str]]             # Danh sách các lô chunk_id Nhóm A đã chia theo chunks_per_agent_batch
    current_batch_index: int                   # Chỉ số lô Nhóm A đang phân tích (0, 1, ...)
    batch_messages_start_index: int            # Vị trí bắt đầu trong messages của lô Nhóm A hiện tại
    batch_submitted_ok: bool                   # Cờ xác nhận DeepSeek đã gọi submit_update_actions hợp lệ cho lô hiện tại
    remind_count: int                          # Số lần đã nhắc DeepSeek gọi submit_update_actions cho lô hiện tại

    # --- 4. Kết quả kiểm định & Danh sách kiểm duyệt 4 nhóm (Node 4) ---
    proposed_actions: list[dict[str, Any]]     # Danh sách hành động JSON DeepSeek nộp qua submit_update_actions
    review_batch: dict[str, Any]               # Gói ReviewBatch chia 4 nhóm: NEW / UPDATE_REPLACE / EXPIRE / SKIPPED
    validation_errors: list[str]               # Các lỗi hoặc cảnh báo phát hiện bởi bộ kiểm định cứng

    # --- 5. Quyết định hàng loạt của Human sau interrupt() ---
    human_decision: dict[str, Any]             # {"decision": "apply_batch"|"cancel", "approved_new_ids": [...], ...}
    approval_status: str                       # "pending" | "approved" | "rejected"
    admin_note: str                            # Ghi chú của quản trị viên khi duyệt hàng loạt

    # --- 6. Báo cáo sau khi thực thi hàng loạt (Node 5) ---
    applied_summary: dict[str, Any]            # BatchUpdateReport chi tiết số lượng đã cập nhật & batch_id rollback
    # Annotated với operator.add để mỗi node chỉ cần trả về list log mới của riêng mình
    audit_logs: Annotated[list[str], add]
