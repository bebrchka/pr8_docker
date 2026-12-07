import ast
from contextlib import contextmanager
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import re
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "locust/locustfile.py"


class Response:
    def __init__(self, status=200, text="", payload=None, invalid_json=False):
        self.status_code = status
        self.text = text
        self.payload = payload
        self.invalid_json = invalid_json
        self.failures = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def json(self):
        if self.invalid_json:
            raise ValueError("invalid JSON")
        return self.payload

    def failure(self, message):
        self.failures.append(message)


class Client:
    def __init__(self):
        self.calls = []
        self.responses = []

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        return self.responses.pop(0)

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)

    def delete(self, path, **kwargs):
        return self.request("DELETE", path, **kwargs)


@contextmanager
def load_scenario():
    # Explicit test doubles: this module never imports or calls an HTTP client.
    fake_locust = types.ModuleType("locust")
    fake_faker = types.ModuleType("faker")

    def task(weight):
        def decorate(fn):
            fn.locust_task_weight = weight
            return fn
        return decorate

    class Faker:
        def __init__(self, locale):
            self.locale = locale

        def time(self, pattern):
            return datetime(2026, 1, 1, 7, 35, 42).strftime(pattern)

    fake_locust.HttpUser = type("HttpUser", (), {})
    fake_locust.TaskSet = type("TaskSet", (), {})
    fake_locust.between = lambda lower, upper: (lower, upper)
    fake_locust.task = task
    fake_faker.Faker = Faker
    with patch.dict(sys.modules, {"locust": fake_locust, "faker": fake_faker}):
        spec = importlib.util.spec_from_file_location("scenario_under_test", SCENARIO)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        yield module


class ScenarioTests(unittest.TestCase):
    def setUp(self):
        self.loaded = load_scenario()
        self.module = self.loaded.__enter__()
        self.addCleanup(self.loaded.__exit__, None, None, None)
        self.tasks = self.module.TimeServiceTasks()
        self.tasks.client = Client()
        self.tasks.on_start()

    def test_seven_tasks_and_get_to_post_weights(self):
        tasks = {
            name: fn.locust_task_weight
            for name, fn in vars(self.module.TimeServiceTasks).items()
            if hasattr(fn, "locust_task_weight")
        }
        self.assertEqual(len(tasks), 7)
        self.assertEqual(sum(w for name, w in tasks.items() if name.startswith("get_")), 25)
        self.assertEqual(tasks["create_time"], 1)
        self.assertEqual(tasks["delete_created_time"], 1)

    def test_create_and_delete_own_record(self):
        self.tasks.client.responses = [
            Response(payload={"insertId": 42}),
            Response(payload={"affectedRows": 1}),
        ]
        self.tasks.create_time()
        self.assertEqual(list(self.tasks.created_ids), [42])
        created = self.tasks.client.calls[0]
        self.assertEqual(created[:2], ("POST", "/times"))
        datetime.strptime(created[2]["json"]["time"], "%H:%M:%S")
        self.tasks.delete_created_time()
        self.assertFalse(self.tasks.created_ids)
        self.assertEqual(self.tasks.client.calls[1][:2], ("DELETE", "/time/42"))

    def test_skip_duplicate_create_and_delete_without_owned_id(self):
        self.tasks.delete_created_time()
        self.assertEqual(self.tasks.client.calls, [])
        self.tasks.created_ids.append(42)
        self.tasks.create_time()
        self.assertEqual(self.tasks.client.calls, [])

    def test_failed_delete_keeps_owned_id(self):
        response = Response(payload={"affectedRows": 0})
        self.tasks.client.responses = [response]
        self.tasks.created_ids.append(42)
        self.tasks.delete_created_time()
        self.assertEqual(list(self.tasks.created_ids), [42])
        self.assertTrue(response.failures)

    def test_invalid_json_is_a_failure(self):
        response = Response(invalid_json=True)
        self.tasks.client.responses = [response]
        self.tasks.get_times()
        self.assertTrue(response.failures)

    def test_unexpected_health_body_is_a_failure(self):
        response = Response(text="not healthy")
        self.tasks.client.responses = [response]
        self.tasks.get_health()
        self.assertTrue(response.failures)

    def test_stop_only_cleans_owned_ids(self):
        self.tasks.created_ids.extend([42, 43])
        self.tasks.client.responses = [Response(), Response()]
        self.tasks.on_stop()
        self.assertFalse(self.tasks.created_ids)
        self.assertEqual(
            [call[:2] for call in self.tasks.client.calls],
            [("DELETE", "/time/42"), ("DELETE", "/time/43")],
        )

    def test_saved_final_report_has_zero_failures_and_required_ratio(self):
        html = (ROOT / "locust/results/pr8.html").read_text(encoding="utf-8")
        match = list(re.finditer(r"window\.templateArgs\s*=\s*", html))[-1]
        report, _ = json.JSONDecoder().raw_decode(html[match.end():].lstrip())
        stats = report["requests_statistics"]
        total = next(row for row in stats if row["name"] == "Aggregated")
        self.assertEqual(total["num_requests"], 354)
        self.assertEqual(total["num_failures"], 0)
        counts = {
            method: sum(row["num_requests"] for row in stats if row["method"] == method)
            for method in ("GET", "POST", "DELETE")
        }
        self.assertEqual(counts, {"GET": 336, "POST": 9, "DELETE": 9})
        self.assertGreaterEqual(counts["GET"], counts["POST"] * 5)
        self.assertFalse(report["failures_statistics"])
        self.assertFalse(report["exceptions_statistics"])

    def test_scenario_is_valid_python(self):
        tree = ast.parse(SCENARIO.read_text(encoding="utf-8"))
        self.assertTrue(any(isinstance(node, ast.ClassDef) and node.name == "TimeServiceTasks"
                            for node in tree.body))


if __name__ == "__main__":
    unittest.main()
