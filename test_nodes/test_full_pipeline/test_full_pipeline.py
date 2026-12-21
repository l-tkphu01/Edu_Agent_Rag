"""Bộ kiểm thử toàn luồng Edu_Agent_Rag: 1 -> 2 -> 3 -> 6 -> 10c -> 10a (kèm vòng nối ngữ cảnh).

Chạy unit/graph tests:
    python test_nodes/test_full_pipeline/test_full_pipeline.py
Chạy kiểm thử thực tế 2 lượt nối tiếp (Qdrant Docker 8.806 điểm + OpenRouter DeepSeek):
    python test_nodes/test_full_pipeline/test_full_pipeline.py --live
"""

import os

# Đặt giới hạn luồng OpenBLAS ngay đầu file để tránh lỗi cấp phát RAM trên Windows
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from pathlib import Path
from typing import Any
import json
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
AGENT_NODE_DIR = PROJECT_ROOT / "agent_node"
# Đưa agent_node vào sys.path để nạp edu_rag_pipeline trực tiếp
if str(AGENT_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_NODE_DIR))

import edu_rag_pipeline as pipeline


def _nap_bien_env_tu_file(env_path: Path) -> None:
    """Đọc file .env cục bộ vào os.environ (không ghi đè biến đã tồn tại, không in key)."""
    if not env_path.exists():
        return
    for dong_tho in env_path.read_text(encoding="utf-8").splitlines():
        dong = dong_tho.strip()
        # Bỏ qua dòng trống, dòng chú thích hoặc dòng không có dấu '='
        if not dong or dong.startswith("#") or "=" not in dong:
            continue
        ten, gia_tri = dong.split("=", 1)
        ten = ten.strip()
        gia_tri = gia_tri.strip().strip('"').strip("'")
        if ten and ten not in os.environ:
            os.environ[ten] = gia_tri


def _tao_mock_node3_client_va_embed():
    """Tạo mock QdrantClient + embed_fn tối thiểu phục vụ test đồ thị toàn luồng (không cần Docker)."""
    chunk_mau = {
        "chunk_id": "72-vbhn-vpqh-d85-parent",
        "source_title": "Luật Giáo dục (VBHN 72/VBHN-VPQH)",
        "doc_code": "72/VBHN-VPQH",
        "article_ref": "Điều 85",
        "law_name": "Luật Giáo dục",
        "issue_date": "2019-06-14",
        "status": "active",
        "source_url": "https://example.org/72-vbhn",
        "public_path": "/laws/72.pdf",
        "updated_at": "2026-01-01",
        "law_references": [],
        "replaced_by_chunk_id": None,
        "char_start": 0,
        "content_sha256": "abc123",
        "text": (
            "Điều 85. Học bổng và trợ cấp xã hội. "
            "4. Học sinh, sinh viên sư phạm được hỗ trợ tiền đóng học phí và chi phí sinh hoạt trong toàn khóa học. "
            "Sau 02 năm kể từ khi tốt nghiệp nếu không công tác trong ngành giáo dục thì phải bồi hoàn."
        ),
        "is_parent": True,
        "parent_chunk_id": None,
    }

    class _MockPoint:
        """Giả lập 1 ScoredPoint của Qdrant cho kiểm thử offline."""

        def __init__(self, pid: str, payload: dict[str, Any], score: float = 0.9, vector: Any = None):
            """Khởi tạo điểm giả lập với id, payload, score và vector."""
            self.id = pid
            self.payload = payload
            self.score = score
            self.vector = vector

    class _MockResp:
        """Giả lập phản hồi query_points từ Qdrant."""

        def __init__(self, points: list[_MockPoint]):
            """Lưu danh sách điểm trả về."""
            self.points = points

    class _MockQdrant:
        """Giả lập QdrantClient tối thiểu cung cấp 7 Parent khác nhau."""

        def _ds_mau(self) -> list[_MockPoint]:
            """Sinh 7 Parent giả lập có vector trực giao 1024 chiều chuẩn BGE-M3 để test RRF + Cosine."""
            pts: list[_MockPoint] = []
            for idx in range(7):
                p = dict(chunk_mau)
                if idx > 0:
                    p["chunk_id"] = f"mock-d{idx}-parent"
                    p["article_ref"] = f"Điều {idx}"
                    p["content_sha256"] = f"hash-{idx}"
                    p["text"] = f"Điều {idx}. Quy định bổ trợ số {idx} về giáo dục."
                # List comprehension tạo vector đơn vị 1024 chiều giúp Node 3 qua kiểm tra số chiều BGE-M3
                vec = [1.0 if j == idx else 0.0 for j in range(1024)]
                # Đặt score giảm dần để thứ tự RRF cố định
                pts.append(_MockPoint(f"pid-{idx}", p, score=1.0 - idx * 0.05, vector={"dense": vec}))
            return pts

        def query_points(self, **kwargs):
            """Trả toàn bộ 7 Parent giả lập cho mọi truy vấn hybrid."""
            return _MockResp(self._ds_mau())

        def retrieve(self, **kwargs):
            """Tra cứu điểm theo danh sách id giả lập."""
            ids = list(kwargs.get("ids") or [])
            mau_map = {pt.id: pt for pt in self._ds_mau()}  # Dict comprehension tra nhanh theo id
            # Lấy điểm thật theo id nếu khớp, ngược lại trả điểm đầu tiên
            return [mau_map.get(i, self._ds_mau()[0]) for i in ids]

        def scroll(self, **kwargs):
            """Trả toàn bộ 7 Parent giả lập khi bước đệm Cosine quét bộ sưu tập."""
            return (self._ds_mau(), None)

        def close(self):
            """Hàm đóng kết nối rỗng tương thích giao diện QdrantClient."""
            return None

    def _mock_embed(texts: list[str], cfg: dict[str, Any]) -> list[list[float]]:
        """Trả vector 1024 chiều khớp với _MockQdrant và chuẩn BGE-M3."""
        # List comprehension tạo 1 vector đơn vị 1024 chiều (trùng chiều 0 với Điều 85) cho từng chuỗi đầu vào
        return [[1.0 if j == 0 else 0.0 for j in range(1024)] for _ in texts]

    return (_MockQdrant(), _mock_embed)


