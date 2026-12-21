"""Đồ thị LangGraph StateGraph (5 Node + interrupt()) cho agent_update_chunk.

Luồng thực thi chuẩn theo agent_update_chunk.spec.md & RULES.md:
  START
    -> 1_parse_new_doc        (Tách chunk Cách B / nhận preparsed, lọc trùng SHA-256 & Nhóm A/B)
    -> 2_deepseek_agent       (DeepSeek OpenRouter 15s -> fallback DeepSeek Platform, bind 4 Read-Only Tools)
       <-> 3_tool_node        (Thực thi tool DeepSeek chọn gọi; chặn vượt max_tool_steps_per_batch)
    -> 4_validate_and_review  (Kiểm định cứng 13/5 field, lập ReviewBatch 4 nhóm & dừng tại interrupt())
    -> 5_apply_qdrant_and_log (Thực thi hàng loạt theo quyết định Human: NEW / UPDATE_REPLACE / EXPIRE)
  END

Hỗ trợ 2 chế độ:
- Chế độ kiểm thử (MockInMemoryChunkStore): gọi DeepSeek tool-calling THẬT nhưng 100% không lưu Qdrant thật.
- Chế độ vận hành (QdrantChunkStore): ghi hàng loạt vào edu_law_bge_m3 kèm snapshot rollback.
"""

from __future__ import annotations

import json
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import yaml
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

# Bảo đảm import được các module dùng chung trong agent_node/, agent_update_chunk/ và ingestion_chunk/
AGENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = AGENT_DIR.parent
INGESTION_DIR = PROJECT_ROOT / "ingestion_chunk"
for duong_dan in (str(PROJECT_ROOT), str(AGENT_DIR), str(INGESTION_DIR)):
    if duong_dan not in sys.path:
        sys.path.insert(0, duong_dan)

from agent_node.backend_utils import (
    escape_xml_attr,
    escape_xml_tags,
    is_timeout_error,
    validate_safe_url,
)
from ingest_qdrant import nap_bien_moi_truong_tu_env
from qdrant_applier import apply_human_batch_decision
from state import UpdateAgentState
from store import MockInMemoryChunkStore, QdrantChunkStore, trich_so_hieu_tu_ten_luat
from tools import tao_bo_tools_cho_deepseek
from validator import build_review_batch


# Múi giờ Việt Nam (UTC+7)
_VN_TZ = timezone(timedelta(hours=7))

# Từ khóa pháp lý nhận diện Nhóm A (chunk có tín hiệu sửa đổi/bổ sung/thay thế/bãi bỏ/hết hiệu lực/hợp nhất)
_TU_KHOA_SUA_DOI: tuple[str, ...] = (
    "sửa đổi",
    "bổ sung",
    "thay thế",
    "bãi bỏ",
    "hết hiệu lực",
    "hiệu lực thi hành",
    "hợp nhất",
    "sua doi",
    "bo sung",
    "thay the",
    "bai bo",
    "het hieu luc",
)

