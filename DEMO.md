# Present PAS live

The guided demo uses real HTTP requests, the in-cluster Linear Regression forecaster, and KEDA/HPA. It defaults to forecast-only in `lane-b`. Forecast-driven scaling is verified. A proactive performance advantage over reactive scaling has yet to be established.

## Prepare the environment

Install Python 3.11 or newer, Docker, kind, kubectl, and Helm. Install Headlamp Desktop if you want the Kubernetes visual view. Start Docker before opening a terminal in the repository.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
pas init
pas up --lane lane-b
```

On Windows, activate the virtual environment with `.venv\Scripts\Activate.ps1` in PowerShell. `pas init` creates or starts kind, checks nodes and the monitoring APIs, and installs the platform if absent. `pas up` loads or builds missing images, deploys the lane, and waits for the minimum ready replicas and a valid forecast. Subsequent runs reuse the cluster and images. After changing application or forecaster code, explicitly rebuild the affected image before deployment.

Use `lane-b` for the demo. The commands below operate on that lane. `pas down` is a cluster-wide stop, so it pauses every lane while preserving cluster disks, images, and stored monitoring data.

## Open the views

In a second terminal, run:

```sh
pas dashboard --lane lane-b
```

Open the printed Grafana URL and sign in with the local admin credentials shown in that terminal. Leave the terminal open while you present. Use `--port 3001` if port 3000 is occupied. The dashboard opens with lane-b selected and refreshes every 10 seconds.

In Headlamp Desktop, select **Home → kind-pas → Workloads → Deployments**. Set **Namespaces** to **lane-b** and deselect any other namespace. Open **demo-api** and show **Replicas** and **Pods**. Click a pod name to inspect its **Ready** condition. The deployment's **Events** section shows `ScalingReplicaSet` events. For HPA's reason for changing replicas, use `pas watch` or the HPA resource in Headlamp when shown by the cluster view.

## Run the presentation

```sh
pas status --lane lane-b
pas demo live --lane lane-b
```

The demo pauses in an interactive terminal before generating load. Press Enter after showing the two initial pods. Use `--yes` for an unattended run. Use `--mode hybrid` to add CPU-based scaling, or leave the default forecast-only mode selected to isolate the effect of the ML forecast.

1. **Initial state.** Show two ready `demo-api` pods and the current RPS, forecast age, and 120-second horizon in the terminal or Grafana.
2. **Ramp.** Explain that k6 makes real HTTP requests and the model fits a linear trend to the last 180 seconds of Prometheus data. The default arrival profile starts at 10 RPS, ramps to 230 RPS, holds, then ramps back to 10 RPS.
3. **Scaling.** Point to the forecast peak and required-replica estimate at the live target of 80 RPS per pod. Show HPA increasing desired replicas and Headlamp showing new pods as they warm up and become Ready.
4. **Recovery.** Show traffic falling and the forecast subsiding. The normal profile waits through the configured 300-second scale-down stabilization. HPA eventually returns to two ready pods. The terminal prints the observed initial, peak, and final replica counts and the k6 result.

The load lasts five minutes by default. Stabilization and readiness bring a complete run to roughly ten minutes after initialization. The Grafana forecast line uses the time the forecast was evaluated for scaling. Individual future interval-end times are available from the forecaster's `/forecast` endpoint. Use Headlamp or `pas watch --lane lane-b` to follow Kubernetes while the demo runs.

## Reset, repeat, and stop

```sh
pas reset --lane lane-b
pas demo live --lane lane-b --yes
pas down
```

`pas reset` stops active Jobs marked as guided demos in the selected namespace and waits for HPA to restore the minimum with fresh metrics. It retains completed Job logs and leaves replay or independent k6 Jobs in place. Ctrl+C during the ramp attempts to stop only the Job that invocation started. Ctrl+C during stabilization leaves HPA running.

After `pas down`, run `pas up --lane lane-b` and `pas status --lane lane-b`. At idle, look for two ready pods, 0 RPS forecasts, and `HPA forecast available (ValidMetricFound)`. Reopen the dashboard forward if it disconnected when the cluster stopped.

Allow several minutes for forecast warm-up after restarting immediately after a scale-down. Prometheus can retain samples from retired pods in its lookback window after a stop. The forecaster waits until it has a fresh source observation.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Docker is unavailable | Start Docker and rerun `pas init`. |
| PAS reports a context mismatch | Select `kind-pas` with `kubectl config use-context kind-pas`. |
| Forecast or actual RPS is unavailable | Run `pas status --lane lane-b`. New ServiceMonitors can take up to two minutes to appear. Inspect `kubectl -n lane-b logs deploy/demo-api-forecaster --tail=30` if it persists. |
| Idle forecast is zero but the HPA metric is unavailable | Zero is valid once both age checks pass and HPA sees the external sample. Check the source age in `pas status --lane lane-b`, then run `kubectl -n lane-b describe hpa keda-hpa-demo-api` and `kubectl -n keda logs deploy/keda-operator --tail=30`. The live presets use five-second scrapes and ten-second forecast cycles to stay within the 45-second limit. Rerun `pas up --lane lane-b` to deploy the current presets. |
| Namespace has an active k6 Job | Let replay or independent load finish. Use `pas reset` for active guided load. |
| Helm reports a trigger conflict after manual fault injection | Restore Helm ownership for the affected namespace before rerunning. Ordinary mode changes use Helm and do not need a manual edit to the ScaledObject. |
| Replica count remains high after traffic ends | Look for a fresh forecast and HPA metric status in `pas watch`. The five-minute scale-down stabilization delays reductions. |
| Grafana port is busy | Run `pas dashboard --lane lane-b --port 3001`, or stop the previous forward with Ctrl+C. |

Historical replay remains available through `pas demo start` and `pas demo stop`. Select each replay lane in its own Grafana tab when comparing them.

## Verified local results

The Phase 3 stabilization check used the normal 300-second scale-down window. Each run returned to two ready pods automatically, with zero HTTP errors and zero dropped iterations.

| Run | Initial → peak → final ready pods | HTTP requests | Client P95 |
| --- | --- | ---: | ---: |
| Default | 2 → 6 → 2 | 29,399 | 6.75 ms |
| Shorter repeat after reset | 2 → 5 → 2 | 23,199 | 4.60 ms |
| Default after `pas down` and `pas up` | 2 → 6 → 2 | 29,400 | 4.04 ms |

```sh
pas demo live --lane lane-b --yes --rates 10 100 230 230 10 --stage-seconds 40
```
