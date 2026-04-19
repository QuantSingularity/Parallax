#!/bin/bash
# ─── Vantage Elasticsearch Bootstrap ──────────────────────────────────────────
# Sets up ILM (Index Lifecycle Management) policies and index templates
# for structured log retention.
#
# Run once after Elasticsearch is healthy:
#   bash infra/elasticsearch/bootstrap.sh

ES_URL="${ELASTICSEARCH_URL:-http://localhost:9200}"

echo "→ Waiting for Elasticsearch..."
until curl -s "$ES_URL/_cluster/health" | grep -q '"status":"green"\|"status":"yellow"'; do
  sleep 3
done
echo "✓ Elasticsearch is up"

# ── ILM Policy: vantage-logs ───────────────────────────────────────────────────
echo "→ Creating ILM policy: vantage-logs-policy"
curl -s -X PUT "$ES_URL/_ilm/policy/vantage-logs-policy" \
  -H 'Content-Type: application/json' \
  -d '{
    "policy": {
      "phases": {
        "hot": {
          "min_age": "0ms",
          "actions": {
            "rollover": {
              "max_primary_shard_size": "10gb",
              "max_age": "1d"
            }
          }
        },
        "warm": {
          "min_age": "3d",
          "actions": {
            "shrink":    { "number_of_shards": 1 },
            "forcemerge": { "max_num_segments": 1 }
          }
        },
        "cold": {
          "min_age": "7d",
          "actions": {
            "freeze": {}
          }
        },
        "delete": {
          "min_age": "30d",
          "actions": {
            "delete": {}
          }
        }
      }
    }
  }' | python3 -m json.tool
echo "✓ ILM policy created"

# ── Index Template: vantage-logs ───────────────────────────────────────────────
echo "→ Creating index template: vantage-logs"
curl -s -X PUT "$ES_URL/_index_template/vantage-logs" \
  -H 'Content-Type: application/json' \
  -d '{
    "index_patterns": ["vantage-logs-*", "vantage-misc-*"],
    "template": {
      "settings": {
        "number_of_shards":   1,
        "number_of_replicas": 0,
        "index.lifecycle.name":           "vantage-logs-policy",
        "index.lifecycle.rollover_alias": "vantage-logs"
      },
      "mappings": {
        "dynamic_templates": [
          {
            "strings_as_keywords": {
              "match_mapping_type": "string",
              "mapping": {
                "type": "text",
                "fields": {
                  "keyword": { "type": "keyword", "ignore_above": 256 }
                }
              }
            }
          }
        ],
        "properties": {
          "@timestamp":    { "type": "date" },
          "level":         { "type": "keyword" },
          "message":       { "type": "text" },
          "service":       { "type": "keyword" },
          "environment":   { "type": "keyword" },
          "version":       { "type": "keyword" },
          "trace_id":      { "type": "keyword" },
          "span_id":       { "type": "keyword" },
          "host":          { "type": "keyword" },
          "logger":        { "type": "keyword" },
          "http.method":        { "type": "keyword" },
          "http.route":         { "type": "keyword" },
          "http.status_code":   { "type": "integer" },
          "http.duration_ms":   { "type": "float" }
        }
      }
    }
  }' | python3 -m json.tool
echo "✓ Index template created"

# ── Kibana Index Pattern (via Kibana Saved Objects API) ────────────────────────
KIBANA_URL="${KIBANA_URL:-http://localhost:5601}"
echo "→ Waiting for Kibana..."
until curl -s "$KIBANA_URL/api/status" | grep -q '"level":"available"'; do
  sleep 5
done
echo "✓ Kibana is up"

echo "→ Creating Kibana index pattern: vantage-logs-*"
curl -s -X POST "$KIBANA_URL/api/saved_objects/index-pattern/vantage-logs" \
  -H 'kbn-xsrf: true' \
  -H 'Content-Type: application/json' \
  -d '{
    "attributes": {
      "title":     "vantage-logs-*",
      "timeFieldName": "@timestamp",
      "fields": "[]"
    }
  }' | python3 -m json.tool
echo "✓ Kibana index pattern created"

echo ""
echo "✅ Vantage Elasticsearch bootstrap complete."
echo "   Open Kibana → Discover → select 'vantage-logs-*'"
