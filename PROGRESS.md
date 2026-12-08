# Progress

Phase 2 implementation and local kind validation are complete. Phase 3 implementation and local kind validation are complete. Baseline working tree was clean on main before creating the local pas-v2 branch.

## Prior audit

- Old data can renew a forecast indefinitely. The original KEDA chart ignored forecast age and mapped missing forecast metrics to zero.
- Replay start/reset can race with inference, and the recorded replay clock and demand curve can diverge from actual k6 traffic.
- Missing telemetry can score as healthy. Analysis can mix startup delays or score old runs with new capacity and SLO settings.
- Runtime lacks rollout continuity, explicit degraded behavior, and dependency/model digest pinning. The compressed hybrid smoke does not isolate forecast-driven scaling.
- Baseline: 66 Python tests passed, one optional LSTM test skipped. Helm lint and four scaler-mode renders passed. Live kind/AKS, Go and Terraform were unverified.

## Phase 1 implementation

- Added the `linear-live` lane preset and live-only `LinearTrend` model. Reused NumPy and the existing forecaster engine, Prometheus client, metrics and Helm deployment.
- Live history uses 15-second samples over 180 seconds and predicts 60 seconds ahead by default. Forecast intervals have explicit end timestamps. Missing latest data, insufficient coverage and invalid outputs fail the cycle. A failed linear cycle withdraws the forecast and fails readiness. The historical replay timebase remains minute-based.
- Updated AGENTS.md, PROJECT.md, DEMO.md and PROGRESS.md. Runtime changes are in src/pas/models/linear.py, src/pas/forecaster/{engine,service}.py, src/pas/experiments/lanes.py, pas.yaml and charts/workload/. Regression tests are in tests/test_forecaster.py and tests/test_experiments.py.
- Verified `.venv/bin/ruff check --no-cache src tests` and `git diff --check`. Python test command `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -o addopts='' -q -p no:cacheprovider` reported 71 passed and one optional LSTM skip. Helm lint and rendering passed for off, static, HPA, predictive and the linear model.
- Live kind check used the existing lane-a Go workload, actual Prometheus scrapes and a local FastAPI process. The ramp returned HTTP 200 on 165 of 165 requests. Peak observed RPS in sampled forecast responses was 0.628 and the live scaling metric was exported. Five 60-second forecasts matched later Prometheus observations (MAE 2.732 RPS, RMSE 2.967 RPS). This was a light-ramp connectivity check with sparse samples. The new image, in-cluster Prometheus scrape of it, KEDA actuation and production behavior remain unverified.
- Phase 1 started from `0685403`. Runtime and regression tests are recorded in commits `2d99c4d` through `faebd5e`.

## Phase 2 implementation and validation

- Implemented per-scrape-target forecast freshness and source-scrape freshness. A linear cycle checks the timestamp of the underlying counter at the latest evaluation time. The chart requires a healthy, ready, non-terminating forecaster target and leaves unavailable metrics empty. Predictive-only held capacity on errors. Hybrid CPU requested an increase while a forecast error prevented decreases.
- Added the CPU-free `linear-live-only` preset and `pas live-load` using the existing k6 Job machinery. Live presets now forecast 120 seconds to test whether they can cover the observed end-to-end delay. The 60-second synthetic app warm-up is retained.
- Targeted forecaster, experiment, and policy tests passed (34 tests). The forecaster-only image build succeeded on the existing kind cluster. Calibration and live scale/fail/recover tests use lane-b.
- Local one-pod capacity calibration passed every tested step through 100 RPS (100.1 achieved, P95 2.6 ms, P99 9.4 ms, zero request errors). The highest rate was the test ceiling and was held for 15 seconds. Live presets use this measured point with 20% headroom (80 RPS per replica). Replay retains its 16 RPS threshold.
- After calibration, HPA established two ready replicas in lane-b. After Prometheus discovered its new ServiceMonitor, the generated HPA accepted a genuine zero forecast as a numeric external metric with target 80 RPS per pod. Missing data during discovery appeared as FailedGetExternalMetric.
- Forecast-only live scale-up observed on kind. At 20:21:05 UTC the service generated a 190.976 RPS forecast from a source scrape at 20:20:55. HPA consumed 95.488 RPS as the average across two replicas versus an 80 RPS target and requested three pods at 20:21:19. The first new pod became Ready at 20:22:19. A 120-second forecast horizon covered this 74-second generation-to-Ready path, but the observed one-minute demand rate had already exceeded 160 RPS before the first upscale. This run does not demonstrate proactive capacity arriving before demand or superiority to CPU autoscaling.
- The forecast-only k6 run completed 29,399 requests with zero errors or dropped iterations and 4.50 ms P95. Forecast-only scaled from two to six ready pods. Breaking the in-cluster forecaster's Prometheus connection produced FailedGetExternalMetric with six desired replicas held. After restoring the connection, forecast availability and ValidMetricFound recovered at six ready pods.
- Re-evaluated the deployed PromQL against actual archived scrapes. It returned 276.109 RPS at the original evaluation time, no metric when the same inputs were 90 seconds older, and no metric when only the source timestamp came from 75 seconds earlier. Hybrid exposed both CPU and forecast metrics before outage injection and retained the CPU metric when KEDA could no longer reach Prometheus.
- While KEDA's Prometheus endpoint was unreachable, hybrid HPA increased desired replicas from six to nine using CPU utilization alone (69% against a 50% target). The external metric was unavailable at that decision. The three new pods became ready within 65 seconds of that decision.
- Hybrid reached nine ready replicas. Its 570 RPS ramp produced 40,599 requests, zero errors or drops, and 2.31 ms P95. When observed load fell to 7.67 RPS, HPA held nine ready replicas with CPU near idle and FailedGetExternalMetric. Restoring the KEDA endpoint recovered both metrics. HPA started downscaling at 20:32:34 UTC, five minutes after metrics recovered, and returned to two ready replicas by 20:33:06 UTC. No workload replica count was manually changed during either ramp.

