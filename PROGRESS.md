# Progress

Phase 1 implementation complete. Phase 2 and later are pending. Baseline working tree was clean on main before creating the local pas-v2 branch.

## Prior audit

- Old data can renew a forecast indefinitely. KEDA currently ignores forecast age and maps missing forecast metrics to zero.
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
- Next task, when Phase 2 is authorized, is to implement a controller-side freshness guard with defined hybrid and forecast-only degraded behavior, then verify replica limits, forecast-driven scale-up, recovery and stabilized scale-down on kind.
