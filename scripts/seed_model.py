"""
Train a risk model on made up payments, register it in Cortex and deploy it.

The data is synthetic. The model shows that the pipeline works; it says nothing
about real financial crime.

Run it with the scikit-learn version that Cortex serves with.
"""

import argparse
import io
import os
import random
import sys
import time
from pathlib import Path

import httpx
import joblib
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "decision" / "src"))
from parallax_decision.features import FEATURE_NAMES  # noqa: E402


def synthetic(rows: int, seed: int):
    rng = random.Random(seed)
    data, labels = [], []
    for _ in range(rows):
        amount = round(rng.lognormvariate(6.5, 1.6), 2)
        burst = float(rng.choices([0, 1, 2, 4, 8], [70, 15, 8, 5, 2])[0])
        exchange = float(rng.random() < 0.12)
        risk = rng.choices([0.05, 0.35, 0.62, 0.92], [80, 12, 6, 2])[0]
        swing = rng.choices([0.002, 0.006, 0.02], [70, 22, 8])[0]
        hour = float(rng.randrange(24))
        odds = (
            -5.0
            + 1.6 * (amount > 4000)
            + 1.2 * (amount > 12000)
            + 1.4 * exchange
            + 2.2 * exchange * (swing > 0.01)
            + 0.45 * burst
            + 3.0 * risk
            + 0.8 * (hour < 5)
        )
        data.append(
            [
                amount,
                burst,
                round(amount * burst * rng.random(), 2),
                risk,
                exchange,
                swing * rng.uniform(0.7, 1.3),
                hour,
            ]
        )
        labels.append(int(rng.random() < 1 / (1 + 2.718281828 ** (-odds))))
    return pd.DataFrame(data, columns=FEATURE_NAMES), labels


def train(seed: int) -> bytes:
    frame, labels = synthetic(20_000, seed)
    model = GradientBoostingClassifier(n_estimators=120, max_depth=3, random_state=seed)
    model.fit(frame, labels)
    buffer = io.BytesIO()
    joblib.dump(model, buffer)
    return buffer.getvalue()


def ask(client: httpx.Client, method: str, url: str, **kwargs):
    response = client.request(method, url, **kwargs)
    if response.status_code >= 400:
        sys.exit(f"{method} {url} -> {response.status_code}: {response.text[:300]}")
    return response.json()


def wait_for(client: httpx.Client, url: str) -> None:
    for _ in range(90):
        try:
            if client.get(url + "/health").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    sys.exit(f"{url} did not become healthy")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="1")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--no-deploy", action="store_true", help="register only")
    args = parser.parse_args()

    registry = os.getenv("CORTEX_REGISTRY_URL", "http://127.0.0.1:8002")
    serving = os.getenv("CORTEX_SERVING_URL", "http://127.0.0.1:8003")
    name = os.getenv("PARALLAX_MODEL_NAME", "parallax-risk")
    headers = {"X-API-Key": os.environ["CORTEX_API_KEY"]}

    with httpx.Client(headers=headers, timeout=60) as client:
        wait_for(client, registry)
        wait_for(client, serving)
        if client.get(f"{registry}/models/{name}").status_code == 404:
            ask(client, "POST", f"{registry}/models/", json={"name": name})
        url = f"{registry}/models/{name}/versions/{args.version}"
        if client.get(url).status_code == 404:
            artifact = ask(
                client,
                "PUT",
                f"{registry}/models/{name}/artifacts/v{args.version}.joblib",
                content=train(args.seed),
            )
            body = {
                "version": args.version,
                "framework": "sklearn",
                "feature_names": FEATURE_NAMES,
                "description": "Synthetic data. Not for real decisions.",
                **artifact,
            }
            ask(client, "POST", f"{registry}/models/{name}/versions", json=body)
        if args.no_deploy:
            print(f"Registered {name} version {args.version}")
            return
        loaded = ask(client, "GET", f"{serving}/predict/loaded")
        if not any(m["model_name"] == name for m in loaded):
            ask(client, "POST", f"{url}/promote")
            body = {"model_name": name, "version": args.version}
            ask(client, "POST", f"{serving}/deployments/", json=body)
        print(f"{name} is deployed")


if __name__ == "__main__":
    main()
