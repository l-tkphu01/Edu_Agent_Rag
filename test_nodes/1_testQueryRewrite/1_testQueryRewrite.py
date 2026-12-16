"""Bộ kiểm thử độc lập OOP cho Node 1 (1_nodeQueryRewrite).

Không dùng tag/router — Node 1 chỉ tách câu hỏi con giữ đủ ngữ cảnh gốc
để các bước sau tìm kiếm trực tiếp bằng Cosine Similarity + BM25.

Chạy toàn bộ kịch bản test tự động (mock qua LangGraph StateGraph thật):
    python test_nodes/1_testQueryRewrite/1_testQueryRewrite.py

Chạy thử với API thật (cần đặt biến môi trường OPENROUTER_API_KEY / DEEPSEEK_API_KEY):
    python test_nodes/1_testQueryRewrite/1_testQueryRewrite.py --live
"""

from pathlib import Path
import copy
import json
import sys
import tempfile
import time
from typing import Any

# Thêm thư mục cha (test_nodes/) vào sys.path để import BaseNodeTester
sys.path.append(str(Path(__file__).resolve().parent.parent))
from _base_node_tester import BaseNodeTester


class QueryRewriteNodeTester(BaseNodeTester):
    """Kiểm thử đầy đủ chức năng, fallback 15s, không dùng tag, UI review và bảo mật của Node 1."""

    def __init__(self):
        super().__init__(
            node_folder="1_nodeQueryRewrite",
            test_dir=Path(__file__).parent,
            required_output_keys=[
                "context_anchor",
                "query_items",
                "sub_queries",
                "node1_meta",
            ],
        )

    def _tao_config_test(self, timeout_sec: float = 0.08, fallback_enabled: bool = True) -> dict[str, Any]:
        """Tạo bản sao config thật và hạ timeout xuống ngắn để unit test fallback không phải chờ 15s."""
        node_module = self.load_target_node()
        cfg = copy.deepcopy(node_module.load_config())
        cfg["model"]["timeout_sec"] = timeout_sec
        cfg["fallback_model"]["enabled"] = fallback_enabled
        return cfg

    def run_tc01_single_question(self) -> dict[str, Any]:
        """TC-01: Câu hỏi đơn 1 ý trả đúng 1 mục, đủ ngữ cảnh, không kèm tags."""
        def mock_runner(role, cfg, messages, max_tokens):
            payload = {
                "context_anchor": "Học sinh tiểu học trường công lập",
                "items": [
                    {"text": "Học sinh tiểu học trường công lập có phải đóng học phí không?"},
                ],
            }
            return {
                "content": json.dumps(payload, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }

        res = self.run_test(
            custom_input={"user_query": "Học sinh tiểu học trường công lập có phải đóng học phí không?"},
            llm_runner=mock_runner,
        )
        out = res["output"]
        assert res["status"] == "PASS", f"Thiếu khóa bắt buộc: {res['missing_keys']}"
        assert out["node1_meta"]["status"] == "ok"
        assert out["node1_meta"]["total_count"] == 1
        assert out["node1_meta"]["provider_used"] == "openrouter"
        assert out["node1_meta"]["fallback_triggered"] is False
        assert "tags" not in out
        assert "tags" not in out["query_items"][0]
        return res

    def run_tc02_compound_3_questions(self) -> dict[str, Any]:
        """TC-02: Câu hỏi ghép 3 ý giữ đủ context_anchor trong cả 3 câu."""
        def mock_runner(role, cfg, messages, max_tokens):
            payload = {
                "context_anchor": "Sinh viên sư phạm hệ đại học công lập nhận hỗ trợ học phí và sinh hoạt phí",
                "items": [
                    {"text": "Sinh viên sư phạm hệ đại học công lập nhận hỗ trợ học phí và sinh hoạt phí được hưởng mức hỗ trợ như thế nào?"},
                    {"text": "Sinh viên sư phạm hệ đại học công lập nhận hỗ trợ học phí và sinh hoạt phí ra trường không đi dạy thì có phải bồi hoàn không?"},
                    {"text": "Sinh viên sư phạm hệ đại học công lập nhận hỗ trợ học phí và sinh hoạt phí cần làm thủ tục gì?"},
                ],
            }
            return {
                "content": json.dumps(payload, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }

        res = self.run_test(llm_runner=mock_runner)
        out = res["output"]
        assert out["node1_meta"]["total_count"] == 3
        # Mọi câu con phải tự đứng độc lập và lặp lại cụm ngữ cảnh gốc
        for item in out["query_items"]:
            assert "sinh viên sư phạm hệ đại học công lập" in item["text"].lower()
            assert item["origin"] == "ai"
        return res

    def run_tc03_truncated_retry_max_tokens(self) -> dict[str, Any]:
        """TC-03: Khi finish_reason == 'length', Node 1 tự retry nâng max_tokens từ 2048 lên 4096."""
        seen_max_tokens: list[int] = []

        def mock_runner(role, cfg, messages, max_tokens):
            seen_max_tokens.append(max_tokens)
            # Lượt đầu giả lập bị cắt token ở 2048
            if len(seen_max_tokens) == 1:
                return {"content": '{"context_anchor": "bị cắt...', "response_metadata": {"finish_reason": "length"}}

            items = []
            # Duyệt từ 1 đến 8 để tạo 8 câu hỏi con giả lập tình huống dài
            for i in range(1, 9):
                items.append({"text": f"Sinh viên sư phạm công lập cần hỏi nội dung thứ {i} về chế độ học phí?"})
            return {
                "content": json.dumps({"context_anchor": "Sinh viên sư phạm công lập", "items": items}, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }

        res = self.run_test(
            custom_input={"user_query": "Tình huống dài gồm 8 câu hỏi về chế độ sinh viên sư phạm công lập."},
            llm_runner=mock_runner,
        )
        out = res["output"]
        assert seen_max_tokens == [2048, 4096], f"Chuỗi max_tokens sai: {seen_max_tokens}"
        assert out["node1_meta"]["status"] == "ok"
        assert out["node1_meta"]["total_count"] == 8
        assert out["node1_meta"]["truncated"] is False
        return res

    def run_tc04_timeout_triggers_deepseek_fallback(self) -> dict[str, Any]:
        """TC-04: Model chính (OpenRouter) quá timeout -> TỰ ĐỘNG fallback sang deepseek-chat."""
        called_roles: list[str] = []

        def mock_runner(role, cfg, messages, max_tokens):
            called_roles.append(role)
            if role == "primary":
                time.sleep(0.25)
                return {"content": "{}", "response_metadata": {"finish_reason": "stop"}}
            payload = {
                "context_anchor": "Giáo viên tiểu học trường công lập",
                "items": [{"text": "Giáo viên tiểu học trường công lập cần trình độ chuẩn bằng cấp nào?"}],
            }
            return {
                "content": json.dumps(payload, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }

        fast_cfg = self._tao_config_test(timeout_sec=0.08, fallback_enabled=True)
        res = self.run_test(
            custom_input={"user_query": "Giáo viên tiểu học trường công lập cần bằng cấp gì?"},
            llm_runner=mock_runner,
            config_override=fast_cfg,
        )
        out = res["output"]
        assert called_roles == ["primary", "fallback"], f"Thứ tự gọi sai: {called_roles}"
        assert out["node1_meta"]["status"] == "ok"
        assert out["node1_meta"]["provider_used"] == "deepseek_fallback"
        assert out["node1_meta"]["model_used"] == "deepseek-chat"
        assert out["node1_meta"]["fallback_triggered"] is True
        assert "timeout" in out["node1_meta"]["fallback_reason"]
        return res

    def run_tc05_non_timeout_does_not_fallback(self) -> dict[str, Any]:
        """TC-05: Lỗi KHÔNG phải timeout (VD: 401 sai key) -> TUYỆT ĐỐI KHÔNG fallback."""
        called_roles: list[str] = []

        def mock_runner(role, cfg, messages, max_tokens):
            called_roles.append(role)
            raise RuntimeError("HTTP 401 Unauthorized: invalid API key")

        res = self.run_test(
            custom_input={"user_query": "Học phí đại học công lập được tính thế nào?"},
            llm_runner=mock_runner,
        )
        out = res["output"]
        assert called_roles == ["primary"], f"Không được gọi fallback khi lỗi 401: {called_roles}"
        assert out["node1_meta"]["status"] == "llm_error"
        assert out["node1_meta"]["fallback_triggered"] is False
        return res

    def run_tc06_empty_and_too_long_input(self) -> dict[str, Any]:
        """TC-06: Đầu vào rỗng hoặc quá 4000 ký tự bị chặn sớm, KHÔNG gọi LLM."""
        llm_called = False

        def mock_runner(role, cfg, messages, max_tokens):
            nonlocal llm_called
            llm_called = True
            return {"content": "{}", "response_metadata": {"finish_reason": "stop"}}

        res_empty = self.run_test(custom_input={"user_query": "   "}, llm_runner=mock_runner)
        assert res_empty["output"]["node1_meta"]["status"] == "empty_input"
        assert llm_called is False

        # Cú pháp "a" * 4001 tạo chuỗi gồm 4001 ký tự 'a' (vượt giới hạn 4000 ký tự)
        res_long = self.run_test(custom_input={"user_query": "a" * 4001}, llm_runner=mock_runner)
        assert res_long["output"]["node1_meta"]["status"] == "too_long"
        assert llm_called is False
        return res_empty

    def run_tc07_preserve_numbers_and_no_tags(self) -> dict[str, Any]:
        """TC-07: Bảo toàn chính xác số hiệu luật/mốc thời gian cho BM25 và không sinh trường tags."""
        def mock_runner(role, cfg, messages, max_tokens):
            payload = {
                "context_anchor": "Sinh viên sư phạm theo Điều 85 Luật Giáo dục 2019 và NĐ 81/2021, mốc 02 năm",
                "items": [
                    {
                        "text": "Sinh viên sư phạm theo Điều 85 Luật Giáo dục 2019 và NĐ 81/2021 sau 02 năm tốt nghiệp không đi dạy thì bồi hoàn thế nào?",
                        "tags": ["ignored_if_model_sends"],
                    }
                ],
            }
            return {
                "content": json.dumps(payload, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }

        res = self.run_test(
            custom_input={"user_query": "Theo Điều 85 Luật Giáo dục 2019 và NĐ 81/2021, sinh viên sư phạm sau 02 năm không đi dạy có bồi hoàn không?"},
            llm_runner=mock_runner,
        )
        out = res["output"]
        text_out = out["sub_queries"][0]
        assert "Điều 85" in text_out and "NĐ 81/2021" in text_out and "02 năm" in text_out
        assert "tags" not in out
        assert "tags" not in out["query_items"][0]
        return res

    def run_tc08_hitl_interrupt_and_resume(self) -> dict[str, Any]:
        """TC-08: Human-in-the-Loop qua interrupt() + InMemorySaver + Command(resume=...)."""
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.types import Command

        node_module = self.load_target_node()
        llm_call_count = 0

        def mock_runner(role, cfg, messages, max_tokens):
            nonlocal llm_call_count
            llm_call_count += 1
            payload = {
                "context_anchor": "HĐLĐ 12 tháng, đã làm 8 tháng, nghỉ trước hạn",
                "items": [
                    {"text": "HĐLĐ 12 tháng, đã làm 8 tháng, nghỉ trước hạn báo trước bao lâu?"},
                    {"text": "HĐLĐ 12 tháng, đã làm 8 tháng, nghỉ trước hạn có phải bồi thường không?"},
                ],
            }
            return {
                "content": json.dumps(payload, ensure_ascii=False),
                "response_metadata": {"finish_reason": "stop"},
            }

        graph_a = node_module.build_node1_graph(
            checkpointer=InMemorySaver(),
            llm_runner=mock_runner,
            with_review=True,
        )
        cfg_a = {"configurable": {"thread_id": "tc08-edit-ok"}}
        paused = graph_a.invoke({"user_query": "HĐLĐ 12 tháng làm 8 tháng nghỉ trước hạn"}, config=cfg_a)
        assert "__interrupt__" in paused, "Graph phải tạm dừng tại node 1_nodeReviewList"
        assert "tags" not in paused["__interrupt__"][0].value
        assert llm_call_count == 1

        resumed = graph_a.invoke(
            Command(
                resume={
                    "action": "confirm",
                    "items": [
                        {"id": "q1", "text": "HĐLĐ 12 tháng làm 8 tháng nghỉ trước hạn báo trước mấy ngày?"},
                        {"id": "u1", "text": "HĐLĐ 12 tháng làm 8 tháng nghỉ trước hạn cần bàn giao gì?"},
                    ],
                    "user_note": "Hỏi thêm trường hợp có chi phí đào tạo",
                }
            ),
            config=cfg_a,
        )
        assert llm_call_count == 1, f"LLM bị gọi lại khi resume: {llm_call_count}"
        assert resumed["review_action"] == "confirm"
        assert resumed["query_items"][0]["origin"] == "user_edited"
        assert resumed["query_items"][1]["origin"] == "user_added"
        assert resumed["user_note"] == "Hỏi thêm trường hợp có chi phí đào tạo"
        assert len(resumed["sub_queries"]) == 2

        cfg_b = {"configurable": {"thread_id": "tc08-cancel"}}
        graph_a.invoke({"user_query": "HĐLĐ 12 tháng làm 8 tháng nghỉ trước hạn"}, config=cfg_b)
        cancelled = graph_a.invoke(Command(resume={"action": "cancel"}), config=cfg_b)
        assert cancelled["review_action"] == "cancel"
        return {"status": "PASS", "output": resumed}

    def run_tc09_config_security_guard(self) -> dict[str, Any]:
        """TC-09: load_config() chặn cả API key lộ lẫn URL http:// không an toàn và đã bỏ allowed_tags."""
        node_module = self.load_target_node()

        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_key_yaml = Path(tmp_dir) / "bad_key.yaml"
            bad_key_yaml.write_text(
                "model:\n  api_address: https://openrouter.ai/api/v1?key=SECRET123\n",
                encoding="utf-8",
            )
            try:
                node_module.load_config(bad_key_yaml)
                raise AssertionError("Phải chặn YAML chứa ?key=")
            except ValueError:
                pass

            bad_url_yaml = Path(tmp_dir) / "bad_url.yaml"
            bad_url_yaml.write_text(
                "model:\n  api_address: http://insecure-example.com/v1\n",
                encoding="utf-8",
            )
            try:
                node_module.load_config(bad_url_yaml)
                raise AssertionError("Phải chặn api_address http:// không phải localhost")
            except ValueError:
                pass

        real_cfg = node_module.load_config()
        assert real_cfg["model"]["model_name"] == "deepseek/deepseek-v4.1-flash-1214"
        assert real_cfg["model"]["timeout_sec"] == 15
        assert real_cfg["model"]["max_retries"] == 0
        assert real_cfg["model"]["temperature"] == 0.0
        assert real_cfg["model"]["max_tokens"] == 2048
        assert real_cfg["fallback_model"]["model_name"] == "deepseek-chat"
        assert real_cfg["fallback_model"]["trigger_on"] == "timeout_only"
        assert "allowed_tags" not in real_cfg
        return {"status": "PASS", "output": {"security": "ok", "model": real_cfg["model"]["model_name"]}}

    def run_all(self) -> int:
        """Chạy toàn bộ 9 test case tự động và in báo cáo gọn."""
        cases = [
            ("TC-01", "Câu hỏi đơn 1 ý (không tag)", self.run_tc01_single_question),
            ("TC-02", "Câu ghép 3 ý + đủ context", self.run_tc02_compound_3_questions),
            ("TC-03", "Cắt token length -> tự retry 4096", self.run_tc03_truncated_retry_max_tokens),
            ("TC-04", "Timeout primary -> fallback deepseek-chat", self.run_tc04_timeout_triggers_deepseek_fallback),
            ("TC-05", "Lỗi 401 -> KHÔNG fallback", self.run_tc05_non_timeout_does_not_fallback),
            ("TC-06", "Chặn input rỗng / quá 4000 ký tự", self.run_tc06_empty_and_too_long_input),
            ("TC-07", "Giữ số hiệu luật cho BM25 + bỏ tags", self.run_tc07_preserve_numbers_and_no_tags),
            ("TC-08", "HITL interrupt/resume + Edit + Hủy", self.run_tc08_hitl_interrupt_and_resume),
            ("TC-09", "Bảo mật YAML + bỏ allowed_tags", self.run_tc09_config_security_guard),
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
