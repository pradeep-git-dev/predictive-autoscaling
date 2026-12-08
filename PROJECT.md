# PAS

PAS studies Kubernetes autoscaling locally on kind and optionally on AKS. It compares provisioned capacity, latency, and errors under controlled traffic.

## Existing architecture

k6 sends HTTP traffic to the Go demo-api. Prometheus scrapes per-pod arrivals and workload metrics. FastAPI forecasts demand and exports RPS to Prometheus. KEDA supplies the external metric to HPA, which owns replica changes. Grafana visualizes the system.

| Area | Location and entry points |
| --- | --- |
| Workload | app/server.go and app/main.go. GET /work, /metrics, /readyz, /healthz |
| Live and replay forecasts | src/pas/forecaster/service.py (Settings, ForecasterService, create_app), src/pas/forecaster/engine.py (Engine) |
| Forecaster HTTP | GET /healthz, /readyz, /forecast, /metrics. POST /control/start and /control/reset for replay |
| Models | src/pas/models/ (Forecaster, SeasonalNaive, LastValue, FourierArima, LSTM, optional Prophet, replay Oracle) |
| Scaling | src/pas/policy.py (lead_target, desired_replicas), charts/workload/templates/ (demo-api and forecaster Deployments and Services, HPA or ScaledObject) |
| Metrics | Forecast source sum(rate(demo_requests_received_total{namespace="…"}[1m])). Scaling signal pas_predicted_rps by lane/model. Diagnostics pas_observed_rps, pas_forecast_rps, pas_forecast_last_success_timestamp_seconds |
| Configuration and infrastructure | pas.yaml, src/pas/config.py, src/pas/infra.py, infra/kind/cluster.yaml, infra/terraform/, k8s/monitoring/ |
| Experiments | loadgen/replay.js, loadgen/capacity.js, src/pas/experiments/, src/pas/backtest.py, src/pas/analysis/metrics.py |
| CLI | src/pas/cli.py. Existing commands include infra, platform, build, lane, data, train, backtest, serve, smoke, capacity, lag, doctor and experiment tooling. Run pas --help for the command inventory. |

The chart divides predicted RPS by calibrated sustainable per-pod RPS after headroom. Hybrid presets add a CPU trigger. The shared policy computes a peak across the configured lead interval. Replay uses a warm history and a wall-clock anchor.

## PAS V2 target

Keep FastAPI responsible for forecasts and policy and KEDA/HPA responsible for replica changes. Add recent-data linear regression for the live demo, then validate reactive fallback and replica behavior. Later phases add a streamlined k6/Grafana/Headlamp demo, optional LightGBM, independent workload configuration and reproducible benchmark reports. Keep research replay separate and retain useful optional models. The default demo must run locally and use real traffic and controller-driven scale-up and scale-down.

Phase 1 acceptance requires a configurable short-horizon forecast from actual Prometheus history, safe handling of incomplete and invalid observations, preservation of replay, and targeted tests. Cluster validation depends on the local runtime.

## Phase 1 live preset

`linear-live` in pas.yaml selects `LinearTrend` in src/pas/models/linear.py. It refits ordinary least squares with the existing NumPy dependency using recent Prometheus observations only. By default the preset uses 15-second samples, 180 seconds of history, a 60-second forecast, and a 15-second cycle. The Prometheus input is a trailing 1-minute request rate sampled every 15 seconds. A custom query can be supplied in the preset or through `PAS_QUERY`.

The live forecast uses the existing peak-RPS policy across all future steps. The endpoint reports each step's interval-end timestamp and the service withdraws the live forecast on a failed cycle. A missing newest point or insufficient coverage fails inference. The replay clock and model presets still use minute buckets. Controller-side freshness and fallback during an outage are Phase 2 work.
