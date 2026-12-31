"""
Run Parallax and the services it uses as local processes, without Docker.

Needs PostgreSQL with TimescaleDB, Redis, psql and node on PATH, BridgeX built
(npm ci && npm run build in services/bridgex/server), and Python environments
holding each service's requirements (Cortex's include drift-detection's):

    PG_URL=postgresql://user:password@localhost:5432 REDIS_URL=redis://localhost:6379 \\
    python scripts/local_stack.py demo \\
        --clarium-python .venvs/clarium/bin/python \\
        --cortex-python .venvs/cortex/bin/python \\
        --datasync-python .venvs/datasync/bin/python

The databases parallax_clarium, parallax_cortex, parallax_datasync,
parallax_bridgex and parallax_decisions are dropped and created on every start.
"""

import argparse
import base64
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ROOT / "services"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def psql(url: str, *args: str) -> None:
    command = ["psql", url, "-X", "-q", "-v", "ON_ERROR_STOP=1", *args]
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)


def fresh_database(server: str, name: str) -> str:
    admin = f"{server}/postgres"
    psql(admin, "-c", f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    psql(admin, "-c", f"CREATE DATABASE {name}")
    return f"{server}/{name}"


class Stack:
    def __init__(self, work: Path):
        self.work = work
        self.processes: list = []

    def serve(self, name: str, python: str, app: str, cwd: Path, env: dict, *extra):
        port = free_port()
        command = [python, "-m", "uvicorn", app, "--port", str(port), *extra]
        return self.launch(name, command, cwd, env, port)

    def launch(self, name: str, command: list, cwd: Path, env: dict, port: int):
        log = (self.work / f"{name}.log").open("w")
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        self.processes.append(process)
        url = f"http://127.0.0.1:{port}"
        for _ in range(60):
            if process.poll() is not None:
                break
            try:
                urllib.request.urlopen(url + "/health", timeout=2)
                return url
            except OSError:
                time.sleep(0.5)
        tail = (self.work / f"{name}.log").read_text()[-3000:]
        raise SystemExit(f"{name} did not start:\n{tail}")

    def stop(self) -> None:
        for process in self.processes:
            process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


def start(stack: Stack, args, server: str, redis: str) -> dict:
    """Start everything and return the environment a client needs."""
    base = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    key = {
        name: secrets.token_hex(24)
        for name in ("clarium", "clarium_admin", "cortex", "cortex_write", "guard")
    }
    key.update({name: secrets.token_hex(24) for name in ("datasync", "api", "admin")})

    clarium_db = fresh_database(server, "parallax_clarium")
    psql(clarium_db, "-f", str(SERVICES / "clarium/infra/postgres/init.sql"))
    watch_list = stack.work / "sanctions"
    watch_list.mkdir()
    for name in ("sdn.csv", "alt.csv"):
        # A plain copy gets today's time, so the sample does not count as stale.
        source = SERVICES / "clarium/infra/sanctions/sample" / name
        shutil.copyfile(source, watch_list / name)
    clarium_env = {
        **base,
        "DATABASE_URL": clarium_db.replace("postgresql://", "postgresql+asyncpg://"),
        "REDIS_URL": f"{redis}/11",
        "ENVIRONMENT": "development",
        "RULES_DIR": str(SERVICES / "clarium/rules/jurisdictions"),
        "UPLOAD_DIR": str(stack.work / "uploads"),
        "SECRET_KEY": secrets.token_hex(32),
        "DATA_ENCRYPTION_KEYS": base64.urlsafe_b64encode(os.urandom(32)).decode(),
        "METRICS_TOKEN": secrets.token_hex(32),
        "ADMIN_API_KEYS": f"local:{key['clarium_admin']}",
        "SERVICE_API_KEYS": f"parallax:{key['clarium']}",
        "ERASURE_SERVICES": "parallax",
        "AML_REQUIRE_KYC": "false",
        "AML_CHECK_RATE_LIMIT": "100000",
        "SANCTIONS_SCREENING_ENABLED": "true",
        "SANCTIONS_LIST_DIR": str(watch_list),
        "OCR_SERVICE_URL": "mock",
        "FX_RATES_URL": "",
    }
    clarium = stack.serve(
        "clarium",
        args.clarium_python,
        "src.main:app",
        SERVICES / "clarium/backend",
        clarium_env,
    )

    cortex_db = fresh_database(server, "parallax_cortex")
    cortex_env = {
        **base,
        "PYTHONPATH": str(SERVICES / "cortex/common"),
        "DATABASE_URL": cortex_db,
        "REDIS_URL": f"{redis}/12",
        "CORTEX_API_KEY": key["cortex"],
        "CORTEX_WRITE_KEY": key["cortex_write"],
        "CORTEX_GUARD_KEY": key["guard"],
        "CORTEX_AUTH_DISABLED": "false",
        "ARTIFACT_ROOT": str(stack.work / "artifacts"),
        "KAFKA_BOOTSTRAP_SERVERS": "127.0.0.1:1",
    }
    subprocess.run(
        [args.cortex_python, "-m", "cortex_common.migrate"],
        env=cortex_env,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    registry = stack.serve(
        "model-registry",
        args.cortex_python,
        "src.main:app",
        SERVICES / "cortex/model-registry",
        cortex_env,
    )
    serving = stack.serve(
        "serving",
        args.cortex_python,
        "src.main:app",
        SERVICES / "cortex/serving",
        {**cortex_env, "MODEL_REGISTRY_URL": registry},
    )
    model_env = {
        **base,
        "CORTEX_REGISTRY_URL": registry,
        "CORTEX_SERVING_URL": serving,
        "CORTEX_API_KEY": key["cortex"],
    }
    seed_model = [args.cortex_python, str(ROOT / "scripts/seed_model.py")]
    subprocess.run(seed_model, env=model_env, check=True)
    # A second version that is registered only, for what-if runs.
    second = ["--version", "2", "--seed", "2", "--no-deploy"]
    subprocess.run(seed_model + second, env=model_env, check=True)

    datasync_db = fresh_database(server, "parallax_datasync")
    psql(datasync_db, "-f", str(SERVICES / "datasync/infra/timescaledb/init.sql"))
    datasync_env = {
        **base,
        "DATABASE_URL": datasync_db,
        "REDIS_URL": f"{redis}/13",
        "API_KEY": key["datasync"],
    }
    subprocess.run(
        [args.datasync_python, str(ROOT / "scripts/seed_market.py")],
        env=datasync_env,
        check=True,
    )
    datasync = stack.serve(
        "datasync",
        args.datasync_python,
        "api.src.main:app",
        SERVICES / "datasync",
        datasync_env,
    )

    drift = stack.serve(
        "drift-detection",
        args.cortex_python,
        "src.main:app",
        SERVICES / "cortex/drift-detection",
        {**cortex_env, "CORTEX_STREAMING": "false"},
    )

    bank_home = SERVICES / "bridgex/server"
    if not (bank_home / "dist/index.js").exists():
        raise SystemExit("Build BridgeX first: npm ci && npm run build")
    bank_db = fresh_database(server, "parallax_bridgex")
    for name in ("init.sql", "seed.sql"):
        psql(bank_db, "-f", str(SERVICES / "bridgex/infra/postgres" / name))
    bank_port, parallax_port = free_port(), free_port()
    bank_env = {
        **base,
        "PORT": str(bank_port),
        "DATABASE_URL": bank_db,
        "REDIS_URL": f"{redis}/14",
        "ENCRYPTION_KEY": secrets.token_hex(32),
        "ALLOW_PRIVATE_WEBHOOKS": "true",
        "SYNC_INTERVAL_MS": "3000",
    }
    bridgex = stack.launch(
        "bridgex", ["node", "dist/index.js"], bank_home, bank_env, bank_port
    )
    feed = {
        "BRIDGEX_URL": bridgex,
        "BRIDGEX_CLIENT_ID": "sandbox_client_id",
        "BRIDGEX_CLIENT_SECRET": "sandbox_client_secret",
    }

    decisions_db = fresh_database(server, "parallax_decisions")
    client = {
        "PARALLAX_API_KEY": key["api"],
        "PARALLAX_ADMIN_KEY": key["admin"],
    }
    parallax_env = {
        **base,
        **client,
        "PYTHONPATH": str(ROOT / "decision/src"),
        "PARALLAX_DATABASE_URL": decisions_db.replace(
            "postgresql://", "postgresql+asyncpg://"
        ),
        "PARALLAX_MASTER_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
        "PARALLAX_SIGNING_KEY": base64.b64encode(os.urandom(32)).decode(),
        "CLARIUM_URL": clarium,
        "CLARIUM_API_KEY": key["clarium"],
        "CORTEX_URL": serving,
        "CORTEX_API_KEY": key["cortex_write"],
        "DATASYNC_URL": datasync,
        "DATASYNC_API_KEY": key["datasync"],
        **feed,
        "BRIDGEX_CALLBACK_URL": f"http://127.0.0.1:{parallax_port}/v1/bank/webhook",
        "CORTEX_DRIFT_URL": drift,
        "CORTEX_DRIFT_KEY": key["guard"],
        "CORTEX_REGISTRY_URL": registry,
    }
    command = [args.parallax_python, "-m", "uvicorn", "--factory"]
    command += ["parallax_decision.api:create_app", "--port", str(parallax_port)]
    client["PARALLAX_URL"] = stack.launch(
        "parallax", command, ROOT / "decision", parallax_env, parallax_port
    )
    return {**client, **feed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("mode", choices=("run", "demo"))
    for name in ("clarium", "cortex", "datasync", "parallax"):
        parser.add_argument(f"--{name}-python", default=sys.executable)
    args = parser.parse_args()
    for name in ("clarium", "cortex", "datasync", "parallax"):
        # Children run in other directories, so relative paths must be fixed here.
        path = getattr(args, f"{name}_python")
        setattr(args, f"{name}_python", os.path.abspath(shutil.which(path) or path))
    server = os.environ.get("PG_URL", "").rstrip("/")
    redis = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379").rstrip("/")
    if not server:
        parser.error(
            "Set PG_URL, for example postgresql://user:password@localhost:5432"
        )

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with tempfile.TemporaryDirectory(prefix="parallax-") as work:
        stack = Stack(Path(work))
        try:
            client = start(stack, args, server, redis)
            if args.mode == "demo":
                demo = str(ROOT / "scripts/demo.py")
                command = [args.parallax_python, demo, "--model-version", "2"]
                subprocess.run(command, env={**os.environ, **client}, check=True)
                return
            print("\nParallax is running. In another shell:\n")
            for name, value in client.items():
                print(f"  export {name}={value}")
            print("\nPress Ctrl+C to stop.")
            signal.pause()
        except KeyboardInterrupt:
            pass
        finally:
            stack.stop()


if __name__ == "__main__":
    main()
