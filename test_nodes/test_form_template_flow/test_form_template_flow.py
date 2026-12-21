"""Bộ kiểm thử toàn diện cho luồng Biểu mẫu / Mẫu đơn (phân loại, trích xuất, Admin nạp, Router, Truy xuất & Trả lời).

Chạy kiểm thử độc lập (0 token, 100% deterministic):
    python test_nodes/test_form_template_flow/test_form_template_flow.py

Chạy kiểm thử trực tiếp trên Docker Qdrant + OpenRouter thật:
    python test_nodes/test_form_template_flow/test_form_template_flow.py --live
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
for _p in (
    str(PROJECT_ROOT),
    str(PROJECT_ROOT / "ingestion_chunk"),
    str(PROJECT_ROOT / "agent_update_chunk"),
    str(PROJECT_ROOT / "agent_node"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent_node.backend_utils import INTENT_FORM_TEMPLATE, INTENT_LAW, phan_loai_intent_cau_hoi
from agent_node import edu_rag_pipeline as rag_pipeline
from form_extractor import (
    kiem_tra_hop_dong_form_chunks,
    luu_cac_file_bieu_mau_doc_lap,
)
from legal_chunker import tach_mot_van_ban_luat


SAMPLE_FULL_FORM_TEXT = """Mẫu số 01. Đơn đề nghị thuyên chuyển

CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM
Độc lập - Tự do - Hạnh phúc

ĐƠN ĐỀ NGHỊ THUYÊN CHUYỂN

Kính gửi: ...................................................

Họ và tên: ..................................................
Ngày, tháng, năm sinh: ......................................
Số định danh cá nhân/CCCD: ..................................
Đơn vị công tác hiện nay: ...................................
Lý do đề nghị thuyên chuyển: ................................

