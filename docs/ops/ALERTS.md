# Alerts and thresholds

All thresholds are environment configuration; `scripts/alert_check.py` emits one JSON line and exits:

- `0` — no alerts
- `1` — one or more alerts
- `2` — database/query error

| Setting | Default | Alert condition |
|---|---|---|
| `STALE_JOB_MINUTES` | 15 | `jobs.status='running'` with heartbeat older than window |
| `ALERT_COST_PER_LEAD_USD` | 0.12 | 1h average `CostEvent.cost_usd / units` above threshold |
| fixed | 1h | failed `webhook_deliveries` in the last hour |
| fixed | 24h | failed `payments` in the last 24 hours |

`/ops/metrics` adds process counters (`http_requests_total`, `http_errors_total`,
`jobs_processed_total`) to the same DB probe. It returns `403` unless the
`X-Metrics-Token` header matches `METRICS_TOKEN`; leave `METRICS_TOKEN` blank only
on a trusted private network.

## Suggested cron

```
*/5 * * * * leadforge cd /opt/leadforge && ./venv/bin/python scripts/alert_check.py >> /var/log/leadforge-alerts.log 2>&1
```

Wire the exit code into your existing paging/webhook integration. The repo does
not ship a live pager integration; that is deployment configuration.

## What is not claimed

No real alert fired, no production pager delivery, and no live cost breach are
claimed by the local gate. The probe logic and thresholds are verified with local
fixtures in `tests/test_phase5_ops.py`.
