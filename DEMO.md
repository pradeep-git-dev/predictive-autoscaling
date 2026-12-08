# Local runtime

Existing command sequence from CI and the runbook. The prior review verified Helm rendering and Python tests. The Phase 1 live forecast path was verified separately below. The full V2 scaling demonstration is pending.

```sh
python -m pip install -e '.[dev]'
pas infra up
pas platform install
pas build --no-with-lstm
pas doctor
pas smoke
kubectl --context kind-pas -n lane-a get pods -w
```

Grafana can be reached with `kubectl --context kind-pas -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80`. See docs/runbook.md for calibrated capacity, historical replay, and diagnostics. Headlamp, the live ramp, and an observed automatic scale-down are pending demonstration work.

To stop the local cluster while preserving it, use `pas infra stop`. Inspect `pas infra --help` and the runbook before teardown. Use `pas doctor` and check the active kubectl context when diagnosing connectivity.

## Phase 1 live forecast check

Use the existing running local lane. The check runs the FastAPI service locally against actual demo-api and Prometheus services in kind.

```sh
kubectl --context kind-pas get nodes
kubectl --context kind-pas -n lane-a port-forward svc/demo-api 18081:80
kubectl --context kind-pas -n monitoring port-forward svc/kube-prometheus-stack-prometheus 19091:9090
```

Run the port-forwards in separate terminals. In another terminal, use the existing service CLI.

```sh
pas serve --model linear --lane lane-a --prometheus http://127.0.0.1:19091 --interval 15
```

Send actual traffic to `http://127.0.0.1:18081/work?units=2`. Inspect `http://127.0.0.1:8000/forecast` and `/metrics`. Check for `pas_predicted_rps{lane="lane-a",model="linear"}` and use `forecast_ends_at` to match predictions to later observations. If `/readyz` returns 503, inspect the forecaster logs and query `sum(rate(demo_requests_received_total{namespace="lane-a"}[1m]))` in Prometheus. Allow Prometheus to collect a full observation window after a long cluster stop.

The existing Helm deployment path accepts `pas lane deploy lane-a --scaler linear-live` after a forecaster image rebuild. The live check uses the existing deployment and leaves its scaler configuration in place. Controller-driven scale-up and scale-down with this preset are subsequent validation work.
