import unittest
from unittest.mock import patch

from flask import Flask

from candy_routes import candy_blueprint
from completion_errors import CompletionFailureDetails
from dsh_runner import DshExecutionError
from dsh_routes import dsh_blueprint


PROMPT = """不使用任何外部工具回答以下问题：

在一个黑色的袋子里放有三种口味的糖果，每种糖果有两种不同的形状（圆形和五角星形，不同的形状靠手感可以分辨）。现已知不同口味的糖和不同形状的数量统计如下表。参赛者需要在活动前决定摸出的糖果数目，那么，最少取出多少个糖果才能保证手中同时拥有不同形状的苹果味和桃子味的糖？（同时手中有圆形苹果味匹配五角星桃子味糖果，或者有圆形桃子味匹配五角星苹果味糖果都满足要求）

        苹果味  桃子味  西瓜味
圆形       7      9      8
五角星形   7      6      4

请给出解题过程，并在回答最后使用 <final-answer>整数</final-answer> 输出最终答案。该标签只能出现一次，标签内不要包含单位、解释或其他内容。
"""
QUESTION = {
    "question_id": "candy-v1", "title": "最少需要取出多少颗糖果？", "prompt": PROMPT,
}
USAGE = {"input_tokens": 100, "output_tokens": 20, "reasoning_tokens": None}
CORRECT = "解题过程。<final-answer>21</final-answer>"

STATUS = {
    "available": True, "signed_in": True, "path": "C:/dsh.cmd", "source": "desktop",
    "version": "0.2.1-rc.2",
    "model": {"provider": "deepseek-account", "model": "deepseek-flash",
              "reasoning_effort": "max"},
}
STATUS_UNAVAILABLE = {
    "available": False, "signed_in": False, "path": "", "source": "",
    "version": "", "model": None,
    "error": "未找到 dsh.cmd，请确认已安装 DeepSeek Harness 桌面版",
}
STATUS_FALLBACK = {
    "available": False, "signed_in": False, "path": "", "source": "",
    "version": "", "model": None, "error": "无法检查 DeepSeek Harness 状态",
}


class DshRouteTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.config["TESTING"] = True
        app.register_blueprint(dsh_blueprint)
        app.register_blueprint(candy_blueprint)
        self.client = app.test_client()

    def test_status_returns_runner_payload(self):
        with patch("dsh_routes.get_dsh_status", return_value=STATUS) as status:
            response = self.client.post("/api/dsh/status", json={"dsh_path": " C:/dsh.cmd "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), STATUS)
        status.assert_called_once_with("C:/dsh.cmd")

    def test_status_rejects_non_string_path(self):
        for payload in ({"dsh_path": 1}, [1], "text"):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.client.post("/api/dsh/status", json=payload).status_code, 400)

    def test_status_rejects_malformed_or_non_object_body(self):
        # Werkzeug's test client treats json=None as "no body", so the raw
        # bytes below are what actually carry a JSON null / non-object body.
        bodies = (
            b"{not json",
            b"null",
            b"[1]",
            b'"text"',
            b"42",
        )
        for body in bodies:
            with self.subTest(body=body), \
                 patch("dsh_routes.get_dsh_status") as status:
                response = self.client.post(
                    "/api/dsh/status", data=body,
                    content_type="application/json")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json(),
                                 {"error": "请求内容必须是 JSON 对象"})
                status.assert_not_called()

    def test_status_without_body_or_empty_body_uses_autodiscovery(self):
        for kwargs in ({}, {"json": {}}):
            with self.subTest(kwargs=kwargs), \
                 patch("dsh_routes.get_dsh_status", return_value=STATUS) as status:
                response = self.client.post("/api/dsh/status", **kwargs)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json(), STATUS)
                status.assert_called_once_with("")

    def test_status_passes_through_unavailable_payload(self):
        with patch("dsh_routes.get_dsh_status",
                   return_value=STATUS_UNAVAILABLE) as status:
            response = self.client.post("/api/dsh/status", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), STATUS_UNAVAILABLE)
        status.assert_called_once_with("")

    def test_status_runner_error_keeps_http_200_without_internal_details(self):
        with patch("dsh_routes.get_dsh_status", side_effect=ValueError("内部细节")):
            response = self.client.post(
                "/api/dsh/status", json={"dsh_path": "C:/dsh.cmd"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), STATUS_FALLBACK)
        self.assertNotIn("内部细节", response.get_data(as_text=True))

    def test_candy_probe_success_matches_other_modes(self):
        with patch("candy_routes.request_dsh_completion_result",
                   return_value={"text": CORRECT, "usage": USAGE}) as completion, \
             patch("candy_routes.time.perf_counter", side_effect=[1.0, 3.5]):
            response = self.client.post("/api/candy/dsh/probe",
                                        json={"question_id": "candy-v1",
                                              "dsh_path": " C:/dsh.cmd ",
                                              "prompt": "伪造题面",
                                              "model": "deepseek-chat",
                                              "timeout": 5,
                                              "reasoning_effort": "low",
                                              "dsh_path_override": "D:/evil.cmd"})
        self.assertEqual(response.get_json(), {
            "question_id": "candy-v1", "status": "correct", "answer": CORRECT,
            "final_answer": 21, "grading_reason": "答案正确", "usage": USAGE,
            "elapsed_seconds": 2.5, "tps": 8.0, "error": None,
        })
        completion.assert_called_once_with(dsh_path="C:/dsh.cmd", prompt=PROMPT, timeout=600)

    def test_candy_probe_failure_is_structured_error_with_http_200(self):
        failure = DshExecutionError(
            "DSH 未登录或缺少可用凭据",
            details=CompletionFailureDetails(text="部分回答", usage=USAGE),
        )
        with patch("candy_routes.request_dsh_completion_result", side_effect=failure), \
             patch("candy_routes.time.perf_counter", side_effect=[4.0, 6.5]):
            response = self.client.post("/api/candy/dsh/probe",
                                        json={"question_id": "candy-v1"})
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["final_answer"])
        self.assertEqual(result["usage"], USAGE)
        self.assertEqual(result["elapsed_seconds"], 2.5)
        self.assertEqual(result["answer"], "部分回答")
        self.assertIn("DSH 未登录", result["error"])

    def test_candy_probe_rejects_bad_input_and_question_version(self):
        for payload in (
            {"question_id": "candy-v1", "timeout_seconds": 29},
            {"question_id": "candy-v1", "timeout_seconds": 1801},
            {"question_id": "candy-v1", "dsh_path": 1},
        ):
            with self.subTest(payload=payload), \
                 patch("candy_routes.request_dsh_completion_result") as completion:
                response = self.client.post("/api/candy/dsh/probe", json=payload)
                self.assertEqual(response.status_code, 400)
                completion.assert_not_called()
        with patch("candy_routes.request_dsh_completion_result") as completion:
            response = self.client.post("/api/candy/dsh/probe",
                                        json={"question_id": "candy-v0"})
        self.assertEqual(response.status_code, 409)
        completion.assert_not_called()
