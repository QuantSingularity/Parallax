"""
The decision service with stand ins for Clarium, Cortex and DataSync.

scripts/local_stack.py runs the same code against the real three.
"""

import base64
import json
import os

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from parallax_decision.api import build
from parallax_decision.config import Settings

API_KEY = "api-" + "a" * 40
ADMIN_KEY = "admin-" + "b" * 40
CALLER = {"X-API-Key": API_KEY}
ADMIN = {"X-API-Key": ADMIN_KEY}


class World:
    """What the three services hold. Tests change it to break things."""

    def __init__(self):
        self.down = set()
        self.seals = {}
        self.checks = {}
        self.threshold = 10_000.0
        self.model_weight = {"1": 0.0, "2": 0.9}
        self.artifacts = {"1": "1" * 64, "2": "2" * 64}
        self.calls = []
        self.transactions = []
        self.references = {}
        self.links = []
        self.erased = []
        self.retained = []
        self.regathered = {}  # what Clarium would find when asked again
        self.webhook_secret = "w" * 64

    def verdict(self, evaluation):
        amount = evaluation["facts"]["amount"]
        rules = evaluation["rulesets"]["US"]
        flagged = amount >= rules["aml_rules"]["ctr_threshold"]
        blocked = "KP" in evaluation["facts"]["countries"]
        status = "blocked" if blocked else "flagged" if flagged else "clear"
        reasons = ["Geographic: blocked country"] if blocked else []
        if flagged:
            reasons.append("Amount meets reporting threshold")
        return {
            "risk_score": 1.0 if blocked else 0.4 if flagged else 0.0,
            "flagged": flagged or blocked,
            "blocked": blocked,
            "status": status,
            "flag_reasons": reasons,
        }

    def clarium(self, request):
        path, body = request.url.path, _body(request)
        if path == "/aml/check":
            key = body["transaction_id"]
            if body["currency"] == "XXX":
                return httpx.Response(422, json={"detail": "Unknown currency"})
            if key not in self.checks:
                evaluation = {
                    "engine": "1",
                    "rulesets": {
                        "US": {"aml_rules": {"ctr_threshold": self.threshold}}
                    },
                    "facts": {
                        "amount": body["amount"],
                        "currency": body["currency"],
                        "countries": [body.get("destination_country", "US")],
                        "recent_count": 0,
                        "history_usd": [],
                    },
                    "policy": {
                        "usd_per_unit": {"USD": 1.0},
                        "country_risk": {"US": 0.05, "KP": 0.98},
                        "default_country_risk": 0.35,
                    },
                }
                self.checks[key] = {
                    **self.verdict(evaluation),
                    "evaluation": evaluation,
                }
            return httpx.Response(201, json=self.checks[key])
        if path == "/evidence/evaluate":
            verdicts = [self.verdict(case) for case in body["cases"]]
            return httpx.Response(200, json={"verdicts": verdicts})
        if path == "/evidence/seals" and request.method == "GET":
            params = request.url.params
            after, limit = int(params["after"]), int(params["limit"])
            every = [
                {"id": n, "decision_id": i, "record_hash": h}
                for n, (i, h) in enumerate(self.seals.items(), 1)
            ]
            page = every[after : after + min(limit, 2)]  # small pages on purpose
            last = after + len(page)
            nxt = last if last < len(every) else None
            return httpx.Response(200, json={"seals": page, "next": nxt})
        if path == "/evidence/facts":
            facts = {
                i: self.regathered[i]
                for i in body["transaction_ids"]
                if i in self.regathered
            }
            return httpx.Response(200, json={"facts": facts})
        if path == "/evidence/erase":
            self.erased += body["transaction_ids"]
            return httpx.Response(200, json={"erased": len(body["transaction_ids"])})
        if path == "/evidence/seals":
            self.seals.setdefault(body["decision_id"], body["record_hash"])
            return httpx.Response(201, json=body)
        if path == "/evidence/seals/lookup":
            found = {i: self.seals[i] for i in body["decision_ids"] if i in self.seals}
            return httpx.Response(200, json={"seals": found})
        return httpx.Response(404, json={"detail": "no such route"})

    def cortex(self, request):
        path, body = request.url.path, _body(request)
        version = path.split("/")[4] if "/versions/" in path else "1"
        if version not in self.artifacts:
            return httpx.Response(404, json={"detail": "not in registry"})
        rows = [
            min(1.0, row["to_exchange"] * 0.7 + self.model_weight[version])
            for row in body["features"]
        ]
        return httpx.Response(
            200,
            json={
                "version": version,
                "artifact_sha256": self.artifacts[version],
                "predictions": [[1 - score, score] for score in rows],
            },
        )

    def bridgex(self, request):
        path = request.url.path
        if path == "/v1/webhooks":
            return httpx.Response(201, json={"webhook_secret": self.webhook_secret})
        if path == "/v1/link/create":
            self.links.append(_body(request)["institution_id"])
            return httpx.Response(201, json={})
        offset = int(request.url.params["offset"])
        page = self.transactions[offset : offset + 2]  # small pages on purpose
        total = len(self.transactions)
        return httpx.Response(200, json={"transactions": page, "total": total})

    def drift(self, request):
        body = _body(request)
        feature = body["feature_name"]
        if request.url.path == "/reference/":
            self.references[feature] = body["samples"]
            return httpx.Response(201, json={})
        mean = lambda values: sum(values) / len(values)
        before, now = mean(self.references[feature]), mean(body["current_samples"])
        statistic = 1.0 if abs(now - before) > abs(before) * 0.5 + 1e-9 else 0.0
        report = {"test_type": "psi", "statistic": statistic}
        return httpx.Response(201, json=[{"test_type": "ks", "statistic": 1}, report])

    def registry(self, request):
        self.retained.append(request.url.path.split("/")[2])
        return httpx.Response(200, json={})

    def datasync(self, request):
        bars = [{"close": 100 + i % 3} for i in range(24)]
        return httpx.Response(200, json={"bars": bars})

    def transport(self, service):
        def handle(request):
            self.calls.append((service, request.url.path))
            if service in self.down:
                raise httpx.ConnectError("down", request=request)
            return getattr(self, service)(request)

        return httpx.MockTransport(handle)


