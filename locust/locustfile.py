import os
from collections import deque

from faker import Faker
from locust import HttpUser, TaskSet, between, task


FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:19999").rstrip("/")


class TimeServiceTasks(TaskSet):
    def on_start(self):
        self.fake = Faker("en_US")
        self.created_ids = deque()

    @task(5)
    def get_times(self):
        with self.client.get("/times", name="GET /times", catch_response=True) as response:
            if response.status_code != 200:
                response.failure(f"Expected 200, got {response.status_code}")
                return
            try:
                records = response.json()
            except ValueError:
                response.failure("The times endpoint did not return JSON")
                return
            if not isinstance(records, list):
                response.failure("The times endpoint did not return a list")

    @task(5)
    def get_health(self):
        with self.client.get("/healthz", name="GET /healthz", catch_response=True) as response:
            if response.status_code != 200 or response.text.strip() != "ok":
                response.failure(f"Unexpected health response: HTTP {response.status_code}")

    @task(5)
    def get_metrics(self):
        with self.client.get("/metrics", name="GET /metrics", catch_response=True) as response:
            if response.status_code != 200 or "time_app_http_requests_total" not in response.text:
                response.failure(f"Unexpected metrics response: HTTP {response.status_code}")

    @task(5)
    def get_api_home(self):
        with self.client.get("/", name="GET / (API)", catch_response=True) as response:
            if response.status_code != 200 or "time saving service" not in response.text:
                response.failure(f"Unexpected API home response: HTTP {response.status_code}")

    @task(5)
    def get_frontend_home(self):
        with self.client.get(
            f"{FRONTEND_URL}/index.html",
            name="GET /index.html (frontend)",
            catch_response=True,
        ) as response:
            if (
                response.status_code != 200
                or "<title>Time App</title>" not in response.text
            ):
                response.failure(f"Unexpected frontend response: HTTP {response.status_code}")

    @task(1)
    def create_time(self):
        if self.created_ids:
            return

        time_value = self.fake.time(pattern="%H:%M:%S")
        with self.client.post(
            "/times",
            name="POST /times",
            json={"time": time_value},
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Expected 200, got {response.status_code}")
                return
            try:
                payload = response.json()
            except ValueError:
                response.failure("The create endpoint did not return JSON")
                return
            record_id = payload.get("insertId") if isinstance(payload, dict) else None
            if not record_id:
                response.failure("The create endpoint did not return an insertId")
                return
            self.created_ids.append(record_id)

    @task(1)
    def delete_created_time(self):
        if not self.created_ids:
            return

        record_id = self.created_ids[0]
        with self.client.delete(
            f"/time/{record_id}",
            name="DELETE /time/:id",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"Expected 200, got {response.status_code}")
                return
            try:
                payload = response.json()
            except ValueError:
                response.failure("The delete endpoint did not return JSON")
                return
            affected_rows = payload.get("affectedRows") if isinstance(payload, dict) else None
            if affected_rows != 1:
                response.failure("The created test record was not deleted")
                return
            self.created_ids.popleft()

    def on_stop(self):
        while self.created_ids:
            record_id = self.created_ids.popleft()
            self.client.delete(f"/time/{record_id}", name="DELETE /time/:id")


class TimeServiceUser(HttpUser):
    wait_time = between(0.5, 1.5)
    tasks = [TimeServiceTasks]
