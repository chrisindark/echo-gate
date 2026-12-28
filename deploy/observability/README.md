# Echo Gate observability assets

- **Prometheus scrape target:** `GET /metrics` on the gateway API (plain
  Prometheus text exposition; disable with `METRICS_ENABLED=false`).
- **Grafana dashboard:** `grafana/echo-gate-dashboard.json` — request rate,
  error rate, latency histogram percentiles, cache hit rate by layer, cache
  time/cost saved, quota rejections, provider errors, circuit breaker state, and
  worker queue depth. Import it in Grafana and pick the Prometheus data source
  via the `datasource` variable.
- **Kubernetes:** enable the Helm chart's `monitoring.serviceMonitor.enabled`
  and `monitoring.prometheusRule.enabled` values (see the chart README).

The `/metrics` endpoint and all metric helpers are fail-open: initialization or
scrape-time probe failures are logged and never block startup or serving.