def _body(request):
    return json.loads(request.content) if request.content else {}


@pytest.fixture
def world():
    return World()


@pytest.fixture
def settings(tmp_path):
    return Settings(
        api_key=API_KEY,
        admin_key=ADMIN_KEY,
        master_key=Fernet.generate_key().decode(),
        signing_key=base64.b64encode(os.urandom(32)).decode(),
        database_url=f"sqlite+aiosqlite:///{tmp_path}/parallax.db",
        clarium_url="http://clarium",
        clarium_api_key="c",
        cortex_url="http://cortex",
        cortex_api_key="c",
        datasync_url="http://datasync",
        datasync_api_key="d",
        bridgex_url="http://bridgex",
        bridgex_client_id="id",
        bridgex_client_secret="secret",
        drift_url="http://drift",
        drift_api_key="k",
        drift_window=50,
        registry_url="http://registry",
        seal_retry_seconds=0,
        inbox_seconds=0.05,
    )


@pytest.fixture
def client(world, settings):
    services = ("clarium", "cortex", "datasync", "bridgex", "drift", "registry")
    transports = {s: world.transport(s) for s in services}
    with TestClient(build(settings, **transports)) as client:
        yield client


@pytest.fixture
def pay(client):
    def send(transaction_id="t-1", expect=201, **changes):
        body = {
            "transaction_id": transaction_id,
            "customer_id": "cust-1",
            "amount": 50,
            "currency": "usd",
            **changes,
        }
        response = client.post("/v1/decisions", json=body, headers=CALLER)
        assert response.status_code == expect, response.text
        return response.json()

    return send