..........., ngày .... tháng .... năm ......
NGƯỜI LÀM ĐƠN
(Ký và ghi rõ họ tên)"""


def tc01_form_vs_law_extraction() -> None:
    """TC-01: Tách đúng biểu mẫu nguyên vẹn ra khỏi kho luật và giữ nguyên phụ lục quy định luật."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        # 1. File văn bản luật có cả Điều luật + Phụ lục I (bảng luật) + Phụ lục II (Mẫu đơn)
        mixed_md = tmp_path / "mixed_law.md"
        mixed_md.write_text(
            "---\n"
            'so_hieu: "99/2026/NĐ-CP"\n'
            'ten_van_ban: "Nghị định thử nghiệm về nhà giáo"\n'
            'ngay_ban_hanh: "01/05/2026"\n'
            "---\n\n"
            "### Điều 1. Phạm vi điều chỉnh\n"
            "Nghị định này quy định chế độ thuyên chuyển và hỗ trợ nhà giáo trong các cơ sở giáo dục công lập.\n\n"
            "### Điều 2. Điều kiện thuyên chuyển\n"
            "Nhà giáo có thời gian công tác từ đủ 03 năm trở lên được xem xét thuyên chuyển công tác.\n\n"
            "Phụ lục I\n\n"
            "DANH MỤC ĐỊA BÀN ÁP DỤNG MỨC LƯƠNG TỐI THIỂU\n\n"
            "| STT | Địa bàn | Vùng |\n| --- | --- | --- |\n| 1 | Thành phố Hà Nội | Vùng I |\n| 2 | Thành phố Hồ Chí Minh | Vùng I |\n\n"
            "Phụ lục II\n\n"
            "| Tên mẫu | Nội dung |\n| --- | --- |\n| Mẫu số 01 | Đơn đề nghị thuyên chuyển |\n\n"
            f"{SAMPLE_FULL_FORM_TEXT}\n",
            encoding="utf-8",
        )
        res = tach_mot_van_ban_luat(
            tep_md=mixed_md,
            thong_tin_public={"public_source_path": "/public/laws/99-2026-nd-cp.pdf"},
            ban_do_url_du_phong={},
            cau_hinh_chunk={"max_parent_tokens": 1200, "max_annex_tokens": 900, "min_parent_chars": 40},
            thoi_diem_cap_nhat="2026-12-22T04:00:00+07:00",
        )
        law_titles = [p["law_clause_title"] for p in res["parent_chunks"]]
        forms = res["form_chunks"]

        assert any("Điều 1" in t for t in law_titles), f"Thiếu Điều 1 trong parent_chunks: {law_titles}"
        assert any("Điều 2" in t for t in law_titles), f"Thiếu Điều 2 trong parent_chunks: {law_titles}"
        assert any("Phụ lục I" in t for t in law_titles), f"Thiếu Phụ lục I (bảng luật): {law_titles}"
        assert not any("ĐƠN ĐỀ NGHỊ THUYÊN CHUYỂN" in p["text"] for p in res["parent_chunks"]), (
            "Biểu mẫu tuyệt đối KHÔNG được lọt vào parent_chunks của kho luật!"
        )
        assert len(forms) == 1, f"Kỳ vọng trích đúng 1 biểu mẫu, nhận {len(forms)}"
        assert "Đơn đề nghị thuyên chuyển" in forms[0]["form_title"]
        assert "NGƯỜI LÀM ĐƠN" in forms[0]["text"], "Nội dung biểu mẫu phải được giữ nguyên vẹn đến hết phần ký tên!"
        assert kiem_tra_hop_dong_form_chunks(forms) == []

        # 2. File biểu mẫu độc lập (không có Điều luật) -> 0 parent_chunks luật, 1 form_chunk
        standalone_md = tmp_path / "don_hoc_them.md"
        standalone_md.write_text(
            "---\n"
            'so_hieu: "MAU-HOC-THEM-01"\n'
            'ten_van_ban: "Đơn đăng ký học thêm của học sinh"\n'
            'ngay_ban_hanh: "15/08/2026"\n'
            "---\n\n"
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nĐộc lập - Tự do - Hạnh phúc\n\n"
            "ĐƠN ĐĂNG KÝ HỌC THÊM\n\n"
            "Kính gửi: Hiệu trưởng Trường ......................\n"
            "Tên em là: ........................................\n"
            "Học sinh lớp: .....................................\n"
            "Môn học đăng ký học thêm: .........................\n\n"
            "..........., ngày .... tháng .... năm ......\n"
            "NGƯỜI LÀM ĐƠN\n(Ký và ghi rõ họ tên)\n",
            encoding="utf-8",
        )
        res_st = tach_mot_van_ban_luat(
            tep_md=standalone_md,
            thong_tin_public={"public_source_path": "/public/laws/don-hoc-them.pdf"},
            ban_do_url_du_phong={},
            cau_hinh_chunk={"max_parent_tokens": 1200, "max_annex_tokens": 900, "min_parent_chars": 40},
            thoi_diem_cap_nhat="2026-12-22T04:00:00+07:00",
        )
        assert len(res_st["parent_chunks"]) == 0, "File đơn độc lập KHÔNG được sinh chunk luật!"
        assert len(res_st["form_chunks"]) == 1
        assert "học thêm" in res_st["form_chunks"][0]["form_title"].lower()

        # Kiểm tra ghi tệp đơn độc lập
        written = luu_cac_file_bieu_mau_doc_lap(res_st["form_chunks"], tmp_path, xoa_file_cu=True)
        assert len(written) == 1
        assert (tmp_path / written[0]).exists()
        assert "ĐƠN ĐĂNG KÝ HỌC THÊM" in (tmp_path / written[0]).read_text(encoding="utf-8")

        # 3. Hồi quy Lỗi 1: Phụ lục có bảng mục lục và các mẫu mã hậu tố chữ IN HOA (Mẫu 1A, Mẫu 2C, Mẫu 5E)
        upper_md = tmp_path / "upper_suffix_forms.md"
        upper_md.write_text(
            "---\n"
            'so_hieu: "142/2025/NĐ-CP"\n'
            'ten_van_ban: "Nghị định phân định thẩm quyền thử nghiệm"\n'
            'ngay_ban_hanh: "12/06/2025"\n'
            "---\n\n"
            "### Điều 1. Phạm vi điều chỉnh\n"
            "Nghị định này quy định về phân định thẩm quyền trong lĩnh vực giáo dục nghề nghiệp.\n\n"
            "### Điều 2. Hiệu lực thi hành\n"
            "Nghị định này có hiệu lực thi hành kể từ ngày ký ban hành.\n\n"
            "Phụ lục IX\n\n"
            "(Kèm theo Nghị định số 142/2025/NĐ-CP)\n\n"
            "| Mẫu 1A | Văn bản đề nghị cho phép thành lập cơ sở giáo dục |\n"
            "| --- | --- |\n"
            "| Mẫu 2C | Văn bản đề nghị chia, tách, sáp nhập cơ sở giáo dục |\n\n"
            "Mẫu 1A\n\n"
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nĐộc lập - Tự do - Hạnh phúc\n\n"
            "VĂN BẢN ĐỀ NGHỊ CHO PHÉP THÀNH LẬP\nKính gửi: Bộ Giáo dục và Đào tạo\n"
            "Tên tổ chức: ........................................\nĐịa chỉ: ........................................\n"
            "Người đại diện: ........................................\nNgày .... tháng .... năm ......\nKý tên\n\n"
            "Mẫu 2C. Văn bản đề nghị chia, tách, sáp nhập cơ sở giáo dục\n\n"
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nĐộc lập - Tự do - Hạnh phúc\n\n"
            "Kính gửi: Bộ Giáo dục và Đào tạo\n"
            "Tên cơ sở: ........................................\nLý do chia tách: ........................................\n"
            "Địa chỉ trụ sở: ........................................\nNgày .... tháng .... năm ......\nKý tên\n",
            encoding="utf-8",
        )
        res_up = tach_mot_van_ban_luat(
            tep_md=upper_md,
            thong_tin_public={"public_source_path": "/public/laws/142-2025.pdf"},
            ban_do_url_du_phong={},
            cau_hinh_chunk={"max_parent_tokens": 1200, "max_annex_tokens": 900, "min_parent_chars": 40},
            thoi_diem_cap_nhat="2026-12-22T04:55:00+07:00",
        )
        assert len(res_up["form_chunks"]) == 2, f"Lỗi 1 hồi quy: phải tách đúng 2 mẫu 1A & 2C, nhận {len(res_up['form_chunks'])}"
        up_codes = [f["form_code"] for f in res_up["form_chunks"]]
        assert up_codes == ["Mẫu 1A", "Mẫu 2C"], f"Mã mẫu hậu tố in hoa sai: {up_codes}"
        assert all("Phụ lục IX" not in f["form_code"] for f in res_up["form_chunks"])
        assert kiem_tra_hop_dong_form_chunks(res_up["form_chunks"]) == []

        # 4. Hồi quy Lỗi 2: Biểu mẫu bám liền sau khối chữ ký Điều cuối KHÔNG có tiêu đề Phụ lục (Học bạ THCS + Sổ theo dõi THPT)
        unheaded_md = tmp_path / "unheaded_trailing_forms.md"
        unheaded_md.write_text(
            "---\n"
            'so_hieu: "22/2021/TT-BGDĐT"\n'
            'ten_van_ban: "Thông tư đánh giá học sinh trung học"\n'
            'ngay_ban_hanh: "20/07/2021"\n'
            "---\n\n"
            "### Điều 1. Phạm vi điều chỉnh\n"
            "Thông tư này quy định việc đánh giá học sinh trung học cơ sở và trung học phổ thông.\n\n"
            "### Điều 22. Trách nhiệm thi hành\n"
            "Chủ tịch UBND cấp tỉnh, Giám đốc Sở Giáo dục và Đào tạo chịu trách nhiệm thi hành Thông tư này./.\n\n"
            "KT. BỘ TRƯỞNG\n\nTHỨ TRƯỞNG\n\nNguyễn Hữu Độ\n\n"
            "TRƯỜNG THCS:..................................................\n"
            "HỌC BẠ\nTRUNG HỌC CƠ SỞ\n"
            "(Mẫu ban hành kèm theo Thông tư số 22/2021/TT-BGDĐT ngày 20 tháng 7 năm 2021)\n\n"
            "Họ và tên học sinh:..................................................\n"
            "Ngày sinh:........ tháng........ năm..........\n"
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nĐộc lập - Tự do - Hạnh phúc\n"
            + ("Nội dung bảng điểm tổng hợp các môn học kỳ I và học kỳ II của học sinh trung học cơ sở. " * 14)
            + "\n\n| Tháng | Nhận xét | Ký tên |\n| --- | --- | --- |\n\n"
            "TRƯỜNG THPT:..................................................\n"
            "(Mẫu ban hành kèm theo Thông tư số 22/2021/TT-BGDĐT ngày 20 tháng 7 năm 2021)\n\n"
            "SỔ THEO DÕI VÀ ĐÁNH GIÁ HỌC SINH\nCẤP TRUNG HỌC PHỔ THÔNG\n"
            "LỚP..................\n"
            "HƯỚNG DẪN SỬ DỤNG SỔ THEO DÕI VÀ ĐÁNH GIÁ HỌC SINH\n"
            "1. Sổ theo dõi và đánh giá học sinh (theo lớp học) được quy định tại Điều lệ trường trung học cơ sở, trường trung học phổ thông.\n"
            "Họ và tên:......................................\nNgày sinh:........ tháng........ năm..........\n"
            "Ký tên, đóng dấu của Hiệu trưởng:..............................\n\n"
            "## Chú thích cuối trang (Footnotes)\n\n[^1]: Ghi chú minh họa.\n",
            encoding="utf-8",
        )
        res_un = tach_mot_van_ban_luat(
            tep_md=unheaded_md,
            thong_tin_public={"public_source_path": "/public/laws/22-2021.pdf"},
            ban_do_url_du_phong={},
            cau_hinh_chunk={"max_parent_tokens": 1200, "max_annex_tokens": 900, "min_parent_chars": 40},
            thoi_diem_cap_nhat="2026-12-22T04:55:00+07:00",
        )
        assert not any("HỌC BẠ" in p["text"] for p in res_un["parent_chunks"]), "Lỗi 2 hồi quy: Học bạ vẫn lọt vào kho luật!"
        assert len(res_un["form_chunks"]) == 2, f"Lỗi 2 hồi quy: phải tách đúng 2 biểu mẫu không tiêu đề, nhận {len(res_un['form_chunks'])}"
        assert "Học bạ Trung học cơ sở" in res_un["form_chunks"][0]["form_title"]
        assert "Trung học phổ thông" in res_un["form_chunks"][1]["form_title"], (
            f"Phải nhận đúng cấp THPT từ trang bìa (không nhầm THCS ở phần Hướng dẫn): {res_un['form_chunks'][1]['form_title']}"
        )
        assert "Chú thích cuối trang" not in res_un["form_chunks"][1]["text"]
        assert kiem_tra_hop_dong_form_chunks(res_un["form_chunks"]) == []


