#!/bin/bash
# ─── Vantage Kibana Setup ─────────────────────────────────────────────────────
# Imports pre-built saved searches into Kibana.
# Run after bootstrap.sh:
#   bash infra/kibana/setup.sh

KIBANA_URL="${KIBANA_URL:-http://localhost:5601}"

echo "→ Importing Kibana saved searches..."

# Error log search
curl -s -X POST "$KIBANA_URL/api/saved_objects/search/vantage-errors" \
  -H 'kbn-xsrf: true' \
  -H 'Content-Type: application/json' \
  -d '{
    "attributes": {
      "title": "Vantage - Errors",
      "description": "All ERROR level logs across Vantage services",
      "hits": 0,
      "columns": ["service", "level", "message", "trace_id", "http.route"],
      "sort": [["@timestamp", "desc"]],
      "kibanaSavedObjectMeta": {
        "searchSourceJSON": "{\"index\":\"vantage-logs\",\"query\":{\"query\":\"level:error\",\"language\":\"kuery\"},\"filter\":[]}"
      }
    }
  }' > /dev/null

echo "  ✓ Errors search"

# Slow requests search
curl -s -X POST "$KIBANA_URL/api/saved_objects/search/vantage-slow-requests" \
  -H 'kbn-xsrf: true' \
  -H 'Content-Type: application/json' \
  -d '{
    "attributes": {
      "title": "Vantage - Slow Requests (>500ms)",
      "description": "HTTP requests taking longer than 500ms",
      "hits": 0,
      "columns": ["service", "http.method", "http.route", "http.status_code", "http.duration_ms", "trace_id"],
      "sort": [["http.duration_ms", "desc"]],
      "kibanaSavedObjectMeta": {
        "searchSourceJSON": "{\"index\":\"vantage-logs\",\"query\":{\"query\":\"http.duration_ms > 500\",\"language\":\"kuery\"},\"filter\":[]}"
      }
    }
  }' > /dev/null

echo "  ✓ Slow requests search"

# Trace correlation search
curl -s -X POST "$KIBANA_URL/api/saved_objects/search/vantage-by-trace" \
  -H 'kbn-xsrf: true' \
  -H 'Content-Type: application/json' \
  -d '{
    "attributes": {
      "title": "Vantage - By Trace ID",
      "description": "Filter logs by trace_id for end-to-end request correlation",
      "hits": 0,
      "columns": ["service", "level", "message", "span_id", "http.route", "http.duration_ms"],
      "sort": [["@timestamp", "asc"]],
      "kibanaSavedObjectMeta": {
        "searchSourceJSON": "{\"index\":\"vantage-logs\",\"query\":{\"query\":\"trace_id: *\",\"language\":\"kuery\"},\"filter\":[]}"
      }
    }
  }' > /dev/null

echo "  ✓ Trace correlation search"

echo ""
echo "✅ Kibana setup complete."
echo "   Open Kibana → Discover → select saved searches from the list."