- Final full Python run: 74 passed, one optional LSTM skip and one Starlette TestClient deprecation warning. Ruff, Helm lint/rendering and git diff checks passed. Kind validation exercised local limits 2–20 without saturating the 20-replica ceiling. No cloud validation.
- Baseline commit was `d7be739` on local `pas-v2`. Lane-b is left healthy in hybrid mode at two ready replicas. Lane-a was not modified.

## Phase 3 implementation and validation

- Implemented guided CLI orchestration, preflight, image reuse, bounded baseline/traffic observation, owned-job interruption/reset, and non-destructive kind stop. The default forecast-only mode uses the unchanged Phase 2 scaling settings.
- The initial Helm upgrade found a kubectl-patch field ownership conflict from Phase 2 fault injection. Reclaimed Helm ownership of only the lane-b ScaledObject and verified the rendered trigger was unchanged before installing the dashboard's recording rule. No change to lane-a.
- Verified Headlamp Desktop on kind-pas with lane-b, the deployment's desired and ready counts during startup (six desired, three ready), individual pod readiness, and ScalingReplicaSet events.
- Executed all 25 dashboard queries through the installed Grafana dashboard's Prometheus datasource. During the first ramp, a sampled point showed 156.0 actual RPS, 455.3 predicted RPS, an 80 RPS per-pod target and a six-replica forecast requirement. The forecast-only CPU-fallback panel and empty error series were correctly absent.
- The first guided ramp started at two ready pods, reached six ready pods, and sent 29,364 completed HTTP requests with zero HTTP errors, 35 dropped iterations and 118.28 ms client P95.
- First guided run completed at two ready replicas after HPA reduced from six to four, three, then two. Reset returned two ready replicas without deleting completed Jobs. The second guided run started from the same two pods, with a shorter 200-second configurable load profile and unchanged stabilization.
- Verified the real `pas status`, `pas watch` and `pas dashboard` commands. Dashboard returned the scoped Grafana URL, and an occupied port was rejected with an actionable error. Headlamp also showed the two-ready baseline. Grafana reliability queries against recorded Phase 2 outage data showed external metric unavailable and CPU fallback active.
- Final full Python suite: 85 passed, one optional LSTM skip and one Starlette deprecation warning. Ruff, Helm lint/rendering and git diff checks passed.

- The second guided run used `--rates 10 100 230 230 10 --stage-seconds 40` and observed 2 → 5 → 2 ready pods. It completed 23,199 HTTP requests with zero errors or drops and 5.34 ms client P95. The independent Watch command confirmed the final baseline and reported the current scale-down event. A subsequent `pas up --lane lane-b` reused the existing cluster and both images and reached two ready replicas.
- Changes are in src/pas/cli.py, src/pas/experiments/{live,loadgen}.py, src/pas/{infra,kube}.py, the workload Helm templates, k8s/monitoring/dashboards/predictive-autoscaling.json, tests/{test_live,test_experiments}.py and the project documentation. Phase 3 started from `e590e49`. At the end of live validation, lane-b was healthy in forecast-only mode and lane-a workloads were left alone.
- First-time platform installation and stopping the entire local cluster were not exercised during live validation. Tests verify that `pas down` delegates to a non-destructive stop. Phase 4 starts by adding an optional advanced forecaster behind the existing model interface and comparing it with the linear baseline.
