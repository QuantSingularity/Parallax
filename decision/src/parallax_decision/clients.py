"""The three services a decision draws on."""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

TIMEOUT = 10.0


class UpstreamError(Exception):
    """A service did not give a usable answer."""

    def __init__(self, service: str, detail: Any, status: Optional[int] = None):
        super().__init__(f"{service}: {detail}")
        self.service = service
        self.detail = detail
        self.status = status  # None when the service could not be reached


class WrongVersion(UpstreamError):
    """The service answered without something only Parallax's copy sends."""

    def __init__(self, service: str, missing: str):
        detail = f"the reply has no '{missing}'. Run the copy under services/"
        super().__init__(service, detail)


def _require(service: str, reply: Any, field: str) -> Any:
    if not isinstance(reply, dict) or field not in reply:
        raise WrongVersion(service, field)
    return reply


class _Client:
    name = "service"

    def __init__(self, base_url: str, api_key: str, transport=None):
        self.http = httpx.AsyncClient(
            base_url=base_url,
            headers={"X-API-Key": api_key},
            timeout=TIMEOUT,
            transport=transport,
        )

    async def request(self, method: str, path: str, **kwargs) -> Any:
        try:
            response = await self.http.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise UpstreamError(self.name, type(error).__name__) from error
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail")
            except (ValueError, AttributeError):
                detail = response.text[:200]
            raise UpstreamError(self.name, detail, response.status_code)
        try:
            return response.json()
        except ValueError as error:
            raise UpstreamError(self.name, "invalid JSON") from error

    async def close(self) -> None:
        await self.http.aclose()


