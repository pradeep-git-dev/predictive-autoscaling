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

## Phase 2 local validation

Use an unused lane. The example uses lane-b on the existing kind cluster and keeps lane-a untouched. Commands below assume PAS is installed in the active Python environment.

```sh
pas build --only forecaster --no-with-lstm --tag pas-v2-phase2
pas capacity --lane lane-b --steps 15 20 25 35 50 75 100 --step-seconds 15 --settle-seconds 5
pas lane deploy lane-b --scaler off --startup-delay 0
pas lane deploy lane-b --scaler linear-live-only
kubectl --context kind-pas -n lane-b rollout status deployment/demo-api --timeout=180s
kubectl --context kind-pas -n lane-b rollout status deployment/demo-api-forecaster --timeout=180s
pas live-load lane-b --rates 10 10 230 230 10 --stage-seconds 60
```

The capacity test temporarily uses a one-pod static lane for calibration. During the live ramp HPA owns replicas. Watch with `kubectl --context kind-pas -n lane-b get deploy,pods,hpa,scaledobject -w`. For a new ServiceMonitor allow up to two minutes for Prometheus config reload and discovery. A healthy idle forecast should be a numeric zero or low RPS. If the HPA target is unknown, inspect lane-b Prometheus targets and forecaster logs before starting the ramp.

Switch to hybrid with `pas lane deploy lane-b --scaler linear-live`. With low traffic and valid metrics, allow the five-minute scale-down stabilization window to elapse before expecting a return to two replicas.

### Fault checks on the isolated lane

After forecast-only has scaled up, interrupt only its Prometheus connection and watch for `FailedGetExternalMetric`. Restore the connection and watch for `ValidMetricFound`.

```sh
kubectl --context kind-pas -n lane-b set env deployment/demo-api-forecaster PAS_PROMETHEUS_URL=http://127.0.0.1:1
kubectl --context kind-pas -n lane-b describe hpa keda-hpa-demo-api
kubectl --context kind-pas -n lane-b set env deployment/demo-api-forecaster PAS_PROMETHEUS_URL=http://kube-prometheus-stack-prometheus.monitoring.svc:9090
```

With the hybrid preset, the second trigger is Prometheus. The following check starts from six ready replicas, which is where the forecast-only validation left the lane. Run it only on isolated local kind. After confirming the forecast metric is unavailable, drive CPU utilization with the calibrated workload and restore the endpoint before checking scale-down.

```sh
pas lane deploy lane-b --scaler linear-live
kubectl --context kind-pas -n lane-b patch scaledobject/demo-api --type=json -p '[{"op":"replace","path":"/spec/triggers/1/metadata/serverAddress","value":"http://127.0.0.1:1"}]'
pas live-load lane-b --rates 10 570 570 10 --stage-seconds 35
kubectl --context kind-pas -n lane-b patch scaledobject/demo-api --type=json -p '[{"op":"replace","path":"/spec/triggers/1/metadata/serverAddress","value":"http://kube-prometheus-stack-prometheus.monitoring.svc:9090"}]'
```

Observed on kind: forecast-only went from two to six ready replicas. During the hybrid connectivity fault, CPU raised six to nine ready replicas, and low demand did not cause a downscale while the external metric was unavailable. After reconnection the HPA started downscaling at five minutes and returned to two ready replicas about half a minute later.
