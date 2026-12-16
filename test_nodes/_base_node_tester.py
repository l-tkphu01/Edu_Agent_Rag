"""Class cha OOP dùng chung để kiểm thử độc lập từng node qua LangGraph.

Tuân thủ RULES.md Mục 7:
- Nằm tách riêng hoàn toàn trong thư mục test_nodes/.
- Nạp trực tiếp file node thật từ agent_node/<ten_node>/<ten_node>.py bằng importlib.
- Bọc đúng hàm run_node vào StateGraph của LangGraph (START -> node -> END -> compile -> invoke).
"""

import importlib.util
import json
import time
from pathlib import Path
from typing import Any, Callable


class BaseNodeTester:
    """Đóng gói quy trình nạp node thật, dựng StateGraph 1 node và kiểm tra Output schema."""

    def __init__(self, node_folder: str, test_dir: Path, required_output_keys: list[str]):
        # Lưu tên thư mục node thật trong agent_node/ (VD: "1_nodeQueryRewrite")
        self.node_folder = node_folder
        # Lưu thư mục test hiện tại (VD: test_nodes/1_testQueryRewrite)
        self.test_dir = test_dir
        # Lưu danh sách khóa bắt buộc phải xuất hiện trong Output của node
        self.required_output_keys = required_output_keys
        # Tính đường dẫn gốc dự án từ test_nodes/<ten_test> (đi lên 2 cấp thư mục)
        self.project_root = test_dir.resolve().parent.parent
        # Đường dẫn tuyệt đối đến file .py thật cần kiểm tra
        self.node_py_path = self.project_root / "agent_node" / node_folder / f"{node_folder}.py"

    def load_target_node(self):
        """Nạp module Python thật của node từ thư mục agent_node/."""
        # Nếu file node thật không tồn tại thì báo lỗi sớm để dễ phát hiện sai đường dẫn
        if not self.node_py_path.exists():
            raise FileNotFoundError(f"Không tìm thấy file node thật: {self.node_py_path}")

        spec = importlib.util.spec_from_file_location(f"tested_{self.node_folder}", self.node_py_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        # Kiểm tra file node có đóng gói đúng hàm chuẩn run_node(state) hay không
        if not hasattr(module, "run_node"):
            raise AttributeError(f"File {self.node_py_path.name} thiếu hàm run_node(state).")

        return module

    def load_mock_input(self) -> dict[str, Any]:
        """Đọc dữ liệu mock đầu vào từ file mock_input.json cạnh script test."""
        mock_path = self.test_dir / "mock_input.json"
        return json.loads(mock_path.read_text(encoding="utf-8"))

    def build_single_node_graph(
        self,
        node_module,
        llm_runner: Callable[..., Any] | None = None,
        config_override: dict[str, Any] | None = None,
    ):
        """Bọc đúng hàm run_node thật vào StateGraph của LangGraph (START -> node -> END)."""
        from langgraph.graph import StateGraph, START, END

        workflow = StateGraph(dict)

        # Hàm bọc truyền llm_runner / config_override khi test giả lập (không sửa code node thật)
        def wrapped_node(state: dict[str, Any]) -> dict[str, Any]:
            if llm_runner is not None or config_override is not None:
                return node_module.run_node(
                    state,
                    llm_runner=llm_runner,
                    config_override=config_override,
                )
            return node_module.run_node(state)

        workflow.add_node(self.node_folder, wrapped_node)
        workflow.add_edge(START, self.node_folder)
        workflow.add_edge(self.node_folder, END)
        # Bắt buộc compile() trước khi gọi invoke()
        return workflow.compile()

    def validate_output(self, output: dict[str, Any]) -> list[str]:
        """Kiểm tra các khóa bắt buộc trong Output; class con có thể ghi đè để thêm luật riêng."""
        missing_keys: list[str] = []

        # Duyệt từng khóa bắt buộc để ghi nhận các khóa còn thiếu
        for key in self.required_output_keys:
            if key not in output:
                missing_keys.append(key)

        return missing_keys

    def run_test(
        self,
        custom_input: dict[str, Any] | None = None,
        llm_runner: Callable[..., Any] | None = None,
        config_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Chạy 1 lượt kiểm thử node thật qua LangGraph và trả về báo cáo chuẩn."""
        # Nếu có dữ liệu truyền trực tiếp (VD: từ form HTML) thì dùng; ngược lại đọc mock_input.json
        if custom_input is not None:
            input_state = custom_input
        else:
            input_state = self.load_mock_input()

        node_module = self.load_target_node()
        graph = self.build_single_node_graph(
            node_module,
            llm_runner=llm_runner,
            config_override=config_override,
        )

        start_time = time.perf_counter()
        output_state = graph.invoke(input_state)
        elapsed_ms = (time.perf_counter() - start_time) * 1000

        missing_keys = self.validate_output(output_state)
        # Toán tử if/else rút gọn: không thiếu khóa nào thì PASS, ngược lại FAIL
        status = "PASS" if len(missing_keys) == 0 else "FAIL"

        return {
            "status": status,
            "node_folder": self.node_folder,
            "node_file": str(self.node_py_path),
            "called_function": "run_node(state)",
            "tester_class": self.__class__.__name__,
            # Cú pháp :.1f làm tròn số mili-giây còn đúng 1 chữ số thập phân
            "elapsed_ms": f"{elapsed_ms:.1f}",
            "missing_keys": missing_keys,
            "output": output_state,
        }
