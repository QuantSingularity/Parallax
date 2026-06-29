#!/usr/bin/env bash
#
# Vantage Observability Stack - one-command launcher
#
# Usage:
#   ./start.sh            Start the full stack + demo services (Docker Compose)
#   ./start.sh --down     Stop the stack
#   ./start.sh --down-v   Stop and wipe volumes
#   ./start.sh --logs     Tail logs
#   ./start.sh --test     Run both middleware test suites (Node + Python)
#
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

case "${1:-up}" in
  --down)   docker compose down ;;
  --down-v) docker compose down -v ;;
  --logs)   docker compose logs -f ;;
  --test)
    echo "== Python middleware tests =="
    ( cd middleware/python && python3 -m venv .venv && . .venv/bin/activate \
        && pip install -q -r requirements.txt pytest && pytest tests/ -q )
    echo "== Node middleware tests =="
    ( cd middleware/node && npm install && npm test )
    ;;
  up|*)
    echo "Starting Vantage observability stack..."
    docker compose up -d --build
    cat <<'MSG'

  Vantage is starting. UIs:
    Grafana:        http://localhost:3000   (dashboards, alerts, explore)
    Jaeger:         http://localhost:16686  (distributed traces)
    Prometheus:     http://localhost:9090   (metrics)
    Kibana:         http://localhost:5601    (logs)
    Alertmanager:   http://localhost:9093

  Demo services emitting telemetry:
    Python demo:    http://localhost:8080
    Node demo:      http://localhost:3001

  Tail logs:  ./start.sh --logs
  Stop:       ./start.sh --down
MSG
    ;;
esac