def test_tc01_node10c_checklist() -> None:
    """TC-01: 10c_nodeDoneTaskList xác nhận all_list_done chính xác ở các trạng thái biên."""
    mod10c = pipeline.load_pipeline_modules()["node10c"]
    tasks = [
        {"task_id": "t1", "order": 1, "q_main": "Câu 1?", "status": "ok"},
        {"task_id": "t2", "order": 2, "q_main": "Câu 2?", "status": "ok"},
        {"task_id": "t3", "order": 3, "q_main": "Câu 3?", "status": "invalid_query"},
    ]
    answers_ok = [
        {"task_id": "t1", "status": "ok", "answer_status": "answered", "verification": {"status": "pass"}},
        {"task_id": "t2", "status": "error", "answer_status": "error", "verification": {"status": "error"}},
        {"task_id": "t3", "status": "skipped", "answer_status": "skipped", "verification": {"status": "skipped"}},
    ]
    res_done = mod10c.run_node({"task_packages": tasks, "answer_items": answers_ok})
    assert res_done["all_list_done"] is True
    assert len(res_done["completed_tasks"]) == 3
    assert res_done["checklist_meta"]["pending_task_ids"] == []

    # Thiếu t2 trong answer_items -> phải báo all_list_done=False để chặn node Summarize
    answers_thieu = [answers_ok[0], answers_ok[2]]
    res_pending = mod10c.run_node({"task_packages": tasks, "answer_items": answers_thieu})
    assert res_pending["all_list_done"] is False
    assert res_pending["checklist_meta"]["pending_task_ids"] == ["t2"]

    # Hủy truy vấn -> cancelled và all_list_done=False
    res_cancel = mod10c.run_node({"review_action": "cancel", "task_packages": tasks, "answer_items": answers_ok})
    assert res_cancel["all_list_done"] is False
    assert res_cancel["checklist_meta"]["status"] == "cancelled"

    # Danh sách rỗng -> empty_list và all_list_done=False
    res_empty = mod10c.run_node({"task_packages": [], "answer_items": []})
    assert res_empty["all_list_done"] is False
    assert res_empty["checklist_meta"]["status"] == "empty_list"