# Biểu thức trích xuất ngày hiệu lực dạng tiếng Việt: "ngày DD tháng MM năm YYYY"
_NGAY_HIEU_LUC_RE = re.compile(
    r"hiệu\s+lực\s+thi\s+hành[^\.]{0,80}?ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+(\d{4})",
    flags=re.IGNORECASE,
)


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Đọc cấu hình riêng của agent_update_chunk từ tệp YAML."""
    tep = config_path if config_path is not None else (AGENT_DIR / "agent_update_chunk.config.yaml")
    return yaml.safe_load(tep.read_text(encoding="utf-8"))


def load_system_prompt(prompt_path: Path | None = None) -> str:
    """Đọc System Prompt chống Prompt Injection của DeepSeek Tool-Calling Agent."""
    tep = prompt_path if prompt_path is not None else (AGENT_DIR / "agent_update_chunk.prompt.md")
    if not tep.exists():
        raise FileNotFoundError(f"Thiếu tệp prompt: {tep}")
    return tep.read_text(encoding="utf-8")


def _goi_co_timeout(fn: Callable[[], Any], timeout_sec: float) -> Any:
    """Chạy hàm gọi LLM với giới hạn thời gian cứng bằng daemon thread (đồng nhất chuẩn Node 1)."""
    hop: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def _chay() -> None:
        try:
            hop.put((True, fn()))
        except BaseException as err:
            hop.put((False, err))

    threading.Thread(target=_chay, daemon=True).start()
    try:
        thanh_cong, du_lieu = hop.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"DeepSeek quá thời gian phản hồi ({timeout_sec}s).")

    if thanh_cong:
        return du_lieu
    raise du_lieu


def _la_loi_timeout(err: BaseException) -> bool:
    """Xác định lỗi timeout thật bằng helper dùng chung (chỉ kích hoạt fallback DeepSeek Platform khi trả về True)."""
    return is_timeout_error(err)


def _tao_llm_co_tools(cfg_model: dict[str, Any], tools: list[Any]):
    """Khởi tạo ChatOpenRouter hoặc ChatDeepSeek (có kiểm tra URL chống SSRF & tắt reasoning) rồi bind 4 tools."""
    # Kiểm tra api_address an toàn trước khi đọc API key và mở kết nối HTTP
    # Toán tử 'or ""' tránh None trước khi xác thực URL
    api_address = validate_safe_url(str(cfg_model.get("api_address") or ""), field_name="api_address")

    nap_bien_moi_truong_tu_env(PROJECT_ROOT / ".env")
    # Toán tử 'or ""' chuyển giá trị None thành chuỗi rỗng trước khi xóa khoảng trắng
    ten_bien = str(cfg_model.get("api_key_env") or "")
    api_key = (os.getenv(ten_bien) or "").strip()
    if not api_key:
        raise RuntimeError(f"Thiếu biến môi trường {ten_bien} trong .env.")

    timeout_sec = float(cfg_model.get("timeout_sec", 15))
    provider = str(cfg_model.get("provider") or "openrouter")

    if provider == "openrouter":
        from langchain_openrouter import ChatOpenRouter

        # Đọc cờ reasoning_enabled từ config (mặc định False để tránh đốt output token trên OpenRouter)
        reasoning_enabled = bool(cfg_model.get("reasoning_enabled", False))
        client = ChatOpenRouter(
            model=cfg_model["model_name"],
            base_url=api_address,
            api_key=api_key,
            temperature=float(cfg_model.get("temperature", 0.0)),
            max_tokens=int(cfg_model.get("max_tokens", 2048)),
            top_p=float(cfg_model.get("top_p", 1.0)),
            timeout=int(timeout_sec * 1000),  # ChatOpenRouter dùng đơn vị mili-giây
            max_retries=int(cfg_model.get("max_retries", 0)),
            reasoning={"enabled": reasoning_enabled},
        )
        return client.bind_tools(tools)

    from langchain_deepseek import ChatDeepSeek

    client = ChatDeepSeek(
        model=cfg_model["model_name"],
        api_base=api_address,
        api_key=api_key,
        temperature=float(cfg_model.get("temperature", 0.0)),
        max_tokens=int(cfg_model.get("max_tokens", 2048)),
        top_p=float(cfg_model.get("top_p", 1.0)),
        timeout=timeout_sec,  # ChatDeepSeek dùng đơn vị giây
        max_retries=int(cfg_model.get("max_retries", 1)),
    )
    return client.bind_tools(tools)


def _goi_deepseek_co_fallback(
    messages: list[Any],
    tools: list[Any],
    model_cfg: dict[str, Any],
    fallback_cfg: dict[str, Any],
    llm_runner: Callable[..., Any] | None = None,
) -> tuple[AIMessage, dict[str, Any]]:
    """Gọi DeepSeek OpenRouter (timeout 15s); CHỈ fallback sang DeepSeek Platform khi bị timeout."""
    bat_dau = time.perf_counter()

    def _goi_mot_provider(role: str, cfg: dict[str, Any]):
        if llm_runner is not None:
            return llm_runner(role, cfg, messages, tools)
        llm = _tao_llm_co_tools(cfg, tools)
        return llm.invoke(messages)

    try:
        # Dùng lambda bọc lời gọi không tham số để truyền vào bộ giới hạn thời gian _goi_co_timeout
        phan_hoi = _goi_co_timeout(
            lambda: _goi_mot_provider("primary", model_cfg),
            float(model_cfg.get("timeout_sec", 15)),
        )
        # Cú pháp :.1f làm tròn mili-giây còn đúng 1 chữ số thập phân
        elapsed_ms = float(f"{(time.perf_counter() - bat_dau) * 1000:.1f}")
        return (
            phan_hoi,
            {
                "provider": model_cfg.get("provider", "openrouter"),
                "model": model_cfg["model_name"],
                "fallback": False,
                "elapsed_ms": elapsed_ms,
            },
        )
    except Exception as err:
        # Chỉ fallback nếu bật fallback_model và đúng là lỗi timeout
        if not fallback_cfg.get("enabled") or not _la_loi_timeout(err):
            raise
        phan_hoi = _goi_co_timeout(
            lambda: _goi_mot_provider("fallback", fallback_cfg),
            float(fallback_cfg.get("timeout_sec", 30)),
        )
        elapsed_ms = float(f"{(time.perf_counter() - bat_dau) * 1000:.1f}")
        return (
            phan_hoi,
            {
                "provider": "deepseek_fallback",
                "model": fallback_cfg["model_name"],
                "fallback": True,
                "elapsed_ms": elapsed_ms,
            },
        )


def _trich_ngay_hieu_luc_tu_chunks(parent_chunks: list[dict[str, Any]]) -> str:
    """Tự động dò ngày hiệu lực thi hành (YYYY-MM-DD) từ các Điều cuối của văn bản mới."""
    for p in parent_chunks:
        khop = _NGAY_HIEU_LUC_RE.search(str(p.get("text") or ""))
        if khop:
            ngay = int(khop.group(1))
            thang = int(khop.group(2))
            nam = int(khop.group(3))
            # Cú pháp :04d và :02d định dạng chuẩn YYYY-MM-DD
            return f"{nam:04d}-{thang:02d}-{ngay:02d}"
    return ""


def _co_tin_hieu_sua_doi_hoac_het_hieu_luc(parent_chunk: dict[str, Any], la_vbhn: bool) -> bool:
    """Kiểm tra 1 Parent Chunk có cần đưa vào Nhóm A cho DeepSeek kiểm tra hay không."""
    if la_vbhn:
        return True
    van_ban_thuong = str(parent_chunk.get("text") or "").lower()
    ten_luat_thuong = str(parent_chunk.get("original_law_name") or "").lower()

    # Nếu chính tên văn bản là Thông tư/Nghị định/Luật sửa đổi bổ sung -> mọi Điều đều là ứng viên Nhóm A
    if "sửa đổi" in ten_luat_thuong or "bãi bỏ" in ten_luat_thuong or "thay thế" in ten_luat_thuong:
        return True

    for tu_khoa in _TU_KHOA_SUA_DOI:
        if tu_khoa in van_ban_thuong:
            return True
    return False


def _vo_hieu_hoa_the_legal_doc(van_ban: str) -> str:
    """Thoát mọi biến thể thẻ <legal_document>, <system>... bên trong văn bản nguồn bằng helper dùng chung."""
    return escape_xml_tags(van_ban)


def _tao_thong_diep_nhom_a(
    so_hieu: str,
    original_law_name: str,
    effective_date: str,
    today_iso: str,
    cac_chunk_nhom_a: list[dict[str, Any]],
) -> str:
    """Đóng gói danh sách chunk Nhóm A bên trong thẻ <legal_document> an toàn (thoát thẻ cho cả metadata và text)."""
    # Thoát an toàn mọi trường metadata chống chèn thẻ </legal_document> giả qua tên luật/số hiệu/tiêu đề
    today_an_toan = escape_xml_attr(today_iso)
    so_hieu_an_toan = escape_xml_attr(so_hieu)
    ten_luat_an_toan = escape_xml_attr(original_law_name)
    # Toán tử 'or' thay chuỗi rỗng bằng chỉ dẫn tự đọc ngày hiệu lực
    hieu_luc_an_toan = (
        escape_xml_attr(effective_date)
        if effective_date
        else "chưa rõ (hãy tự đọc từ Điều Hiệu lực thi hành nếu có)"
    )

    cac_dong: list[str] = [
        f"today_iso: {today_an_toan}",
        f"new_so_hieu: {so_hieu_an_toan}",
        f"new_original_law_name: {ten_luat_an_toan}",
        f"document_effective_date: {hieu_luc_an_toan}",
        f"candidate_chunk_count: {len(cac_chunk_nhom_a)}",
        "",
        "Hãy phân tích TỪNG chunk dưới đây, chủ động gọi tool tra cứu kho hiện có rồi gọi submit_update_actions:",
        "<legal_document>",
    ]

    # Duyệt từng chunk Nhóm A và vô hiệu hóa thẻ XML trong cả header metadata lẫn nội dung text
    for chunk in cac_chunk_nhom_a:
        cid_an_toan = escape_xml_attr(chunk.get("chunk_id", ""))
        title_an_toan = escape_xml_attr(chunk.get("law_clause_title", ""))
        issue_an_toan = escape_xml_attr(chunk.get("issue_date", ""))
        noi_dung_an_toan = _vo_hieu_hoa_the_legal_doc(str(chunk.get("text") or ""))
        cac_dong.append(
            f"--- CHUNK_ID: {cid_an_toan} | TITLE: {title_an_toan} | ISSUE_DATE: {issue_an_toan} ---"
        )
        cac_dong.append(noi_dung_an_toan)
        cac_dong.append("")

    cac_dong.append("</legal_document>")
    return "\n".join(cac_dong)


def _tach_van_ban_tu_file_md(
    md_path: Path,
    raw_file_path: Path | None = None,
    offline_semantic: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str, str]:
    """Tái sử dụng trực tiếp legal_chunker.py (Cách B) để tách 1 văn bản .md mới thành Parent(13), Semantic(5) và Biểu mẫu(16)."""
    from legal_chunker import (
        doc_url_du_phong_tu_nguon_dan,
        tach_mot_van_ban_luat,
        tach_semantic_tu_parent,
    )

    cfg_ing = yaml.safe_load((INGESTION_DIR / "config.yaml").read_text(encoding="utf-8"))
    cau_hinh_chunk = dict(cfg_ing["chunking"])
    if offline_semantic:
        cau_hinh_chunk["semantic_mode"] = "rule_based"

    tep_nguon_dan = PROJECT_ROOT / cfg_ing["paths"]["nguon_dan_file"]
    ban_do_url = doc_url_du_phong_tu_nguon_dan(tep_nguon_dan) if tep_nguon_dan.exists() else {}

    duong_dan_public = f"public/laws/new/{raw_file_path.name}" if raw_file_path else f"public/laws/new/{md_path.stem}.pdf"
    thong_tin_public = {"public_source_path": duong_dan_public}
    thoi_diem = datetime.now(_VN_TZ).isoformat(timespec="seconds")

    doc_result = tach_mot_van_ban_luat(
        tep_md=md_path,
        thong_tin_public=thong_tin_public,
        ban_do_url_du_phong=ban_do_url,
        cau_hinh_chunk=cau_hinh_chunk,
        thoi_diem_cap_nhat=thoi_diem,
    )
    parents = doc_result["parent_chunks"]
    forms = list(doc_result.get("form_chunks") or [])
    semantics: list[dict[str, Any]] = []
    for p in parents:
        semantics.extend(tach_semantic_tu_parent(p, cau_hinh_chunk=cau_hinh_chunk, ban_do_vector_cau=None))

    so_hieu = doc_result["so_hieu"]
    if parents:
        ten_luat = parents[0]["original_law_name"]
    elif forms:
        ten_luat = forms[0]["original_law_name"]
    else:
        ten_luat = so_hieu
    return (parents, semantics, forms, so_hieu, ten_luat)


def build_update_chunk_graph(
    store: Any,
    checkpointer: Any | None = None,
    config: dict[str, Any] | None = None,
    llm_runner: Callable[..., Any] | None = None,
    enable_interrupt: bool = True,
    enable_ocr_check: bool = False,
    enable_form_classifier: bool = True,
    form_classifier_llm_runner: Callable[..., Any] | None = None,
):
    """Dựng và biên dịch LangGraph StateGraph (5 Node + interrupt() duyệt hàng loạt).

    Tham số:
        store: MockInMemoryChunkStore (khi test) hoặc QdrantChunkStore (khi chạy thật).
        checkpointer: Checkpointer LangGraph (mặc định MemorySaver khi bật interrupt).
        config: Dict cấu hình ghi đè (mặc định đọc từ agent_update_chunk.config.yaml).
        llm_runner: Hàm giả lập LLM (tùy chọn; để None sẽ gọi DeepSeek API thật!).
        enable_interrupt: True -> dừng tại interrupt(review_batch) chờ Human duyệt;
                          False -> chỉ dùng khi muốn test riêng tới ReviewBatch mà không tạm dừng.
    """
    cfg = config if config is not None else load_config()
    model_cfg = cfg["model"]
    fallback_cfg = cfg.get("fallback_model") or {}
    limits = cfg.get("limits") or {}
    paths_cfg = cfg.get("paths") or {}

    max_tool_steps = int(limits.get("max_tool_steps_per_batch", 18))
    chunks_per_batch = max(1, int(limits.get("chunks_per_agent_batch", 12)))
    max_ref_hops = int(limits.get("max_ref_hops", 3))
    upsert_batch_size = max(1, int(limits.get("upsert_batch_size", 64)))
    # Kết hợp tham số enable_interrupt với cờ require_human_approval trong YAML
    co_tam_dung = bool(enable_interrupt and limits.get("require_human_approval", True))
    system_prompt = load_system_prompt()

    # Áp dụng cấu hình limits.upsert_batch_size xuống QdrantChunkStore thật (không để dead config)
    if isinstance(store, QdrantChunkStore):
        store.upsert_batch_size = upsert_batch_size

    # Khởi tạo bộ schema 4 tools KHÔNG dùng biến closure mutable để bind_tools() an toàn đa luồng 100%
    bo_tools_schema = tao_bo_tools_cho_deepseek(store=store, kho_ket_qua_tam=None)

    # ------------------------------------------------------------------
    # NODE 1: 1_parse_new_doc (Python thuần — 0 đồng token)
    # ------------------------------------------------------------------
    def node_1_parse_new_doc(state: UpdateAgentState) -> dict[str, Any]:
        """Tách hoặc nhận chunk văn bản mới, phân loại Biểu mẫu riêng, lọc trùng SHA-256 và chia Nhóm A."""
        from form_classifier import phan_loai_va_tinh_chinh_bieu_mau_bang_agent

        today_iso = str(state.get("today_iso") or datetime.now(_VN_TZ).strftime("%Y-%m-%d")).strip()
        preparsed_parents = state.get("preparsed_parent_chunks")
        preparsed_semantics = state.get("preparsed_semantic_chunks")
        new_forms: list[dict[str, Any]] = list(state.get("new_form_chunks") or [])

        if preparsed_parents is not None:
            new_parents = list(preparsed_parents)
            new_semantics = list(preparsed_semantics or [])
            ten_luat = str(
                state.get("new_original_law_name")
                or (new_parents[0]["original_law_name"] if new_parents else (new_forms[0]["original_law_name"] if new_forms else ""))
            ).strip()
            so_hieu = str(state.get("new_so_hieu") or trich_so_hieu_tu_ten_luat(ten_luat)).strip()
        else:
            md_str = str(state.get("new_markdown_path") or "").strip()
            if not md_str:
                raise ValueError("Cần cung cấp 'new_markdown_path' hoặc 'preparsed_parent_chunks'.")
            raw_str = str(state.get("new_raw_file_path") or "").strip()
            raw_path = Path(raw_str) if raw_str else None
            new_parents, new_semantics, new_forms, so_hieu, ten_luat = _tach_van_ban_tu_file_md(
                md_path=Path(md_str),
                raw_file_path=raw_path,
                offline_semantic=True,
            )

        # Cho Agent đánh giá & tinh chỉnh phân loại Biểu mẫu/Mẫu đơn (tách khỏi kho luật; fail-safe về bộ tách Python)
        # Khi chạy preparsed mock test không có form_classifier_llm_runner thì không gọi mạng LLM thật
        chay_llm_form = bool(
            enable_form_classifier
            and (form_classifier_llm_runner is not None or (preparsed_parents is None and not getattr(store, "is_mock", False)))
        )
        new_parents, new_forms, form_cls_meta = phan_loai_va_tinh_chinh_bieu_mau_bang_agent(
            parent_chunks=new_parents,
            form_chunks=new_forms,
            so_hieu=so_hieu,
            use_llm=chay_llm_form,
            llm_runner=form_classifier_llm_runner,
        )
        # Gỡ bỏ các Semantic Chunk có parent đã được rút sang nhóm Biểu mẫu
        tap_parent_con_lai = {p["chunk_id"] for p in new_parents}
        new_semantics = [s for s in new_semantics if s.get("parent_chunk_id") in tap_parent_con_lai]

        effective_date = str(state.get("document_effective_date") or "").strip()
        if not effective_date:
            effective_date = _trich_ngay_hieu_luc_tu_chunks(new_parents)

        la_vbhn = "vbhn" in so_hieu.lower() or "văn bản hợp nhất" in ten_luat.lower()

        nhom_a_ids: list[str] = []
        nhom_b_ids: list[str] = []
        cac_trung: list[dict[str, Any]] = []
        cac_form_hop_le: list[dict[str, Any]] = []

        for p in new_parents:
            # Kiểm tra trùng lặp nguyên văn theo content_sha256 trên kho luật hiện có
            ban_trung = store.find_by_sha256(p["content_sha256"])
            if ban_trung is not None:
                cac_trung.append(
                    {
                        "new_chunk_id": p["chunk_id"],
                        "existing_chunk_id": ban_trung["chunk_id"],
                        "law_clause_title": p["law_clause_title"],
                        "content_sha256": p["content_sha256"],
                    }
                )
                continue

            if _co_tin_hieu_sua_doi_hoac_het_hieu_luc(p, la_vbhn=la_vbhn):
                nhom_a_ids.append(p["chunk_id"])
            else:
                nhom_b_ids.append(p["chunk_id"])

        # Khử trùng biểu mẫu trên collection biểu mẫu riêng (không bao giờ đẩy biểu mẫu sang Nhóm A luật)
        for form in new_forms:
            ban_trung_form = store.find_form_by_sha256(form["content_sha256"]) if hasattr(store, "find_form_by_sha256") else None
            if ban_trung_form is not None:
                cac_trung.append(
                    {
                        "new_chunk_id": form["chunk_id"],
                        "existing_chunk_id": ban_trung_form["chunk_id"],
                        "law_clause_title": f"[BIỂU MẪU] {form['form_title']}",
                        "content_sha256": form["content_sha256"],
                    }
                )
                continue
            cac_form_hop_le.append(form)

        # Chia Nhóm A thành các lô nhỏ theo limits.chunks_per_agent_batch (tránh tràn max_tokens trên VBHN dài)
        cac_lo_nhom_a: list[list[str]] = []
        for chi_so in range(0, len(nhom_a_ids), chunks_per_batch):
            # Cú pháp [chi_so : chi_so + chunks_per_batch] cắt từng lô liên tiếp tối đa chunks_per_batch chunk
            cac_lo_nhom_a.append(nhom_a_ids[chi_so : chi_so + chunks_per_batch])

        # Chuẩn bị cặp tin nhắn khởi đầu cho lô Nhóm A đầu tiên (nếu có ít nhất 1 chunk Nhóm A)
        tin_nhan_moi: list[Any] = []
        if cac_lo_nhom_a:
            tap_lo_dau = set(cac_lo_nhom_a[0])
            # List comprehension giữ đúng thứ tự gốc các Parent Chunk trong lô đầu tiên
            cac_chunk_lo_dau = [p for p in new_parents if p["chunk_id"] in tap_lo_dau]
            user_prompt = _tao_thong_diep_nhom_a(
                so_hieu=so_hieu,
                original_law_name=ten_luat,
                effective_date=effective_date,
                today_iso=today_iso,
                cac_chunk_nhom_a=cac_chunk_lo_dau,
            )
            tin_nhan_moi = [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]

        log_dong = (
            f"[1_parse_new_doc] {so_hieu}: tổng={len(new_parents)} Parent luật, {len(new_semantics)} Semantic, "
            f"{len(cac_form_hop_le)} Biểu mẫu | "
            f"Nhóm A (DeepSeek)={len(nhom_a_ids)} ({len(cac_lo_nhom_a)} lô x <= {chunks_per_batch}) | "
            f"Nhóm B (NEW thẳng)={len(nhom_b_ids)} | Trùng SHA256={len(cac_trung)} | "
            f"effective_date={effective_date or 'chưa rõ'} (today={today_iso})"
        )

        # Partial dict update đúng chuẩn RULES.md (mọi biến phiên đều nằm gọn trong State, không dùng closure)
        return {
            "today_iso": today_iso,
            "new_so_hieu": so_hieu,
            "new_original_law_name": ten_luat,
            "document_effective_date": effective_date,
            "new_parent_chunks": new_parents,
            "new_semantic_chunks": new_semantics,
            "new_form_chunks": cac_form_hop_le,
            "form_classifier_meta": form_cls_meta,
            "amendment_candidate_ids": nhom_a_ids,
            "direct_new_ids": nhom_b_ids,
            "duplicate_chunks": cac_trung,
            "messages": tin_nhan_moi,
            "tool_steps_used": 0,
            "agent_batches": cac_lo_nhom_a,
            "current_batch_index": 0,
            "batch_messages_start_index": 0,
            "batch_submitted_ok": False,
            "remind_count": 0,
            "proposed_actions": [],
            "audit_logs": [log_dong],
        }

    # ------------------------------------------------------------------
    # NODE 2: 2_deepseek_agent (DeepSeek tự chọn Tool cần gọi cho lô Nhóm A hiện tại)
    # ------------------------------------------------------------------
    def node_2_deepseek_agent(state: UpdateAgentState) -> dict[str, Any]:
        """Gọi DeepSeek có gắn 4 Tool Read-Only + Propose cho lô Nhóm A hiện tại; bỏ qua nếu Nhóm A rỗng ($0)."""
        nhom_a_ids = state.get("amendment_candidate_ids") or []
        if not nhom_a_ids:
            return {
                "proposed_actions": [],
                "agent_model_meta": {"status": "skipped_no_candidates", "provider": "none", "fallback": False},
                "audit_logs": ["[2_deepseek_agent] Nhóm A rỗng (toàn bộ là NEW thuần túy hoặc trùng SHA256) -> bỏ qua gọi LLM ($0)."],
            }

        # Chỉ gửi lát cắt messages thuộc lô Nhóm A hiện tại để mỗi lô có ngữ cảnh sạch, gọn token
        vi_tri_bat_dau = int(state.get("batch_messages_start_index", 0))
        toan_bo_msg = list(state.get("messages") or [])
        # Cú pháp [vi_tri_bat_dau:] lấy đúng đoạn hội thoại của lô đang xử lý
        lich_su_lo = toan_bo_msg[vi_tri_bat_dau:]
        buoc_hien_tai = int(state.get("tool_steps_used", 0))
        da_nop_lo = bool(state.get("batch_submitted_ok", False))

        # Nếu đã chạm sát trần max_tool_steps mà chưa nộp submit_update_actions -> nhắc DeepSeek chốt ngay
        # Chỉ nối thêm HumanMessage khi tin nhắn cuối KHÔNG phải AIMessage(tool_calls) chưa trả lời
        tin_cuoi_lo = lich_su_lo[-1] if lich_su_lo else None  # Toán tử if/else lấy tin nhắn cuối an toàn
        co_tool_call_treo = isinstance(tin_cuoi_lo, AIMessage) and bool(getattr(tin_cuoi_lo, "tool_calls", None))
        if buoc_hien_tai >= max_tool_steps - 1 and not da_nop_lo and not co_tool_call_treo:
            lich_su_lo = lich_su_lo + [
                HumanMessage(
                    content="Bạn đã gần hết số lượt gọi tool cho phép. Hãy gọi ngay tool submit_update_actions để chốt toàn bộ các hành động đã xác minh!"
                )
            ]

        phan_hoi, meta = _goi_deepseek_co_fallback(
            messages=lich_su_lo,
            tools=bo_tools_schema,
            model_cfg=model_cfg,
            fallback_cfg=fallback_cfg,
            llm_runner=llm_runner,
        )

        cac_tool_calls = getattr(phan_hoi, "tool_calls", None) or []
        # List comprehension gom tên các tool DeepSeek vừa yêu cầu gọi để ghi nhật ký rõ ràng
        ten_cac_tool = [tc.get("name", "?") for tc in cac_tool_calls]
        chi_so_lo = int(state.get("current_batch_index", 0))
        tong_so_lo = len(state.get("agent_batches") or [])
        log_dong = (
            f"[2_deepseek_agent] lô {chi_so_lo + 1}/{max(1, tong_so_lo)} | "
            f"model={meta['model']} (fallback={meta['fallback']}, {meta['elapsed_ms']}ms) | "
            f"tool_calls={ten_cac_tool}"
        )

        return {
            "messages": [phan_hoi],
            "agent_model_meta": meta,
            "audit_logs": [log_dong],
        }

    # ------------------------------------------------------------------
    # NODE 3: 3_tool_node (Thực thi các Tool Read-Only + Propose cô lập theo từng luồng)
    # ------------------------------------------------------------------
    def node_3_tool_node(state: UpdateAgentState) -> dict[str, Any]:
        """Thực thi đúng danh sách tool_calls từ tin nhắn cuối của DeepSeek bằng dict cục bộ (an toàn đa luồng)."""
        lich_su = state.get("messages") or []
        # Cú pháp [-1] lấy tin nhắn cuối cùng trong danh sách messages
        tin_cuoi = lich_su[-1]
        cac_tool_calls = getattr(tin_cuoi, "tool_calls", None) or []

        # Tạo dict hứng kết quả cục bộ RIÊNG cho lượt thực thi này — tuyệt đối không chia sẻ giữa các luồng!
        ket_qua_luot: dict[str, Any] = {"submitted_actions": [], "submitted_ok": False}
        bo_tools_cuc_bo = tao_bo_tools_cho_deepseek(store=store, kho_ket_qua_tam=ket_qua_luot)
        # Dict comprehension lập bảng tên tool -> StructuredTool cục bộ
        ban_do_tool_cuc_bo = {t.name: t for t in bo_tools_cuc_bo}

        cac_tool_msg: list[ToolMessage] = []
        cac_log: list[str] = []

        # Duyệt từng tool_call để thực thi và đóng gói ToolMessage tương ứng đúng tool_call_id
        for tc in cac_tool_calls:
            ten_tool = str(tc.get("name") or "")
            tham_so = tc.get("args") or {}
            tc_id = str(tc.get("id") or f"call_{ten_tool}")

            tool_obj = ban_do_tool_cuc_bo.get(ten_tool)
            if tool_obj is None:
                ket_qua_str = json.dumps({"error": f"Tool '{ten_tool}' không được phép sử dụng."}, ensure_ascii=False)
            else:
                try:
                    ket_qua = tool_obj.invoke(tham_so)
                    # Toán tử if/else giữ nguyên chuỗi JSON hoặc chuyển đổi đối tượng sang chuỗi JSON
                    ket_qua_str = ket_qua if isinstance(ket_qua, str) else json.dumps(ket_qua, ensure_ascii=False)
                except Exception as err:
                    ket_qua_str = json.dumps({"error": f"Lỗi gọi tool {ten_tool}: {err}"}, ensure_ascii=False)

            cac_tool_msg.append(ToolMessage(content=ket_qua_str, tool_call_id=tc_id, name=ten_tool))
            # Cú pháp [:180] cắt gọn log tham số để console dễ theo dõi
            cac_log.append(f"[3_tool_node] -> {ten_tool}({json.dumps(tham_so, ensure_ascii=False)[:180]})")

        buoc_moi = int(state.get("tool_steps_used", 0)) + 1
        da_nop_lo = bool(state.get("batch_submitted_ok", False)) or bool(ket_qua_luot.get("submitted_ok", False))
        # Cộng dồn các hành động mới nộp hợp lệ vào danh sách proposed_actions tổng trong State
        actions_tong = list(state.get("proposed_actions") or [])
        if ket_qua_luot.get("submitted_ok"):
            actions_tong.extend(list(ket_qua_luot.get("submitted_actions") or []))

        return {
            "messages": cac_tool_msg,
            "tool_steps_used": buoc_moi,
            "batch_submitted_ok": da_nop_lo,
            "proposed_actions": actions_tong,
            "audit_logs": cac_log,
        }

    # ------------------------------------------------------------------
    # NODE PHỤ NHẮC NỘP TOOL: 2b_remind_submit (chỉ khi DeepSeek dừng bằng chữ thuần & chưa chạm trần)
    # ------------------------------------------------------------------
    def node_2b_remind_submit(state: UpdateAgentState) -> dict[str, Any]:
        """Nhắc DeepSeek gọi ngay tool submit_update_actions và tăng remind_count trong State."""
        so_lan_nhac = int(state.get("remind_count", 0)) + 1
        nhac = HumanMessage(
            content=(
                "Bạn vừa tóm tắt bằng văn bản nhưng CHƯA gọi tool `submit_update_actions`! "
                "Hãy gọi NGAY tool `submit_update_actions(actions=[...])` với toàn bộ các hành động "
                "cho những chunk bạn vừa đối chiếu xong (KHÔNG viết thêm văn bản giải thích bên ngoài)."
            )
        )
        return {
            "messages": [nhac],
            "remind_count": so_lan_nhac,
            "audit_logs": [f"[2b_remind_submit] Nhắc lần #{so_lan_nhac} yêu cầu DeepSeek gọi submit_update_actions."],
        }

    # ------------------------------------------------------------------
    # NODE CHUYỂN LÔ NHÓM A: 2c_next_agent_batch (chạy tiếp lô tiếp theo theo chunks_per_agent_batch)
    # ------------------------------------------------------------------
    def node_2c_next_agent_batch(state: UpdateAgentState) -> dict[str, Any]:
        """Chuyển sang lô chunk Nhóm A tiếp theo với cửa sổ messages sạch và reset ngân sách tool của lô."""
        cac_lo = list(state.get("agent_batches") or [])
        chi_so_moi = int(state.get("current_batch_index", 0)) + 1
        tap_ids_lo = set(cac_lo[chi_so_moi])
        new_parents = list(state.get("new_parent_chunks") or [])
        # List comprehension lấy đúng các Parent Chunk thuộc lô Nhóm A kế tiếp theo thứ tự gốc
        cac_chunk_lo = [p for p in new_parents if p["chunk_id"] in tap_ids_lo]

        user_prompt = _tao_thong_diep_nhom_a(
            so_hieu=str(state.get("new_so_hieu") or ""),
            original_law_name=str(state.get("new_original_law_name") or ""),
            effective_date=str(state.get("document_effective_date") or ""),
            today_iso=str(state.get("today_iso") or ""),
            cac_chunk_nhom_a=cac_chunk_lo,
        )
        # Vị trí đầu lô mới trong state["messages"] chính là độ dài hiện tại trước khi nối thêm 2 tin nhắn mới
        vi_tri_bat_dau_moi = len(state.get("messages") or [])
        return {
            "current_batch_index": chi_so_moi,
            "batch_messages_start_index": vi_tri_bat_dau_moi,
            "batch_submitted_ok": False,
            "remind_count": 0,
            "tool_steps_used": 0,
            "messages": [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)],
            "audit_logs": [
                f"[2c_next_agent_batch] Chuyển sang lô Nhóm A #{chi_so_moi + 1}/{len(cac_lo)} ({len(cac_chunk_lo)} chunk)."
            ],
        }

    # ------------------------------------------------------------------
    # Hàm định tuyến điều kiện sau Node 2 (bảo toàn 100% giao thức tool_calls, không gây HTTP 400 ở bước 18)
    # ------------------------------------------------------------------
    def dinh_tuyen_sau_agent(state: UpdateAgentState) -> str:
        """Định tuyến sau 2_deepseek_agent: chạy tool nếu còn ngân sách; chạm trần đi thẳng, cấm chèn HumanMessage sau tool_calls."""
        nhom_a_ids = state.get("amendment_candidate_ids") or []
        if not nhom_a_ids:
            return "kiem_dinh_va_duyet"

        lich_su = state.get("messages") or []
        if not lich_su:
            return "kiem_dinh_va_duyet"

        tin_cuoi = lich_su[-1]  # Lấy tin nhắn mới nhất do DeepSeek sinh ra
        cac_tool_calls = getattr(tin_cuoi, "tool_calls", None) or []
        buoc_da_dung = int(state.get("tool_steps_used", 0))

        # 1. Nếu có tool_calls và còn dưới trần max_tool_steps -> thực thi tool
        if cac_tool_calls and buoc_da_dung < max_tool_steps:
            return "chay_tools"

        # Xác định đích khi kết thúc lô hiện tại (còn lô Nhóm A tiếp theo hay sang kiểm định)
        cac_lo = state.get("agent_batches") or []
        chi_so_lo = int(state.get("current_batch_index", 0))
        # Toán tử if/else chọn chuyển lô tiếp theo nếu chưa hết danh sách lô
        dich_xong_lo = "lo_tiep_theo" if (chi_so_lo + 1) < len(cac_lo) else "kiem_dinh_va_duyet"

        # 2. Khi ĐÃ chạm trần max_tool_steps HOẶC tin nhắn cuối vẫn có tool_calls ->
        #    TUYỆT ĐỐI không đẩy sang 2b_remind_submit (tránh vi phạm giao thức tool_calls gây HTTP 400!)
        if buoc_da_dung >= max_tool_steps or cac_tool_calls:
            return dich_xong_lo

        # 3. Chỉ nhắc nộp khi DeepSeek dừng bằng văn bản thuần (không có tool_calls) và chưa nộp (< 2 lần nhắc)
        if not state.get("batch_submitted_ok", False) and int(state.get("remind_count", 0)) < 2:
            return "nhac_nop_submit"

        return dich_xong_lo

    # ------------------------------------------------------------------
    # NODE 4A: 4a_validate_and_ocr (Chạy OCR + Kiểm định cứng + Lưu update_plan TRƯỚC interrupt())
    # ------------------------------------------------------------------
    def node_4a_validate_and_ocr(state: UpdateAgentState) -> dict[str, Any]:
        """Chạy OCR (chỉ đúng 1 lần), lập ReviewBatch 5 nhóm và lưu file update_plan trước khi tạm dừng chờ Human."""
        actions_da_nop = list(state.get("proposed_actions") or [])
        ds_parent_moi = list(state.get("new_parent_chunks") or [])

        # Nếu bật kiểm tra lỗi OCR: cho DeepSeek đọc toàn bộ Parent Chunk mới trước khi xếp nhóm duyệt
        ket_qua_ocr: dict[str, dict[str, Any]] = {}
        if enable_ocr_check and ds_parent_moi:
            from ocr_checker import kiem_tra_ocr_hang_loat

            cache_ocr = PROJECT_ROOT / str(paths_cfg.get("review_batch_dir", "ingestion_chunk/output")) / "ocr_audit_cache.jsonl"
            ket_qua_ocr = kiem_tra_ocr_hang_loat(
                parent_chunks=ds_parent_moi,
                # Toán tử if/else tắt ghi cache đĩa khi chạy chế độ Mock RAM
                cache_path=None if getattr(store, "is_mock", False) else cache_ocr,
            )

        review_batch, cac_loi = build_review_batch(
            new_so_hieu=str(state.get("new_so_hieu") or ""),
            new_original_law_name=str(state.get("new_original_law_name") or ""),
            document_effective_date=str(state.get("document_effective_date") or ""),
            today_iso=str(state.get("today_iso") or ""),
            new_parent_chunks=ds_parent_moi,
            new_semantic_chunks=list(state.get("new_semantic_chunks") or []),
            direct_new_ids=list(state.get("direct_new_ids") or []),
            duplicate_chunks=list(state.get("duplicate_chunks") or []),
            proposed_actions=actions_da_nop,
            store=store,
            max_ref_hops=max_ref_hops,
            ocr_results=ket_qua_ocr,
            new_form_chunks=list(state.get("new_form_chunks") or []),
        )

        # Nếu chạy chế độ thật (không phải mock), xuất file JSON ReviewBatch để lưu vết kiểm toán
        if not getattr(store, "is_mock", False):
            thu_muc_xuat = PROJECT_ROOT / str(paths_cfg.get("review_batch_dir", "ingestion_chunk/output"))
            thu_muc_xuat.mkdir(parents=True, exist_ok=True)
            tep_plan = thu_muc_xuat / f"update_plan_{review_batch['batch_id']}.json"
            tep_plan.write_text(json.dumps(review_batch, ensure_ascii=False, indent=2), encoding="utf-8")

        dem = review_batch["summary_counts"]
        log_review = (
            f"[4a_validate_and_ocr] batch={review_batch['batch_id']} | "
            f"NEW={dem['new_count']} | UPDATE_REPLACE={dem['update_replace_count']} | "
            f"EXPIRE={dem['expire_count']} | OCR_REVIEW={dem.get('ocr_review_count', 0)} | "
            f"SKIPPED={dem['skipped_count']} | errors={len(cac_loi)}"
        )

        return {
            "proposed_actions": actions_da_nop,
            "review_batch": review_batch,
            "validation_errors": cac_loi,
            "approval_status": "pending",
            "audit_logs": [log_review],
        }

    # ------------------------------------------------------------------
    # NODE 4B: 4b_human_interrupt (Thuần interrupt() — không có side-effect nên resume KHÔNG chạy lặp OCR!)
    # ------------------------------------------------------------------
    def node_4b_human_interrupt(state: UpdateAgentState) -> dict[str, Any]:
        """Tạm dừng thuần túy tại LangGraph interrupt() chờ Human duyệt (0 side-effect khi resume)."""
        # Nếu đang ở chế độ không tạm dừng thì trả ngay trạng thái pending
        if not co_tam_dung:
            return {"approval_status": "pending"}

        review_batch = dict(state.get("review_batch") or {})
        cac_loi = list(state.get("validation_errors") or [])

        # Tạm dừng đúng chuẩn LangGraph interrupt() — khi resume chỉ chạy lại đúng node này, không gọi lại OCR!
        quyet_dinh_human = interrupt(
            {
                "type": "agent_update_chunk_batch_review",
                "review_batch": review_batch,
                "validation_errors": cac_loi,
            }
        )
        # Toán tử if/else ép mọi resume không phải dict về hành động hủy an toàn
        quyet_dinh_dict = dict(quyet_dinh_human) if isinstance(quyet_dinh_human, dict) else {"decision": "cancel"}
        la_duyet = str(quyet_dinh_dict.get("decision") or "").strip().lower() == "apply_batch"

        return {
            "human_decision": quyet_dinh_dict,
            # Toán tử if/else quy đổi quyết định apply_batch sang approved/rejected
            "approval_status": "approved" if la_duyet else "rejected",
            "admin_note": str(quyet_dinh_dict.get("admin_note") or "").strip(),
            "audit_logs": [
                f"[4b_human_interrupt] Human quyết định: {quyet_dinh_dict.get('decision', 'cancel')}",
            ],
        }

    # ------------------------------------------------------------------
    # Định tuyến sau Node 4B: chỉ chạy Node 5 khi Human bấm apply_batch
    # ------------------------------------------------------------------
    def dinh_tuyen_sau_review(state: UpdateAgentState) -> str:
        """Nếu Human duyệt hàng loạt -> chạy 5_apply_qdrant_and_log; ngược lại dừng ngay không ghi kho."""
        if state.get("approval_status") == "approved":
            return "thuc_thi_hang_loat"
        return "huy_khong_ghi"

    # ------------------------------------------------------------------
    # NODE 5: 5_apply_qdrant_and_log (Thực thi hàng loạt theo quyết định Human)
    # ------------------------------------------------------------------
    def node_5_apply_qdrant_and_log(state: UpdateAgentState) -> dict[str, Any]:
        """Thực thi 3 lô cập nhật lên kho (Mock RAM hoặc Qdrant thật) kèm snapshot rollback."""
        audit_path = PROJECT_ROOT / str(paths_cfg.get("audit_log_file", "ingestion_chunk/output/update_audit_log.jsonl"))
        pending_path = PROJECT_ROOT / str(paths_cfg.get("pending_effective_file", "ingestion_chunk/pending_effective.yaml"))
        lifecycle_path = PROJECT_ROOT / str(paths_cfg.get("lifecycle_file", "ingestion_chunk/law_lifecycle.yaml"))

        bao_cao = apply_human_batch_decision(
            review_batch=dict(state.get("review_batch") or {}),
            human_decision=dict(state.get("human_decision") or {"decision": "cancel"}),
            new_parent_chunks=list(state.get("new_parent_chunks") or []),
            new_semantic_chunks=list(state.get("new_semantic_chunks") or []),
            store=store,
            audit_log_path=audit_path,
            pending_file=pending_path,
            lifecycle_file=lifecycle_path,
            new_form_chunks=list(state.get("new_form_chunks") or []),
        )

        log_dong = (
            f"[5_apply_qdrant_and_log] status={bao_cao['status']} (mock={bao_cao['is_mock_store']}) | "
            f"inserted_parents={bao_cao['inserted_parents']}, replaced={bao_cao['replaced_full_articles']}, "
            f"partial_refs={bao_cao['partial_attached_refs']}, expired_now={bao_cao['expired_immediate_parents']}, "
            f"scheduled={bao_cao['expired_scheduled_items']}, kept_active={bao_cao['kept_active_by_human']}, "
            f"skipped_human={bao_cao['skipped_by_human']}"
        )
        return {
            "applied_summary": bao_cao,
            "audit_logs": [log_dong],
        }

    # ------------------------------------------------------------------
    # Định tuyến sau Node 3: nếu DeepSeek vừa nộp submit_update_actions hợp lệ -> chuyển lô tiếp theo hoặc sang 4a
    # ------------------------------------------------------------------
    def dinh_tuyen_sau_tool(state: UpdateAgentState) -> str:
        """Nếu tool submit_update_actions đã chấp nhận lô hiện tại -> chạy lô tiếp theo hoặc chuyển sang 4a_validate_and_ocr."""
        if state.get("batch_submitted_ok", False):
            cac_lo = state.get("agent_batches") or []
            chi_so_lo = int(state.get("current_batch_index", 0))
            if (chi_so_lo + 1) < len(cac_lo):
                return "lo_tiep_theo"
            return "da_nop_xong"
        return "tiep_tuc_agent"

    # --- Ráp đồ thị StateGraph chuẩn LangGraph ---
    workflow = StateGraph(UpdateAgentState)
    workflow.add_node("1_parse_new_doc", node_1_parse_new_doc)
    workflow.add_node("2_deepseek_agent", node_2_deepseek_agent)
    workflow.add_node("2b_remind_submit", node_2b_remind_submit)
    workflow.add_node("2c_next_agent_batch", node_2c_next_agent_batch)
    workflow.add_node("3_tool_node", node_3_tool_node)
    workflow.add_node("4a_validate_and_ocr", node_4a_validate_and_ocr)
    workflow.add_node("4b_human_interrupt", node_4b_human_interrupt)
    workflow.add_node("5_apply_qdrant_and_log", node_5_apply_qdrant_and_log)

    workflow.add_edge(START, "1_parse_new_doc")
    workflow.add_edge("1_parse_new_doc", "2_deepseek_agent")
    workflow.add_conditional_edges(
        "2_deepseek_agent",
        dinh_tuyen_sau_agent,
        {
            "chay_tools": "3_tool_node",
            "nhac_nop_submit": "2b_remind_submit",
            "lo_tiep_theo": "2c_next_agent_batch",
            "kiem_dinh_va_duyet": "4a_validate_and_ocr",
        },
    )
    workflow.add_edge("2b_remind_submit", "2_deepseek_agent")
    workflow.add_edge("2c_next_agent_batch", "2_deepseek_agent")
    workflow.add_conditional_edges(
        "3_tool_node",
        dinh_tuyen_sau_tool,
        {
            "lo_tiep_theo": "2c_next_agent_batch",
            "da_nop_xong": "4a_validate_and_ocr",
            "tiep_tuc_agent": "2_deepseek_agent",
        },
    )
    workflow.add_edge("4a_validate_and_ocr", "4b_human_interrupt")
    workflow.add_conditional_edges(
        "4b_human_interrupt",
        dinh_tuyen_sau_review,
        {
            "thuc_thi_hang_loat": "5_apply_qdrant_and_log",
            "huy_khong_ghi": END,
        },
    )
    workflow.add_edge("5_apply_qdrant_and_log", END)

    # Khi bật interrupt() bắt buộc phải có checkpointer (mặc định dùng MemorySaver)
    bo_luu = checkpointer
    if co_tam_dung and bo_luu is None:
        bo_luu = MemorySaver()

    if bo_luu is not None:
        return workflow.compile(checkpointer=bo_luu)
    return workflow.compile()


def run_node(
    state: dict[str, Any],
    store: Any | None = None,
    llm_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Hàm chuẩn run_node(state) tương thích BaseNodeTester — chạy tới ReviewBatch 4 nhóm trên Mock Store."""
    kho_su_dung = store if store is not None else MockInMemoryChunkStore()
    app = build_update_chunk_graph(
        store=kho_su_dung,
        llm_runner=llm_runner,
        enable_interrupt=False,
    )
    ket_qua = app.invoke(state)
    # Chỉ trả về các khóa kết quả thuần JSON-serializable (bỏ danh sách object Message phức tạp)
    return {
        "new_so_hieu": ket_qua.get("new_so_hieu", ""),
        "document_effective_date": ket_qua.get("document_effective_date", ""),
        "proposed_actions": ket_qua.get("proposed_actions", []),
        "review_batch": ket_qua.get("review_batch", {}),
        "validation_errors": ket_qua.get("validation_errors", []),
        "approval_status": ket_qua.get("approval_status", "pending"),
        "agent_model_meta": ket_qua.get("agent_model_meta", {}),
        "tool_steps_used": ket_qua.get("tool_steps_used", 0),
        "tool_call_history": list(getattr(kho_su_dung, "call_history", [])),
        "audit_logs": ket_qua.get("audit_logs", []),
    }
