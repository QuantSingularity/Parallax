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
        return await self.request("POST", "/aml/check", json=body)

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


class Cortex(_Client):
    name = "cortex"

    async def predict(self, model: str, features: Dict[str, float]) -> Dict[str, Any]:
        """Live traffic: logged by Cortex and watched for drift."""
        body = {"features": [features], "return_proba": True}
        return await self.request("POST", f"/predict/{quote(model)}", json=body)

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
