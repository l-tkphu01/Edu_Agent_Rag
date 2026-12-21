"""Bộ kiểm thử độc lập OOP cho Node 1 (bản tối giản).

Chạy toàn bộ kịch bản tự động:
    python test_nodes/1_testQueryRewrite/1_testQueryRewrite.py
Chạy API thật:
    python test_nodes/1_testQueryRewrite/1_testQueryRewrite.py --live
"""

from pathlib import Path
import copy
import json
import sys
import time
from typing import Any

sys.path.append(str(Path(__file__).resolve().parent.parent))
from _base_node_tester import BaseNodeTester


class QueryRewriteNodeTester(BaseNodeTester):
    """Kiểm thử Node 1 qua StateGraph thật của LangGraph."""

    def __init__(self):
        super().__init__(
            node_folder="1_nodeQueryRewrite",
            test_dir=Path(__file__).parent,
            required_output_keys=["context_anchor", "query_items", "sub_queries", "node1_meta"],
        )

    def run_tc01_single_question(self) -> dict[str, Any]:
        def mock_runner(role, cfg, messages, max_tokens):
            return {
                "content": json.dumps(
                    {
                        "context_anchor": "Học sinh tiểu học trường công lập",
                        "items": [{"text": "Học sinh tiểu học trường công lập có phải đóng học phí không?"}],
                    },
                    ensure_ascii=False,
                ),
                "response_metadata": {"finish_reason": "stop"},
            }

        res = self.run_test(
            custom_input={"user_query": "Học sinh tiểu học trường công lập có phải đóng học phí không?"},
            llm_runner=mock_runner,
        )
        out = res["output"]
        assert out["node1_meta"]["status"] == "ok"
        assert len(out["query_items"]) == 1
        assert out["node1_meta"]["provider"] == "openrouter"
        assert out["node1_meta"]["fallback"] is False
        assert "tags" not in out
        return res

    def run_tc02_compound_3_questions(self) -> dict[str, Any]:
        def mock_runner(role, cfg, messages, max_tokens):
            return {
                "content": json.dumps(
                    {
                        "context_anchor": "Sinh viên sư phạm đại học công lập",
                        "items": [
                            {"text": "Sinh viên sư phạm đại học công lập được hỗ trợ học phí như thế nào?"},
                            {"text": "Sinh viên sư phạm đại học công lập không đi dạy có phải bồi hoàn không?"},
                            {"text": "Sinh viên sư phạm đại học công lập cần làm thủ tục gì?"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                "response_metadata": {"finish_reason": "stop"},
            }

        res = self.run_test(llm_runner=mock_runner)
        assert len(res["output"]["query_items"]) == 3
        return res

    def run_tc03_truncated_retry_4096(self) -> dict[str, Any]:
        """TC-03: Phản hồi bị cắt 'length' -> tự nâng max_tokens lên retry_cap theo YAML rồi gọi lại."""
        seen: list[int] = []

        def mock_runner(role, cfg, messages, max_tokens):
            """Giả lập lần 1 bị cắt length, lần 2 trả đủ 8 câu hỏi JSON hợp lệ."""
            seen.append(max_tokens)
            # Lần gọi đầu cố tình trả finish_reason='length' để kích hoạt cơ chế nâng trần token
            if len(seen) == 1:
                return {"content": "{", "response_metadata": {"finish_reason": "length"}}
            # List comprehension tạo nhanh 8 câu hỏi mẫu để kiểm chứng cắt giới hạn max_list_items
            items = [{"text": f"Câu hỏi số {i}?"} for i in range(1, 9)]
            return {
                "content": json.dumps({"context_anchor": "Tình huống dài", "items": items}, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }

        res = self.run_test(custom_input={"user_query": "Tình huống dài 8 ý."}, llm_runner=mock_runner)
        cfg = self.load_target_node().load_config()
        expected_max = int(cfg["model"]["max_tokens"])
        expected_cap = int(cfg["model"]["max_tokens_retry_cap"])
        max_items = int(cfg["limits"]["max_list_items"])
        assert seen == [expected_max, expected_cap]
        assert res["output"]["node1_meta"]["status"] == "ok"
        assert len(res["output"]["query_items"]) == min(8, max_items)
        return res

    def run_tc04_timeout_fallback(self) -> dict[str, Any]:
        node_mod = self.load_target_node()
        real_load_config = node_mod.load_config
        called: list[str] = []

        def fast_cfg():
            cfg = copy.deepcopy(real_load_config())
            cfg["model"]["timeout_sec"] = 0.08
            return cfg

        def mock_runner(role, cfg, messages, max_tokens):
            called.append(role)
            if role == "primary":
                time.sleep(0.25)
                return {"content": "{}", "response_metadata": {"finish_reason": "stop"}}
            return {
                "content": json.dumps(
                    {"context_anchor": "Điều 72", "items": [{"text": "Giáo viên tiểu học cần bằng cấp gì theo Điều 72?"}]},
                    ensure_ascii=False,
                ),
                "response_metadata": {"finish_reason": "stop"},
            }

        # Bọc load_config tạm thời để test nhanh timeout mà không sửa file YAML thật
        node_mod.load_config = fast_cfg
        try:
            graph = self.build_single_node_graph(node_mod, llm_runner=mock_runner)
            out = graph.invoke({"user_query": "Giáo viên tiểu học cần bằng cấp gì theo Điều 72?"})
        finally:
            node_mod.load_config = real_load_config

        assert called == ["primary", "fallback"]
        assert out["node1_meta"]["provider"] == "deepseek_fallback"
        assert out["node1_meta"]["model"] == "deepseek-chat"
        assert out["node1_meta"]["fallback"] is True
        return {"status": "PASS", "output": out}

    def run_tc05_non_timeout_no_fallback(self) -> dict[str, Any]:
        called: list[str] = []

        def mock_runner(role, cfg, messages, max_tokens):
            called.append(role)
            raise RuntimeError("HTTP 401 Unauthorized")

        res = self.run_test(custom_input={"user_query": "Học phí?"}, llm_runner=mock_runner)
        assert called == ["primary"]
        assert res["output"]["node1_meta"]["status"] == "llm_error"
        assert res["output"]["node1_meta"]["fallback"] is False
        return res

    def run_tc06_empty_and_too_long(self) -> dict[str, Any]:
        def fail_if_called(*args):
            raise AssertionError("Không được gọi LLM khi input rỗng/quá dài")

        r1 = self.run_test(custom_input={"user_query": "   "}, llm_runner=fail_if_called)
        assert r1["output"]["node1_meta"]["status"] == "empty_input"
        r2 = self.run_test(custom_input={"user_query": "a" * 4001}, llm_runner=fail_if_called)
        assert r2["output"]["node1_meta"]["status"] == "too_long"
        return r1

    def run_tc07_hitl_interrupt_resume(self) -> dict[str, Any]:
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.types import Command

        node_mod = self.load_target_node()
        calls = 0

        def mock_runner(role, cfg, messages, max_tokens):
            nonlocal calls
            calls += 1
            return {
                "content": json.dumps(
                    {
                        "context_anchor": "HĐLĐ 12 tháng",
                        "items": [
                            {"text": "Báo trước bao lâu?"},
                            {"text": "Có bồi thường không?"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                "response_metadata": {"finish_reason": "stop"},
            }

        graph = node_mod.build_node1_graph(checkpointer=InMemorySaver(), llm_runner=mock_runner, with_review=True)
        cfg = {"configurable": {"thread_id": "t1"}}
        paused = graph.invoke({"user_query": "HĐLĐ 12 tháng"}, config=cfg)
        assert "__interrupt__" in paused and calls == 1

        resumed = graph.invoke(
            Command(
                resume={
                    "action": "confirm",
                    "items": [
                        {"id": "q1", "text": "Báo trước bao nhiêu ngày?"},
                        {"id": "u1", "text": "Cần bàn giao gì?"},
                    ],
                    "user_note": "Thêm chi phí đào tạo",
                }
            ),
            config=cfg,
        )
        assert calls == 1
        assert resumed["query_items"][0]["origin"] == "user_edited"
        assert resumed["query_items"][1]["origin"] == "user_added"
        assert resumed["user_note"] == "Thêm chi phí đào tạo"

        cfg2 = {"configurable": {"thread_id": "t2"}}
        graph.invoke({"user_query": "HĐLĐ 12 tháng"}, config=cfg2)
        cancelled = graph.invoke(Command(resume={"action": "cancel"}), config=cfg2)
        assert cancelled["review_action"] == "cancel"
        return {"status": "PASS", "output": resumed}

    def run_tc08_config_values(self) -> dict[str, Any]:
        """TC-08: Kiểm tra thông số cấu hình YAML Node 1 khớp đặc tả (3072/6144) và giới hạn sửa 150 ký tự."""
        cfg = self.load_target_node().load_config()
        assert cfg["model"]["model_name"] == "deepseek/deepseek-v4.1-flash-1214"
        assert cfg["model"]["timeout_sec"] == 15
        assert cfg["model"]["max_retries"] == 0
        assert cfg["model"]["temperature"] == 0.0
        assert cfg["model"]["max_tokens"] == 3072
        assert cfg["model"]["max_tokens_retry_cap"] == 6144
        assert cfg["fallback_model"]["model_name"] == "deepseek-chat"
        assert cfg["limits"]["max_list_items"] == 5
        assert cfg["limits"]["max_user_edit_chars"] == 150
        assert "allowed_tags" not in cfg
        # Kiểm tra chặn người dùng sửa/thêm vượt quá 150 ký tự
        node_mod = self.load_target_node()
        ok_150 = node_mod.ap_dung_chinh_sua_nguoi_dung([], {"action": "confirm", "items": [{"id": "u1", "text": "a" * 150}]})
        assert len(ok_150["sub_queries"][0]) == 150
        raised = False
        # Thử gửi mục tự nhập 151 ký tự và xác nhận hàm ném ValueError
        try:
            node_mod.ap_dung_chinh_sua_nguoi_dung([], {"action": "confirm", "items": [{"id": "u1", "text": "a" * 151}]})
        except ValueError:
            raised = True
        assert raised, "Phải chặn yêu cầu người dùng tự nhập dài hơn 150 ký tự"
        return {"status": "PASS", "output": cfg["model"]}

    def run_all(self) -> int:
        """Chạy toàn bộ 8 kịch bản kiểm thử độc lập của Node 1 và in kết quả PASS/FAIL."""
        cases = [
            ("TC-01", "Câu hỏi đơn 1 ý (không tag)", self.run_tc01_single_question),
            ("TC-02", "Câu ghép 3 ý đủ ngữ cảnh", self.run_tc02_compound_3_questions),
            ("TC-03", "Cắt length -> retry nâng max_tokens (3072->6144)", self.run_tc03_truncated_retry_4096),
            ("TC-04", "Timeout -> fallback deepseek-chat", self.run_tc04_timeout_fallback),
            ("TC-05", "Lỗi 401 -> KHÔNG fallback", self.run_tc05_non_timeout_no_fallback),
            ("TC-06", "Chặn rỗng / quá 4000 ký tự", self.run_tc06_empty_and_too_long),
            ("TC-07", "HITL interrupt/resume + Edit + Hủy", self.run_tc07_hitl_interrupt_resume),
            ("TC-08", "Đúng thông số config Node 1", self.run_tc08_config_values),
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
        return 0 if failed == 0 else 1


if __name__ == "__main__":
    tester = QueryRewriteNodeTester()
    if "--live" in sys.argv:
        print(json.dumps(tester.run_test(), ensure_ascii=False, indent=2))
        sys.exit(0)
    sys.exit(tester.run_all())