class Clarium(_Client):
    name = "clarium"

    async def check(self, payment: Dict[str, Any]) -> Dict[str, Any]:
        body = {k: v for k, v in payment.items() if v is not None}
        body["user_id"] = body.pop("customer_id")
        reply = await self.request("POST", "/aml/check", json=body)
        return _require(self.name, reply, "evaluation")

    async def evaluate(self, cases: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        verdicts: List[Dict[str, Any]] = []
        for start in range(0, len(cases), 500):
            reply = await self.request(
                "POST", "/evidence/evaluate", json={"cases": cases[start : start + 500]}
            )
            verdicts += reply["verdicts"]
        return verdicts

    async def seal(self, decision_id: str, record_hash: str) -> Dict[str, Any]:
        body = {"decision_id": decision_id, "record_hash": record_hash}
        return await self.request("POST", "/evidence/seals", json=body)

    async def seals(self, decision_ids: List[str]) -> Dict[str, str]:
        found: Dict[str, str] = {}
        for start in range(0, len(decision_ids), 500):
            body = {"decision_ids": decision_ids[start : start + 500]}
            reply = await self.request("POST", "/evidence/seals/lookup", json=body)
            found.update(reply["seals"])
        return found

    async def all_seals(self, page: int = 500):
        """Every seal in the audit chain, oldest first, a page at a time."""
        after = 0
        while after is not None:
            reply = await self.request(
                "GET", "/evidence/seals", params={"after": after, "limit": page}
            )
            _require(self.name, reply, "seals")
            if reply["seals"]:
                yield reply["seals"]
            after = reply["next"]

    async def facts(
        self, transaction_ids: List[str], settings: Dict[str, Any]
    ) -> Dict[str, Dict[str, Any]]:
        """Gather what past checks were told again, under other settings."""
        found: Dict[str, Dict[str, Any]] = {}
        for start in range(0, len(transaction_ids), 500):
            ids = transaction_ids[start : start + 500]
            body = {**settings, "transaction_ids": ids}
            reply = await self.request("POST", "/evidence/facts", json=body)
            found.update(_require(self.name, reply, "facts")["facts"])
        return found

    async def erase(self, transaction_ids: List[str]) -> int:
        erased = 0
        for start in range(0, len(transaction_ids), 500):
            body = {"transaction_ids": transaction_ids[start : start + 500]}
            reply = await self.request("POST", "/evidence/erase", json=body)
            erased += _require(self.name, reply, "erased")["erased"]
        return erased


class Cortex(_Client):
    name = "cortex"

    async def predict(self, model: str, features: Dict[str, float]) -> Dict[str, Any]:
        """Live traffic: logged by Cortex and watched for drift."""
        body = {"features": [features], "return_proba": True}
        reply = await self.request("POST", f"/predict/{quote(model)}", json=body)
        return _require(self.name, reply, "artifact_sha256")

    async def score(
        self, model: str, version: str, rows: List[Dict[str, float]]
    ) -> Dict[str, Any]:
        """A named version, not counted as live traffic."""
        path = f"/predict/{quote(model)}/versions/{quote(version)}/score"
        reply: Dict[str, Any] = {}
        predictions: List[Any] = []
        for start in range(0, len(rows), 5000):
            body = {"features": rows[start : start + 5000], "return_proba": True}
            reply = await self.request("POST", path, json=body)
            predictions += reply["predictions"]
        return {**reply, "predictions": predictions}


class DataSync(_Client):
    name = "datasync"

    async def market(self, symbol: str, at: datetime) -> Optional[Dict[str, Any]]:
        """Hourly closes for the day before `at`. None when there are none."""
        hour = at.replace(minute=0, second=0, microsecond=0)
        params = {
            "timeframe": "1h",
            "from": (hour - timedelta(hours=24)).isoformat(),
            # The hour in progress is still changing, so it is left out.
            "to": (hour - timedelta(seconds=1)).isoformat(),
            "limit": 24,
        }
        path = f"/bars/{quote(symbol, safe='')}"
        try:
            reply = await self.request("GET", path, params=params)
        except UpstreamError:
            return None
        return {"symbol": symbol, "closes": [float(b["close"]) for b in reply["bars"]]}


class Registry(_Client):
    """Cortex's model registry, only to stop a model in use from being deleted."""

    name = "cortex-registry"

    async def retain(self, model: str) -> None:
        await self.request("POST", f"/models/{quote(model)}/retain")


class Drift(_Client):
    """Cortex drift detection. Storing a baseline needs Cortex's admin key."""

    name = "cortex-drift"

    async def reference(
        self, model: str, version: str, feature: str, samples: List[float]
    ) -> None:
        body = {
            "model_name": model,
            "version": version,
            "feature_name": feature,
            "samples": samples,
        }
        await self.request("POST", "/reference/", json=body)

    async def psi(
        self, model: str, version: str, feature: str, samples: List[float]
    ) -> float:
        body = {
            "model_name": model,
            "version": version,
            "feature_name": feature,
            "current_samples": samples,
        }
        reports = await self.request("POST", "/drift/check", json=body)
        return next(float(r["statistic"]) for r in reports if r["test_type"] == "psi")


class BridgeX(_Client):
    name = "bridgex"

    def __init__(
        self, base_url: str, client_id: str, client_secret: str, transport=None
    ):
        super().__init__(base_url, "", transport)
        self.credentials = {"client_id": client_id, "client_secret": client_secret}
        self.http.headers.update(
            {"X-Client-Id": client_id, "X-Client-Secret": client_secret}
        )

    async def register_webhook(self, url: str) -> str:
        reply = await self.request("POST", "/v1/webhooks", json={"url": url})
        return reply["webhook_secret"]

    async def link(self, institution_id: str) -> None:
        body = {**self.credentials, "institution_id": institution_id}
        await self.request("POST", "/v1/link/create", json=body)

    async def transactions(self, institution_id: str, since: str) -> List[Dict]:
        found: List[Dict] = []
        while True:
            params = {
                "institution_id": institution_id,
                "start_date": since,
                "count": 500,
                "offset": len(found),
            }
            reply = await self.request("GET", "/v1/transactions", params=params)
            found += reply["transactions"]
            if not reply["transactions"] or len(found) >= reply["total"]:
                return found
