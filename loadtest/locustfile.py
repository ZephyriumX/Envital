"""Envital+ load test.

Two personas hit the API at the same time:
* ``DeviceUser``   a person whose phone signs up once, uploads a batch of wearable readings every few seconds
                   and checks their own status/timeline/alerts.
* ``DashboardUser`` an operator (admin) browsing the synthetic cohort: heatmap, clusters, alerts, timelines.

Run against a seeded API (``POST /demo/seed`` as admin) with rate limiting off so capacity, not the limiter,
is measured:

    RATE_LIMIT_ENABLED=false uvicorn backend.main:app --workers 2
    locust -f loadtest/locustfile.py --headless -u 100 -r 10 -t 2m --host http://localhost:8000 \
        --csv docs/results/load
Env: ENVITAL_ADMIN_EMAIL / ENVITAL_ADMIN_PASSWORD for the dashboard persona.
"""
import os
import random
import uuid
from datetime import datetime, timedelta, timezone

from locust import HttpUser, between, task

ADMIN = {"username": os.getenv("ENVITAL_ADMIN_EMAIL", "admin@example.com"),
         "password": os.getenv("ENVITAL_ADMIN_PASSWORD", "admin-Pass-12345")}


class DeviceUser(HttpUser):
    weight = 4
    wait_time = between(1, 3)

    def on_start(self):
        email = f"load-{uuid.uuid4().hex[:12]}@example.com"
        r = self.client.post("/auth/register", json={"email": email, "password": "load-test-pass-1"}, name="/auth/register")
        self.client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        self.t = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.lat, self.lon = 28.61 + random.uniform(-0.05, 0.05), 77.2 + random.uniform(-0.05, 0.05)
        self.upload(60)                 # an hour of history so reads return data
        self.client.post("/analyze", name="/analyze (own)")

    def upload(self, n):
        events = []
        for _ in range(n):
            self.t += timedelta(minutes=1)
            events.append({"timestamp": self.t.isoformat(), "hr": random.gauss(72, 6), "hrv": random.gauss(45, 8),
                           "spo2": random.gauss(97, 0.8), "steps": random.randint(0, 40),
                           "lat": self.lat, "lon": self.lon, "ambient_temp": 31.0, "pm25": random.uniform(20, 120)})
        self.client.post("/ingest_batch", json={"events": events}, name="/ingest_batch")

    @task(5)
    def ingest(self):
        self.upload(5)

    @task(3)
    def status(self):
        self.client.get("/users/me/status", name="/users/me/status")

    @task(2)
    def timeline(self):
        self.client.get("/users/me/timeline", params={"hours": 24}, name="/users/me/timeline")

    @task(2)
    def alerts(self):
        self.client.get("/alerts", name="/alerts (own)")

    @task(1)
    def heatmap(self):
        self.client.get("/city_heatmap", name="/city_heatmap (user)")


class DashboardUser(HttpUser):
    weight = 1
    wait_time = between(1, 4)

    def on_start(self):
        r = self.client.post("/auth/login", data=ADMIN, name="/auth/login")
        self.client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        self.users = [u["user_id"] for u in self.client.get("/users", name="/users").json()["users"] if u["user_id"].startswith("user_")]

    @task(3)
    def heatmap(self):
        self.client.get("/city_heatmap", name="/city_heatmap (admin)")

    @task(2)
    def alerts(self):
        self.client.get("/alerts", params={"min_tier": "WATCH", "limit": 200}, name="/alerts (all)")

    @task(2)
    def timeline(self):
        self.client.get(f"/users/{random.choice(self.users)}/timeline", params={"hours": 168}, name="/users/[id]/timeline 7d")

    @task(1)
    def clusters(self):
        self.client.get("/clusters", name="/clusters")

    @task(1)
    def points(self):
        self.client.get("/points", params={"min_tier": 1}, name="/points")