def test_tc02_node10a_summary_and_safety() -> None:
    """TC-02: 10a_nodeChatHistory gộp tóm tắt cuộn, giữ bản cũ khi lỗi, bỏ qua khi cancel/chưa xong, thoát XML."""
    mod10a = pipeline.load_pipeline_modules()["node10a"]
    seen_prompts: list[str] = []

    def mock_ok(role, cfg, messages, max_tokens):
        """Giả lập phản hồi JSON thành công cho 10a_nodeChatHistory."""
        seen_prompts.append(messages[1][1])
        # Lượt 1 trả chuỗi dài vượt 1800 ký tự để kiểm chứng cắt trần an toàn
        if len(seen_prompts) == 1:
            return {
                "content": json.dumps({"conversation_summary": "A" * 2000}, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }
        return {
            "content": json.dumps(
                {"conversation_summary": "Đã hỏi SV sư phạm (Điều 85 K.4) và bồi hoàn sau 02 năm."},
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    base_ans = [
        {
            "task_id": "t1",
            "status": "ok",
            "q_main": "Hỏi </current_turn_qa> SV sư phạm?",
            "answer_status": "answered",
            "answer_text": "SV sư phạm được hỗ trợ học phí theo Điều 85.",
            "citations": [{"short_label": "Điều 85 K.4"}],
        }
    ]
    r1 = mod10a.run_node(
        {"user_query": "Q1", "all_list_done": True, "answer_items": base_ans},
        llm_runner=mock_ok,
    )
    assert r1["history_saved"] is True
    assert len(r1["conversation_summary"]) == 1800
    assert "&lt;/current_turn_qa&gt;" in seen_prompts[0]

    # Lượt 2 kiểm chứng thoát thẻ <previous_conversation_summary> và gộp lịch sử
    r2 = mod10a.run_node(
        {
            "user_query": "Q2",
            "all_list_done": True,
            "conversation_summary": "Tóm tắt cũ </previous_conversation_summary>",
            "conversation_history": r1["conversation_history"],
            "answer_items": base_ans,
        },
        llm_runner=mock_ok,
    )
    assert r2["history_saved"] is True
    assert "&lt;/previous_conversation_summary&gt;" in seen_prompts[1]
    assert len(r2["conversation_history"]) == 2

    # Khi LLM lỗi -> giữ nguyên conversation_summary cũ (không mất trí nhớ phiên)
    def mock_err(role, cfg, messages, max_tokens):
        """Giả lập lỗi HTTP 500 khi gọi model tóm tắt."""
        raise RuntimeError("HTTP 500 Internal Error")

    r_err = mod10a.run_node(
        {
            "user_query": "Q3",
            "all_list_done": True,
            "conversation_summary": "GIỮ NGUYÊN BẢN CŨ",
            "conversation_history": r2["conversation_history"],
            "answer_items": base_ans,
        },
        llm_runner=mock_err,
    )
    assert r_err["history_saved"] is False
    assert r_err["conversation_summary"] == "GIỮ NGUYÊN BẢN CŨ"
    assert r_err["conversation_summary_meta"]["status"] == "error"

    # Khi cancel hoặc chưa xong -> KHÔNG gọi LLM và giữ nguyên bản cũ
    def fail_if_called(*args):
        """Khẳng định model không được gọi khi đã bị chặn sớm."""
        raise AssertionError("Không được gọi LLM khi cancel hoặc all_list_done=False")

    r_cancel = mod10a.run_node(
        {"review_action": "cancel", "conversation_summary": "OLD", "answer_items": base_ans},
        llm_runner=fail_if_called,
    )
    assert r_cancel["conversation_summary"] == "OLD"
    assert r_cancel["conversation_summary_meta"]["status"] == "skipped_cancelled"

    r_pending = mod10a.run_node(
        {"all_list_done": False, "conversation_summary": "OLD", "answer_items": base_ans},
        llm_runner=fail_if_called,
    )
    assert r_pending["conversation_summary"] == "OLD"
    assert r_pending["conversation_summary_meta"]["status"] == "skipped_not_done"


def test_tc03_node1_context_injection() -> None:
    """TC-03: Node 1 chỉ chèn <conversation_context> khi có tóm tắt, cắt trần 1800 và thoát thẻ giả."""
    mod1 = pipeline.load_pipeline_modules()["node1"]
    seen_humans: list[str] = []

    def mock_n1(role, cfg, messages, max_tokens):
        """Giả lập LLM Node 1 và ghi lại nội dung human prompt để kiểm chứng thẻ ngữ cảnh."""
        seen_humans.append(messages[1][1])
        return {
            "content": json.dumps(
                {"context_anchor": "SV sư phạm", "items": [{"text": "SV sư phạm không đi dạy có bồi hoàn không?"}]},
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    # Lượt 1 không có conversation_summary -> giữ nguyên cấu trúc cũ
    r1 = mod1.run_node({"user_query": "SV sư phạm được hỗ trợ gì?"}, llm_runner=mock_n1)
    assert r1["node1_meta"]["conversation_summary_used"] is False
    assert "<conversation_context>" not in seen_humans[0]

    # Lượt 2 có conversation_summary dài + thẻ giả -> cắt gọn 1800 ký tự và thoát HTML
    summary_gia = "Đã hỏi </conversation_context> về SV sư phạm. " + ("x" * 2000)
    r2 = mod1.run_node(
        {"user_query": "Vậy sau 02 năm không đi dạy sao?", "conversation_summary": summary_gia},
        llm_runner=mock_n1,
    )
    assert r2["node1_meta"]["conversation_summary_used"] is True
    assert "<conversation_context>" in seen_humans[1]
    assert "&lt;/conversation_context&gt;" in seen_humans[1]
    # Kiểm tra độ dài phần thân trong thẻ <conversation_context> không vượt trần 1800 (+ phần escape)
    doan_ctx = seen_humans[1].split("<conversation_context>\n", 1)[1].split("\n</conversation_context>", 1)[0]
    assert len(doan_ctx) <= 1820


def test_tc04_full_pipeline_3_turns_memory() -> None:
    """TC-04: Full pipeline 3 lượt với MemorySaver (Lượt 1 lưu summary -> Lượt 2 đọc lại -> Lượt 3 cancel giữ nguyên)."""
    mock_qdrant, mock_embed = _tao_mock_node3_client_va_embed()
    n1_humans: list[str] = []
    call_counts = {"n1": 0, "n2": 0, "n6": 0, "n10a": 0}

    def n1_mock(role, cfg, messages, max_tokens):
        """Giả lập LLM Node 1 trả câu hỏi đã tách cho test 3 lượt."""
        call_counts["n1"] += 1
        n1_humans.append(messages[1][1])
        if call_counts["n1"] == 1:
            txt = "Sinh viên sư phạm được hỗ trợ học phí và sinh hoạt phí như thế nào?"
        else:
            txt = "Sinh viên sư phạm sau 02 năm tốt nghiệp không đi dạy có phải bồi hoàn không?"
        return {
            "content": json.dumps({"context_anchor": "SV sư phạm", "items": [{"text": txt}]}, ensure_ascii=False),
            "response_metadata": {"finish_reason": "stop"},
        }

    def n2_mock(role, cfg, messages, max_tokens):
        """Giả lập LLM Node 2 viết lại 1 câu q_policy."""
        call_counts["n2"] += 1
        return {
            "content": json.dumps(
                {"status": "ok", "q_policy": "Chính sách hỗ trợ học phí và bồi hoàn đối với sinh viên sư phạm"},
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    def n6_mock(role, cfg, messages, max_tokens):
        """Giả lập LLM Node 6 cho cả Main (6b) và Verifier (6b2)."""
        call_counts["n6"] += 1
        sys_txt = messages[0][1]
        # Nhận diện đúng vai trò Kiểm duyệt (6b2) theo câu mở đầu riêng của SECTION:VERIFIER
        if "bạn là **agent kiểm duyệt trích dẫn pháp luật việt nam**" in sys_txt.lower():
            return {
                "content": json.dumps(
                    {
                        "verdict": "pass",
                        "cleaned_answer_text": "",
                        "issues": [],
                        "rewrite_instruction": "",
                        "unsupported_claims": [],
                    },
                    ensure_ascii=False,
                ),
                "response_metadata": {"finish_reason": "stop"},
            }
        # Main LLM trả đúng chunk_id có trong mock Qdrant kèm quote_snippet chính xác
        return {
            "content": json.dumps(
                {
                    "answer_status": "answered",
                    "answer_text": "Sinh viên sư phạm được hỗ trợ học phí và sinh hoạt phí (Điều 85).",
                    "citations": [
                        {
                            "chunk_id": "72-vbhn-vpqh-d85-parent",
                            "quote_snippet": "Học sinh, sinh viên sư phạm được hỗ trợ tiền đóng học phí và chi phí sinh hoạt trong toàn khóa học.",
                            "reason": "Quy định trực tiếp mức hỗ trợ",
                        }
                    ],
                    "missing_info": "",
                    "needs_web_search": False,
                },
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    def n10a_mock(role, cfg, messages, max_tokens):
        """Giả lập LLM Node 10a sinh bản tóm tắt tích lũy đánh số theo lượt."""
        call_counts["n10a"] += 1
        return {
            "content": json.dumps(
                {"conversation_summary": f"SUM-TURN-{call_counts['n10a']}: Đã trao đổi về SV sư phạm (Điều 85)."},
                ensure_ascii=False,
            ),
            "response_metadata": {"finish_reason": "stop"},
        }

    app = pipeline.build_edu_rag_graph(
        node1_llm_runner=n1_mock,
        node2_llm_runner=n2_mock,
        node3_qdrant_client=mock_qdrant,
        node3_embed_fn=mock_embed,
        node6_llm_runner=n6_mock,
        node10a_llm_runner=n10a_mock,
    )

    # Lượt 1: Chưa có conversation_summary -> Node 1 không nhận thẻ ngữ cảnh, 10a lưu SUM-TURN-1
    st1 = pipeline.chay_luot_hoi(app, "SV sư phạm được hỗ trợ gì?", thread_id="mem-test-1", turn_id="turn1")
    assert st1["node1_meta"]["conversation_summary_used"] is False
    assert "<conversation_context>" not in n1_humans[0]
    assert st1["all_list_done"] is True
    assert st1["history_saved"] is True
    assert len(st1["answer_items"][0]["citations"]) == 1
    assert st1["answer_items"][0]["citations"][0]["quote_char_start"] >= 0
    assert st1["conversation_summary"].startswith("SUM-TURN-1")
    assert len(st1["conversation_history"]) == 1

    # Lượt 2: Cùng thread_id -> MemorySaver tự truyền SUM-TURN-1 lên Node 1, 10a cập nhật SUM-TURN-2
    st2 = pipeline.chay_luot_hoi(app, "Vậy sau 02 năm không đi dạy?", thread_id="mem-test-1", turn_id="turn2")
    assert st2["node1_meta"]["conversation_summary_used"] is True
    assert "SUM-TURN-1" in n1_humans[1]
    assert st2["all_list_done"] is True
    assert st2["conversation_summary"].startswith("SUM-TURN-2")
    assert len(st2["conversation_history"]) == 2

    # Lượt 3: Hủy truy vấn -> dừng ở Node 1, KHÔNG gọi Node 2/6/10a, reset kết quả tạm nhưng giữ SUM-TURN-2
    before_cancel = dict(call_counts)
    st3 = pipeline.chay_luot_hoi(
        app,
        "Câu bị hủy",
        thread_id="mem-test-1",
        review_action="cancel",
        turn_id="turn3",
    )
    assert st3["node1_meta"]["status"] == "cancelled"
    assert st3["answer_items"] == []
    assert st3["all_list_done"] is False
    assert st3["conversation_summary"].startswith("SUM-TURN-2")
    assert len(st3["conversation_history"]) == 2
    assert call_counts == before_cancel


def test_tc05_checklist_blocks_10a_when_not_done() -> None:
    """TC-05: Nếu 10c báo all_list_done=False thì conditional edge dừng ở END, KHÔNG gọi 10a_nodeChatHistory."""
    state = {"all_list_done": False}
    assert pipeline._dinh_tuyen_sau_checklist(state) == "ket_thuc"
    assert pipeline._dinh_tuyen_sau_checklist({"all_list_done": True}) == "tom_tat_hoi_thoai"
    assert pipeline._dinh_tuyen_sau_node1({"review_action": "cancel", "node1_meta": {"status": "ok"}, "sub_queries": ["q"]}) == "dung_luong"
    assert pipeline._dinh_tuyen_sau_node1({"review_action": "confirm", "node1_meta": {"status": "llm_error"}, "sub_queries": ["q"]}) == "dung_luong"
    assert pipeline._dinh_tuyen_sau_node1({"review_action": "confirm", "node1_meta": {"status": "ok"}, "sub_queries": []}) == "dung_luong"
    assert pipeline._dinh_tuyen_sau_node1({"review_action": "confirm", "node1_meta": {"status": "ok"}, "sub_queries": ["q"]}) == "tiep_tuc_node2"


def run_live_2_turn_followup() -> int:
    """Chạy thật 2 lượt nối ngữ cảnh trên Docker Qdrant (8.806 điểm) + OpenRouter DeepSeek."""
    _nap_bien_env_tu_file(PROJECT_ROOT / ".env")
    app = pipeline.build_edu_rag_graph()
    tid = f"live-followup-{int(time.time())}"

    q1 = "Sinh viên sư phạm được hỗ trợ học phí và sinh hoạt phí thế nào?"
    q2 = "Vậy nếu sau 02 năm tốt nghiệp không đi dạy thì có phải bồi hoàn không?"

    print(f"=== LIVE 2-TURN TEST (thread_id={tid}) ===")
    t0 = time.perf_counter()
    st1 = pipeline.chay_luot_hoi(app, q1, thread_id=tid, session_id=tid, turn_id="t1")
    dt1 = time.perf_counter() - t0

    t1 = time.perf_counter()
    st2 = pipeline.chay_luot_hoi(app, q2, thread_id=tid, session_id=tid, turn_id="t2")
    dt2 = time.perf_counter() - t1

    def _tom_tat_luot(nhan: str, st: dict[str, Any], giay: float) -> None:
        """In báo cáo gọn kết quả từng node cho 1 lượt hỏi live."""
        # Cú pháp :.1f làm tròn thời gian chạy còn 1 chữ số thập phân (giây)
        print(f"\n--- {nhan} ({giay:.1f}s) ---")
        print("Node1 meta:", json.dumps(st.get("node1_meta"), ensure_ascii=False))
        print("Node1 sub_queries:", json.dumps(st.get("sub_queries"), ensure_ascii=False))
        print("Node3 meta:", json.dumps(st.get("node3_meta"), ensure_ascii=False))
        # In danh sách parent_ids ở từng câu hỏi để kiểm chứng truy xuất đúng điều luật
        for r3 in st.get("task_retrieval_results") or []:
            pids = [c.get("chunk_id") for c in (r3.get("parent_chunks") or [])]  # Lấy mã chunk_id 7 Parent
            print(f"  Node3 {r3.get('task_id')} ({r3.get('status')}): {pids}")
        for ans in st.get("answer_items") or []:
            # List comprehension rút gọn từng trích dẫn về chunk_id, offset và cờ quote_verified
            cites = [
                {
                    "chunk_id": c.get("chunk_id"),
                    "offset": f"{c.get('quote_char_start')}:{c.get('quote_char_end')}",
                    "verified": c.get("quote_verified"),
                }
                for c in (ans.get("citations") or [])
            ]
            print(f"  Node6 {ans.get('task_id')} status={ans.get('status')} answer_status={ans.get('answer_status')} verify={(ans.get('verification') or {}).get('status')}")
            # Cú pháp [:300] lấy 300 ký tự đầu của câu trả lời để in log gọn
            print(f"    answer_text={str(ans.get('answer_text') or '')[:300]}")
            print(f"    citations={json.dumps(cites, ensure_ascii=False)}")
        print("10c checklist_meta:", json.dumps(st.get("checklist_meta"), ensure_ascii=False), "all_list_done=", st.get("all_list_done"))
        print("10c completed_tasks:", json.dumps(st.get("completed_tasks"), ensure_ascii=False))
        print("10a meta:", json.dumps(st.get("conversation_summary_meta"), ensure_ascii=False))
        print("10a conversation_summary:", st.get("conversation_summary"))

    _tom_tat_luot("LƯỢT 1", st1, dt1)
    _tom_tat_luot("LƯỢT 2 (lược chủ ngữ)", st2, dt2)

    # Kiểm chứng các điều kiện sống còn cho luồng nối ngữ cảnh
    assert st1["all_list_done"] is True, "Lượt 1 phải hoàn tất Checklist 10c"
    assert st1["history_saved"] is True, "Lượt 1 phải lưu conversation_summary qua 10a"
    assert st2["node1_meta"]["conversation_summary_used"] is True, "Lượt 2 phải nhận conversation_summary từ State"
    ghep_q2 = " ".join(st2.get("sub_queries") or []).lower()
    assert "sư phạm" in ghep_q2, f"Node 1 lượt 2 chưa khôi phục chủ ngữ 'sư phạm': {st2.get('sub_queries')}"
    assert st2["all_list_done"] is True, "Lượt 2 phải hoàn tất Checklist 10c"
    assert st2["history_saved"] is True, "Lượt 2 phải cập nhật conversation_summary qua 10a"
    # Kiểm chứng mọi trích dẫn ở cả 2 lượt đều có offset >= 0 và không bịa chunk_id ngoài tập 7 Parent
    for st in (st1, st2):
        # Dict comprehension ánh xạ task_id sang tập chunk_id 7 Parent hợp lệ từ Node 3
        r3_map = {
            # Set comprehension gom toàn bộ mã chunk_id duy nhất của task
            r.get("task_id"): {p.get("chunk_id") for p in (r.get("parent_chunks") or [])}
            for r in (st.get("task_retrieval_results") or [])
        }
        for ans in st.get("answer_items") or []:
            hop_le = r3_map.get(ans.get("task_id")) or set()
            for c in ans.get("citations") or []:
                assert c.get("chunk_id") in hop_le, f"Phát hiện chunk_id ngoài 7 Parent: {c.get('chunk_id')}"
                assert int(c.get("quote_char_start", -1)) >= 0, f"Offset âm ở citation {c.get('chunk_id')}"

    print("\n[PASS] LIVE 2-TURN FOLLOW-UP E2E!")
    return 0


def main() -> int:
    """Điểm vào CLI: chạy unit/graph tests mặc định hoặc kiểm thử thật khi có --live."""
    if "--live" in sys.argv:
        return run_live_2_turn_followup()

    cases = [
        ("TC-01", "10c_nodeDoneTaskList xác nhận all_list_done", test_tc01_node10c_checklist),
        ("TC-02", "10a_nodeChatHistory tóm tắt cuộn + lỗi giữ bản cũ + thoát XML", test_tc02_node10a_summary_and_safety),
        ("TC-03", "1_nodeQueryRewrite chỉ chèn conversation_context khi có dữ liệu", test_tc03_node1_context_injection),
        ("TC-04", "Full pipeline 3 lượt MemorySaver (1->2->3->6->10c->10a + cancel)", test_tc04_full_pipeline_3_turns_memory),
        ("TC-05", "Conditional routing sau Node 1 và sau 10c_nodeDoneTaskList", test_tc05_checklist_blocks_10a_when_not_done),
    ]
    failed = 0
    for code, desc, fn in cases:
        try:
            fn()
            print(f"[PASS] {code} — {desc}")
        except Exception as err:
            failed += 1
            print(f"[FAIL] {code} — {desc}: {err}")
    print(f"\nTổng kết: {len(cases) - failed}/{len(cases)} PASS")
    # Toán tử if/else rút gọn: trả mã thoát 0 nếu toàn bộ test PASS, ngược lại trả 1
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
