"""Who does what in the load test. Started by scripts/load.py, which prepares everything and judges the result."""

import json
import os
import random
import time

import requests
from locust import FastHttpUser, HttpUser, between, events, task


def at(service: str, port: int) -> str:
    return f"http://127.0.0.1:{os.environ.get(f'PORT_{service}', port)}"


PLAN = json.loads(
    os.environ["LOAD_PLAN"]
)  # {"admin": token, "agent": token, "versions": {name: id}, "talks": [...]}


class Customer(HttpUser):
    """One conversation after the other, each as a new made-up customer, like the 50 sessions of section 11.4."""

    host = at("CHANNEL", 18000)
    wait_time = between(0.5, 2)
    weight = 10

    @task
    def talk(self) -> None:
        t = random.choice(PLAN["talks"])  # noqa: S311
        body = {k: t[k] for k in ("scenario", "overrides", "role")}
        admin = {"Authorization": f"Bearer {PLAN['admin']}"}
        r = requests.post(
            at("EVAL", 18010) + "/v1/playground/customers", json=body, headers=admin, timeout=60
        )
        r.raise_for_status()
        head = {"Authorization": f"Bearer {r.json()['token']}"}
        message = {
            "text": t["text"],
            "channel": "web_chat",
            "target_agent": t["agent"],
            "agent_version_id": PLAN["versions"][t["agent"]],
        }
        started = time.monotonic()
        with self.client.post(
            "/v1/messages", json=message, headers=head, name="message", catch_response=True
        ) as r:
            if r.status_code != 202:
                r.failure(f"{r.status_code} {r.text[:200]}")
                return
            ids = r.json()
        first = outcome = None
        with self.client.get(
            f"/v1/streams/{ids['session_id']}", headers=head, name="stream opened", stream=True, timeout=150
        ) as r:
            event = ""
            for line in r.iter_lines(decode_unicode=True):
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    if event == "token" and first is None:
                        first = time.monotonic() - started
                    if event == "done":
                        outcome = json.loads(line[6:])
                        break
        took = (time.monotonic() - started) * 1000
        bad = (
            None
            if outcome and first is not None
            else Exception(f"{t['agent']}: no answer, {ids['trace_id']}")
        )
        events.request.fire(
            request_type="TALK",
            name="first word",
            response_time=(first or 0) * 1000,
            response_length=0,
            exception=bad,
        )
        events.request.fire(
            request_type="TALK",
            name=f"whole answer, {t['agent']}",
            response_time=took,
            response_length=0,
            exception=bad,
        )


class Asker(FastHttpUser):
    """Calls single services while the conversations go on."""

    host = at("MEMORY", 18012)
    wait_time = between(0.2, 0.6)
    weight = 1
    questions = (
        "reader will not connect",
        "when is my deposit",
        "error E-204",
        "printer out of paper",
        "opening hours",
        "refund a sale",
    )

    def ask(self, name: str, base: str, path: str, body: dict[str, object]) -> None:
        self.client.post(
            base + path, json=body, headers={"Authorization": f"Bearer {PLAN['agent']}"}, name=name
        )

    @task(3)
    def memory(self) -> None:
        self.ask(
            "memory search",
            at("MEMORY", 18012),
            "/v1/memories:search",
            {"query": random.choice(self.questions)},
        )  # noqa: S311

    @task(3)
    def knowledge(self) -> None:
        self.ask(
            "knowledge search",
            at("KNOWLEDGE", 18011),
            "/v1/search",
            {"query": random.choice(self.questions), "top_k": 4},
        )  # noqa: S311