def tc02_agent_update_chunk_form_classifier_and_rollback() -> None:
    """TC-02: Luồng nạp mới agent_update_chunk dùng Agent phân loại biểu mẫu, nạp tách kho & rollback sạch."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    from graph import build_update_chunk_graph
    from qdrant_applier import rollback_batch
    from store import MockInMemoryChunkStore

    with tempfile.TemporaryDirectory() as tmp_dir:
        md_file = Path(tmp_dir) / "new_doc_with_form.md"
        md_file.write_text(
            "---\n"
            'so_hieu: "88/2026/TT-BGDĐT"\n'
            'ten_van_ban: "Thông tư hướng dẫn thuyên chuyển nhà giáo"\n'
            'ngay_ban_hanh: "10/06/2026"\n'
            "---\n\n"
            "### Điều 1. Đối tượng áp dụng\n"
            "Thông tư này áp dụng đối với nhà giáo giảng dạy tại cơ sở giáo dục công lập trên toàn quốc.\n\n"
            "Phụ lục\n\n"
            f"{SAMPLE_FULL_FORM_TEXT}\n",
            encoding="utf-8",
        )

        def mock_form_cls_runner(role, cfg, messages, max_tokens):
            """Giả lập DeepSeek phân loại và chuẩn hóa tên/tóm tắt biểu mẫu."""
            # Tìm chunk_id xuất hiện trong prompt XML
            import re

            cids = re.findall(r'chunk_id="([^"]+)"', str(messages[-1][1]))
            out = []
            for cid in cids:
                out.append(
                    {
                        "chunk_id": cid,
                        "chunk_kind": "form_template",
                        "form_code": "Mẫu số 01",
                        "form_title": "Đơn đề nghị thuyên chuyển nhà giáo",
                        "form_summary": "Mẫu đơn dùng cho nhà giáo đề nghị thuyên chuyển công tác.",
                        "reason": "Biểu mẫu có Quốc hiệu, Kính gửi, chỗ điền thông tin cá nhân và chữ ký.",
                    }
                )
            return {"content": json.dumps({"classifications": out}, ensure_ascii=False)}

        store = MockInMemoryChunkStore()
        app = build_update_chunk_graph(
            store=store,
            checkpointer=MemorySaver(),
            enable_interrupt=True,
            enable_ocr_check=False,
            enable_form_classifier=True,
            form_classifier_llm_runner=mock_form_cls_runner,
        )
        cfg_thread = {"configurable": {"thread_id": "test-form-ingest-01"}}
        paused = app.invoke({"new_markdown_path": str(md_file), "today_iso": "2026-12-22"}, config=cfg_thread)
        assert "__interrupt__" in paused
        rb = paused["review_batch"]
        assert rb["summary_counts"]["new_count"] == 1
        assert rb["summary_counts"]["form_template_count"] == 1
        form_review = rb["groups"]["FORM_TEMPLATE"][0]
        assert form_review["form_title"] == "Mẫu số 01 — Đơn đề nghị thuyên chuyển nhà giáo"
        assert form_review["law_clause_title"].startswith("[BIỂU MẪU]")

        # Duyệt hàng loạt
        approved_new = [x["review_id"] for x in rb["groups"]["NEW"]] + [form_review["review_id"]]
        done = app.invoke(
            Command(resume={"decision": "apply_batch", "approved_new_ids": approved_new}),
            config=cfg_thread,
        )
        summary = done["applied_summary"]
        assert summary["inserted_parents"] == 1
        assert summary["inserted_forms"] == 1
        assert len(store.parents) == 1, "Kho luật chỉ được chứa đúng 1 Điều luật!"
        assert len(store.forms) == 1, "Kho biểu mẫu phải chứa đúng 1 biểu mẫu nguyên vẹn!"

        # Rollback sạch cả luật lẫn biểu mẫu
        rb_res = rollback_batch(summary["batch_id"], store=store)
        assert rb_res["deleted_new_chunks"] >= 1
        assert rb_res["deleted_new_forms"] == 1
        assert len(store.parents) == 0
        assert len(store.forms) == 0


def tc03_intent_classification_and_node2_shortcircuit() -> None:
    """TC-03: Bộ phân loại intent phân biệt chính xác mẫu đơn vs câu hỏi luật; Node 2 bỏ qua LLM cho mẫu đơn."""
    positive_forms = [
        "Cho tôi xin mẫu đơn đăng ký học thêm của học sinh",
        "Tìm biểu mẫu đơn đề nghị miễn giảm học phí",
        "Tải mẫu đơn đề nghị thuyên chuyển giáo viên",
        "Mẫu số 04 Nghị định 66/2026/NĐ-CP",
        "Đơn đề nghị cấp học bổng chính sách",
        "Cho xin tờ khai bảo hiểm y tế",
        "Xem toàn văn phiếu đánh giá xếp loại chất lượng viên chức",
        "Trích xuất mẫu giấy xác nhận theo Nghị định 238/2025/NĐ-CP",
        "Cho mình mẫu đơn xin chuyển trường tiểu học",
    ]
    for q in positive_forms:
        got = phan_loai_intent_cau_hoi(q)
        assert got == INTENT_FORM_TEMPLATE, f"Phải nhận diện '{q}' là form_template, nhận '{got}'"

    negative_laws = [
        "Đơn vị sự nghiệp công lập tuyển dụng viên chức theo hình thức nào?",
        "Giáo viên đơn phương chấm dứt hợp đồng lao động cần báo trước bao lâu?",
        "Hồ sơ đề nghị miễn giảm học phí gồm những giấy tờ gì?",
        "Đơn đề nghị miễn giảm học phí nộp ở đâu và thời hạn giải quyết bao lâu?",
        "Điều kiện để sinh viên sư phạm được hỗ trợ học phí và sinh hoạt phí là gì?",
        "Mức phụ cấp ưu đãi nghề của giáo viên tiểu học là bao nhiêu?",
        "Thủ tục thuyên chuyển công tác đối với nhà giáo được quy định thế nào?",
    ]
    for q in negative_laws:
        got = phan_loai_intent_cau_hoi(q)
        assert got == INTENT_LAW, f"Không được phân loại nhầm câu hỏi luật '{q}' thành form_template!"

    # Kiểm tra Node 2 KHÔNG gọi LLM cho task mẫu đơn nhưng VẪN gọi LLM cho task luật
    mod2 = rag_pipeline.load_node_module("2_nodeTaskOrchestrator")
    llm_calls: list[str] = []

    def spy_n2_llm(role, cfg, messages, max_tokens):
        llm_calls.append(str(messages[-1][1]))
        return {
            "content": json.dumps({"q_policy": "Các quy định pháp luật về điều kiện miễn giảm học phí."}, ensure_ascii=False),
            "response_metadata": {"finish_reason": "stop"},
        }

    out2 = mod2.run_node(
        {
            "query_items": [
                {"id": "q1", "text": "Điều kiện để được miễn giảm học phí là gì?", "origin": "ai", "intent": "law"},
                {"id": "q2", "text": "Cho tôi xin mẫu đơn đề nghị miễn giảm học phí", "origin": "ai", "intent": "form_template"},
            ]
        },
        llm_runner=spy_n2_llm,
    )
    assert len(llm_calls) == 1, f"Node 2 chỉ được gọi LLM cho 1 câu luật, thực tế gọi {len(llm_calls)} lần!"
    assert out2["task_packages"][0]["intent"] == INTENT_LAW
    assert out2["task_packages"][1]["intent"] == INTENT_FORM_TEMPLATE
    assert out2["task_packages"][1]["route"] == "form_template"
    assert out2["node2_meta"]["law_task_count"] == 1
    assert out2["node2_meta"]["form_task_count"] == 1


def tc04_router_end_to_end_found_not_found_and_mixed() -> None:
    """TC-04: Kiểm thử Router LangGraph 4 kịch bản: tìm thấy mẫu đơn, không có mẫu đơn, từ chối mẫu sai & câu ghép luật+đơn."""
    from langgraph.checkpoint.memory import MemorySaver

    class _Pt:
        def __init__(self, pid: str, payload: dict[str, Any], score: float, vec: list[float]):
            self.id = pid
            self.payload = payload
            self.score = score
            self.vector = {"dense": vec}

    class _Resp:
        def __init__(self, points: list[_Pt]):
            self.points = points

    law_payload = {
        "chunk_id": "238-2025-nd-cp-d15-parent",
        "original_law_name": "Nghị định quy định về chính sách học phí (238/2025/NĐ-CP)",
        "law_clause_title": "Điều 15. Đối tượng được miễn học phí",
        "issue_date": "2025-09-03",
        "status": "active",
        "source_url": "https://vbpl.vn",
        "public_source_path": "/public/laws/10_Hoc-phi-va-cac-khoan-thu/238-2025-ND-CP_d215169.pdf",
        "updated_at": "2026-01-01",
        "law_references": [],
        "replaced_by_chunk_id": None,
        "char_start": 0,
        "content_sha256": "a" * 64,
        "text": "Điều 15. Học sinh tiểu học công lập không phải đóng học phí; các đối tượng hộ nghèo được miễn học phí.",
    }
    form_payload = {
        "chunk_id": "238-2025-nd-cp-form-phu-luc-iii-don-de-nghi-mien-giam-hoc-phi",
        "chunk_kind": "form_template",
        "form_code": "Phụ lục III",
        "form_title": "Phụ lục III — Đơn đề nghị miễn, giảm học phí",
        "law_clause_title": "Phụ lục III — Đơn đề nghị miễn, giảm học phí",
        "original_law_name": "Nghị định quy định về chính sách học phí (238/2025/NĐ-CP)",
        "form_summary": "Đơn đề nghị miễn, giảm học phí kèm theo Nghị định 238/2025/NĐ-CP.",
        "text": "Phụ lục III\nCỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nĐộc lập - Tự do - Hạnh phúc\n\nĐƠN ĐỀ NGHỊ MIỄN, GIẢM HỌC PHÍ\nKính gửi: ......\nHọ và tên: ......\nNGƯỜI LÀM ĐƠN\n(Ký và ghi rõ họ tên)",
        "extracted_form_path": "ingestion_chunk/output/extracted_forms/238-2025-nd-cp-form-phu-luc-iii.md",
        "public_source_path": "/public/laws/10_Hoc-phi-va-cac-khoan-thu/238-2025-ND-CP_d215169.pdf",
        "status": "active",
        "issue_date": "2025-09-03",
        "source_url": "https://vbpl.vn",
        "updated_at": "2026-01-01",
        "char_start": 5000,
        "content_sha256": "b" * 64,
    }

    queried_collections: list[str] = []

    class _RoutingMockQdrant:
        def collection_exists(self, name: str) -> bool:
            return name in ("edu_law_bge_m3", "edu_form_templates_bge_m3")

        def query_points(self, **kwargs):
            col = kwargs.get("collection_name")
            queried_collections.append(str(col))
            if col == "edu_form_templates_bge_m3":
                return _Resp([_Pt("f1", form_payload, 0.92, [1.0 if i == 0 else 0.0 for i in range(1024)])])
            out = []
            for k in range(7):
                p = dict(law_payload)
                if k > 0:
                    p["chunk_id"] = f"238-2025-nd-cp-d{15+k}-parent"
                    p["content_sha256"] = f"{k}" * 64
                    p["text"] = f"Điều {15+k}. Quy định bổ trợ học phí số {k}."
                out.append(_Pt(f"l{k}", p, 1.0 - k * 0.05, [1.0 if i == k else 0.0 for i in range(1024)]))
            return _Resp(out)

        def retrieve(self, **kwargs):
            return []

    def mock_embed(texts: list[str], cfg: dict[str, Any]) -> list[list[float]]:
        vecs = []
        for t in texts:
            if "chuyển trường sao hỏa" in t.lower():
                # Vector trực giao -> cosine = 0.0 (kích hoạt low_relevance không tìm thấy mẫu đơn)
                vecs.append([1.0 if i == 500 else 0.0 for i in range(1024)])
            else:
                vecs.append([1.0 if i == 0 else 0.0 for i in range(1024)])
        return vecs

    def mock_n2(role, cfg, messages, max_tokens):
        return {
            "content": json.dumps({"q_policy": "Quy định pháp luật về đối tượng được miễn học phí theo Nghị định 238/2025/NĐ-CP."}, ensure_ascii=False),
            "response_metadata": {"finish_reason": "stop"},
        }

    def mock_n6(role, cfg, messages, max_tokens):
        stage = cfg.get("_stage")
        human = str(messages[-1][1])
        if stage == "form_select":
            if "chuyển trường tiểu học" in human.lower():
                # Near-miss: chỉ có mẫu miễn giảm học phí nhưng user xin mẫu chuyển trường -> phải báo không khớp!
                return {
                    "content": json.dumps(
                        {
                            "matched": False,
                            "matched_chunk_ids": [],
                            "answer_text": "",
                            "missing_info_note": "Kho chỉ có đơn miễn giảm học phí, chưa có mẫu đơn chuyển trường tiểu học.",
                        },
                        ensure_ascii=False,
                    ),
                    "response_metadata": {"finish_reason": "stop"},
                }
            return {
                "content": json.dumps(
                    {
                        "matched": True,
                        "matched_chunk_ids": [form_payload["chunk_id"]],
                        "answer_text": (
                            "Đã tìm thấy mẫu đơn phù hợp: **Phụ lục III — Đơn đề nghị miễn, giảm học phí** "
                            "(Nghị định 238/2025/NĐ-CP). Bạn bấm vào thẻ trích dẫn để xem nguyên văn mẫu đơn."
                        ),
                        "missing_info_note": "",
                    },
                    ensure_ascii=False,
                ),
                "response_metadata": {"finish_reason": "stop"},
            }
        if stage == "verifier":
            return {
                "content": json.dumps({"verdict": "pass", "cleaned_answer_text": "", "kept_citation_chunk_ids": [law_payload["chunk_id"]]}, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }
        return {
            "content": json.dumps(
                {
                    "answer_status": "sufficient",
                    "answer_text": "Theo Điều 15 Nghị định 238/2025/NĐ-CP, học sinh tiểu học công lập không phải đóng học phí.",
                    "citations": [
                        {
                            "chunk_id": law_payload["chunk_id"],
                            "law_name": law_payload["original_law_name"],
                            "doc_code": "238/2025/NĐ-CP",
                            "article": "Điều 15",
                            "clause": "",
                            "point": "",
                            "quote_snippet": "học sinh tiểu học công lập không phải đóng học phí",
                        }
                    ],
                    "missing_info_note": "",
                },
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    def mock_n10a(role, cfg, messages, max_tokens):
        return {
            "content": json.dumps({"conversation_summary": "Tóm tắt lượt kiểm thử mẫu đơn và luật."}, ensure_ascii=False),
            "response_metadata": {"finish_reason": "stop"},
        }

    graph = rag_pipeline.build_downstream_graph(
        checkpointer=MemorySaver(),
        node2_llm_runner=mock_n2,
        node3_qdrant_client=_RoutingMockQdrant(),
        node3_embed_fn=mock_embed,
        node6_llm_runner=mock_n6,
        node10a_llm_runner=mock_n10a,
    )

    # Kịch bản A: 100% mẫu đơn CÓ trong kho -> KHÔNG chạm edu_law_bge_m3, trả nguyên văn đơn trong citations[0].parent_text
    queried_collections.clear()
    out_found = rag_pipeline.chay_sau_duyet_list(
        user_query="Cho tôi xin mẫu đơn đề nghị miễn giảm học phí",
        review_result={
            "review_action": "confirm",
            "query_items": [{"id": "q1", "text": "Mẫu đơn đề nghị miễn, giảm học phí", "origin": "ai", "intent": "form_template"}],
            "sub_queries": ["Mẫu đơn đề nghị miễn, giảm học phí"],
        },
        shared_graph=graph,
        thread_id="t-form-A",
    )
    assert "edu_law_bge_m3" not in queried_collections, f"Nhánh thuần mẫu đơn KHÔNG được truy vấn kho luật! {queried_collections}"
    assert "edu_form_templates_bge_m3" in queried_collections
    ans_a = out_found["answer_items"][0]
    assert ans_a["answer_status"] == "sufficient"
    assert ans_a["verification"]["status"] == "pass_form_template"
    assert len(ans_a["citations"]) == 1
    assert ans_a["citations"][0]["is_form_template"] is True
    assert ans_a["citations"][0]["parent_text"] == form_payload["text"], "Reference phải chứa NGUYÊN VẸN toàn bộ mẫu đơn!"
    assert ans_a["citations"][0]["quote_snippet"] == ""

    # Kịch bản B: Mẫu đơn KHÔNG tồn tại (cosine thấp = 0.0) -> báo chưa tìm được mẫu đơn này
    out_low = rag_pipeline.chay_sau_duyet_list(
        user_query="Cho tôi xin mẫu đơn chuyển trường sao hỏa",
        review_result={
            "review_action": "confirm",
            "query_items": [{"id": "q1", "text": "Mẫu đơn chuyển trường sao hỏa", "origin": "ai", "intent": "form_template"}],
            "sub_queries": ["Mẫu đơn chuyển trường sao hỏa"],
        },
        shared_graph=graph,
        thread_id="t-form-B",
    )
    ans_b = out_low["answer_items"][0]
    assert ans_b["answer_status"] == "insufficient"
    assert ans_b["citations"] == []
    assert "chưa tìm được mẫu đơn này" in ans_b["answer_text"].lower()

    # Kịch bản C: Near-miss (có ứng viên cosine cao nhưng khác loại đơn) -> DeepSeek từ chối chọn nhầm -> báo chưa tìm được
    out_near = rag_pipeline.chay_sau_duyet_list(
        user_query="Cho tôi xin mẫu đơn xin chuyển trường tiểu học",
        review_result={
            "review_action": "confirm",
            "query_items": [{"id": "q1", "text": "Mẫu đơn xin chuyển trường tiểu học", "origin": "ai", "intent": "form_template"}],
            "sub_queries": ["Mẫu đơn xin chuyển trường tiểu học"],
        },
        shared_graph=graph,
        thread_id="t-form-C",
    )
    ans_c = out_near["answer_items"][0]
    assert ans_c["answer_status"] == "insufficient"
    assert ans_c["citations"] == []
    assert "chưa tìm được mẫu đơn này" in ans_c["answer_text"].lower()

    # Kịch bản D: Câu ghép HỖN HỢP (t1=luật + t2=mẫu đơn) + kiểm tra lượt tiếp theo thuần mẫu đơn không rò rỉ t1 cũ!
    queried_collections.clear()
    out_mix = rag_pipeline.chay_sau_duyet_list(
        user_query="Điều kiện miễn giảm học phí là gì và cho xin mẫu đơn miễn giảm học phí?",
        review_result={
            "review_action": "confirm",
            "query_items": [
                {"id": "q1", "text": "Điều kiện để được miễn giảm học phí là gì?", "origin": "ai", "intent": "law"},
                {"id": "q2", "text": "Mẫu đơn đề nghị miễn, giảm học phí", "origin": "ai", "intent": "form_template"},
            ],
            "sub_queries": [
                "Điều kiện để được miễn giảm học phí là gì?",
                "Mẫu đơn đề nghị miễn, giảm học phí",
            ],
        },
        shared_graph=graph,
        thread_id="t-form-D",
    )
    assert "edu_law_bge_m3" in queried_collections and "edu_form_templates_bge_m3" in queried_collections
    assert len(out_mix["answer_items"]) == 2
    assert out_mix["answer_items"][0]["citations"][0]["chunk_id"] == law_payload["chunk_id"]
    assert out_mix["answer_items"][1]["citations"][0]["is_form_template"] is True
    assert out_mix["answer_items"][1]["citations"][0]["parent_text"] == form_payload["text"]
    assert out_mix["all_list_done"] is True

    # Lượt 2 trên CÙNG thread_id t-form-D chỉ hỏi 1 mẫu đơn -> không rò rỉ t1 luật của lượt 1!
    queried_collections.clear()
    out_turn2 = rag_pipeline.chay_sau_duyet_list(
        user_query="Cho xin lại mẫu đơn miễn giảm học phí",
        review_result={
            "review_action": "confirm",
            "query_items": [{"id": "q1", "text": "Mẫu đơn đề nghị miễn, giảm học phí", "origin": "ai", "intent": "form_template"}],
            "sub_queries": ["Mẫu đơn đề nghị miễn, giảm học phí"],
        },
        shared_graph=graph,
        thread_id="t-form-D",
    )
    assert "edu_law_bge_m3" not in queried_collections
    assert len(out_turn2["answer_items"]) == 1
    assert out_turn2["answer_items"][0]["citations"][0]["is_form_template"] is True


    # Xóa sạch vector mock khỏi lớp đệm BGE-M3 dùng chung sau TC-04 để không ảnh hưởng bài test live
    rag_pipeline.load_node_module("3_nodeHybridRetrieve")._EMBEDDING_BUFFER.clear()


def main() -> int:
    parser = argparse.ArgumentParser(description="Kiểm thử luồng Biểu mẫu / Mẫu đơn")
    parser.add_argument("--live", action="store_true", help="Chạy kiểm thử trực tiếp trên Docker Qdrant + OpenRouter")
    args = parser.parse_args()

    tests = [
        ("TC-01", "Tách biểu mẫu nguyên vẹn khỏi kho luật & giữ bảng luật", tc01_form_vs_law_extraction),
        ("TC-02", "Agent phân loại biểu mẫu khi nạp mới + duyệt Admin + rollback", tc02_agent_update_chunk_form_classifier_and_rollback),
        ("TC-03", "Phân loại intent mẫu đơn vs câu hỏi luật + Node 2 short-circuit", tc03_intent_classification_and_node2_shortcircuit),
        ("TC-04", "Router LangGraph: tìm thấy đơn, không thấy đơn, từ chối near-miss, câu ghép & đa lượt", tc04_router_end_to_end_found_not_found_and_mixed),
    ]

    passed = 0
    for code, desc, fn in tests:
        try:
            fn()
            print(f"[PASS] {code}: {desc}")
            passed += 1
        except Exception as err:
            print(f"[FAIL] {code}: {desc} -> {err}")
            raise

    if args.live:
        from ingest_qdrant import nap_bien_moi_truong_tu_env

        nap_bien_moi_truong_tu_env(PROJECT_ROOT / ".env")
        app_live = rag_pipeline.build_edu_rag_graph(use_default_memory=True)

        # Live 1: Tìm mẫu đơn CÓ THẬT trong kho (Đơn đăng ký học thêm / Đơn đề nghị thuyên chuyển / Miễn giảm học phí)
        live_found = rag_pipeline.chay_luot_hoi(
            app_live,
            user_query="Cho tôi xin mẫu đơn đề nghị thuyên chuyển của nhà giáo",
            thread_id="live-form-1",
        )
        ans_f = live_found["answer_items"][0]
        print(
            f"[LIVE-FOUND] status={ans_f['answer_status']} | cites={len(ans_f['citations'])} | "
            f"title={ans_f['citations'][0]['article'] if ans_f['citations'] else 'NONE'} | "
            f"full_len={len(ans_f['citations'][0]['parent_text']) if ans_f['citations'] else 0}"
        )
        assert ans_f["answer_status"] == "sufficient" and len(ans_f["citations"]) >= 1
        assert ans_f["citations"][0]["is_form_template"] is True
        assert len(ans_f["citations"][0]["parent_text"]) >= 500

        # Live 2: Tìm mẫu đơn KHÔNG CÓ trong kho -> bắt buộc báo chưa tìm được mẫu đơn này
        live_missing = rag_pipeline.chay_luot_hoi(
            app_live,
            user_query="Cho tôi xin mẫu đơn xin chuyển trường tiểu học của học sinh",
            thread_id="live-form-2",
        )
        ans_m = live_missing["answer_items"][0]
        print(
            f"[LIVE-MISSING] status={ans_m['answer_status']} | cites={len(ans_m['citations'])} | "
            f"text={ans_m['answer_text'][:120]}"
        )
        assert ans_m["answer_status"] == "insufficient" and len(ans_m["citations"]) == 0
        assert "chưa tìm được mẫu đơn này" in ans_m["answer_text"].lower()

        # Live 3: Câu ghép luật + mẫu đơn
        live_mix = rag_pipeline.chay_luot_hoi(
            app_live,
            user_query="Học sinh tiểu học công lập có phải đóng học phí không và cho tôi xin mẫu đơn đề nghị miễn giảm học phí?",
            thread_id="live-form-3",
        )
        print(f"[LIVE-MIX] tasks={len(live_mix['answer_items'])} | intents={[a.get('intent', 'law') for a in live_mix['answer_items']]}")
        for a in live_mix["answer_items"]:
            print(f"   - {a['task_id']} ({a.get('intent','law')}): status={a['answer_status']} cites={len(a['citations'])}")
        assert len(live_mix["answer_items"]) >= 2
        assert any(a.get("intent") == INTENT_FORM_TEMPLATE and a["answer_status"] == "sufficient" for a in live_mix["answer_items"])
        assert any(a.get("intent", INTENT_LAW) == INTENT_LAW and a["answer_status"] in ("sufficient", "partial") for a in live_mix["answer_items"])

    print(f"\nTỔNG KẾT: {passed}/{len(tests)} PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
