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

Keep FastAPI responsible for forecasts and policy and KEDA/HPA responsible for replica changes. Linear Regression powers the guided local demo. Phase 4 adds independent workload settings and live benchmark reports. The historical replay and its existing models remain available.

Phase 1 acceptance requires a configurable short-horizon forecast from actual Prometheus history, safe handling of incomplete and invalid observations, preservation of replay, and targeted tests. Cluster validation depends on the local runtime.

## Live forecast

`linear-live` in pas.yaml selects `LinearTrend` in src/pas/models/linear.py. It refits ordinary least squares with NumPy using recent Prometheus observations. The live presets use a 15-second model grid, 180 seconds of history, and a 120-second forecast. The workload and forecaster are scraped every five seconds, and the forecast refreshes every ten seconds. This leaves room for the grid alignment and scrape delays within the existing 45-second source-age limit. The Prometheus input is a trailing one-minute request rate. A custom query can be supplied in the preset or through `PAS_QUERY`.

The live forecast uses the existing peak-RPS policy across all future steps. The endpoint reports each step's interval-end timestamp and the service withdraws the live forecast on a failed cycle. A missing newest point or insufficient coverage fails inference. The replay clock and model presets still use minute buckets.

## Phase 2 scaling contract

`linear-live-only` uses the forecast trigger alone. `linear-live` adds HPA CPU utilization at 50% of requests. Both use a 120-second forecast and default to 45-second limits for generation age and source-scrape age. Replay models retain their minute timebase and use the configurable forecast generation age (90 seconds by default); they can generate a valid forecast before load from warm history.

The live service reads the underlying counter scrape timestamp and publishes `pas_source_observation_timestamp_seconds`. The default counter query selects the workload Service in its namespace. A custom live query needs a companion `observation_timestamp_query` returning the underlying source timestamp in epoch seconds. ScaledObject matches the demand and timestamps from the same scrape target and checks that its Pod is healthy, ready and non-terminating before taking the maximum across matching series.

The external trigger uses an explicit `AverageValue` target of effective per-pod RPS. HPA divides total predicted RPS once, applies tolerance, and respects replica limits and stabilization. Missing metrics are errors and genuine zero demand is a numeric sample. On a forecast or Prometheus outage, predictive-only holds current capacity within bounds. Hybrid can still scale up on CPU when metrics-server works. HPA skips downscaling while a configured metric is unavailable.

The local live presets use a per-preset capacity of 100 RPS per pod from a short single-pod test. With 20% headroom their target is 80 RPS per replica. The historical replay configuration retains the original 20 RPS capacity and 16 RPS target.

## Guided live demo

`src/pas/experiments/live.py` connects existing container and cluster startup, Helm deployment, Prometheus snapshots, and the k6 Job runner. The argparse entry points in `src/pas/cli.py` are `pas init`, `pas up`, `pas status`, `pas watch`, `pas dashboard`, `pas demo live`, `pas reset`, and `pas down`. The default is lane-b and forecast-only, with `--mode hybrid` for CPU fallback. The demo uses the normal 300-second stabilization setting. Reset stops only active guide-labeled Jobs and waits on HPA for the baseline.

The guided baseline checks the HPA's current external forecast metric, including a numeric zero, so a valid CPU metric alone cannot release the baseline in hybrid mode. Status shows both forecast generation age and source scrape age. The wait prints checks when a blocker changes and repeats the active checks in its timeout error.

Startup checks the Prometheus and Grafana HTTP health endpoints through bounded, retried port forwards. After resuming kind, rollout status can briefly reflect pod state from before the kubelet restarted.

The `pas-overview` Grafana dashboard uses `charts/workload/templates/forecast-rules.yaml` to read the installed capacity threshold, replica limits, model/mode, horizon and eligible forecast. The KEDA trigger and recording rule share the same PromQL helper. Forecast peaks are graphed at issue evaluation, and the forecaster API retains interval-end timestamps for individual predictions. HPA metric availability comes from kube-state-metrics. Headlamp uses the existing local kubeconfig.

## Workloads and live benchmarks

Each `lanes` entry represents one deployment in its own namespace. Lane settings can override the scaler preset, replica limits, sustainable RPS per pod, linear forecast horizon, startup delay, work units, node pool, and compatible application image. A live horizon must be a multiple of the preset's sample step. Services, scrapes, forecasts, scale targets, and k6 jobs use the namespace, so the same chart and Grafana dashboard work across lanes.

`pas benchmark` runs the four existing strategies with a common workload and offered traffic, one arm at a time. Each arm starts in a fresh namespace at the same ready minimum. Static stays at that minimum. Kubernetes observations measure desired, running and ready replicas, and k6 records the start of arrivals and the request summary. The output includes a Markdown report, CSVs, and k6 logs. Forecast evaluation replays both Linear Regression and LastValue with past-only Prometheus observations and scores shared target timestamps.
