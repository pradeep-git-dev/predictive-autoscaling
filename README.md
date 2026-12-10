# Predictive Autoscaling for Kubernetes

PAS is a local Kubernetes lab for testing whether a short-term demand forecast can help an autoscaler start pods early enough to serve additional traffic. Kubernetes can request new pods quickly, but scheduling, startup, and readiness take time. This project lets you watch that delay, compare four scaling strategies under the same load, and measure the tradeoff between latency and the number of replicas you run.

The default demo sends real HTTP requests to a Go service, forecasts demand with Linear Regression, and uses KEDA and the Kubernetes Horizontal Pod Autoscaler (HPA) to scale it. Run the demo without a cloud account, a training dataset, or a pre-trained model.

## What you can do

- Run a guided demo that starts at two ready pods, generates traffic, and waits for automatic scale-down.
- Give each workload a namespace, scaling strategy, replica limits, and a capacity estimate.
- Watch traffic, forecasts, and readiness in Grafana, Prometheus, Headlamp, or the terminal.
- Compare static, CPU HPA, forecast-only, and hybrid scaling with the same k6 traffic profiles.
- Evaluate Linear Regression against a last-value baseline using the same future observation timestamps.

## Architecture

```mermaid
flowchart LR
    K6[k6 load generator] -->|HTTP requests| App[Go application pods]
    App -->|Request counters and latency| Prom[Prometheus]
    Prom -->|Recent request rate| FC[Python FastAPI forecaster]
    FC -->|Forecast and timestamps| Prom
    Prom -->|Eligible peak demand| KEDA[KEDA external metrics]
    KEDA --> HPA[Kubernetes HPA]
    CPU[Metrics Server] -->|CPU utilization in reactive or hybrid mode| HPA
    HPA -->|Desired replicas| App
    Prom --> Grafana[Grafana dashboards]
    App -->|Status from the Kubernetes API| Headlamp[Headlamp or kubectl]
```

| Component | Role |
| --- | --- |
| Docker, kind, and Helm | Run and package the local Kubernetes cluster, platform services, and workload deployments. |
| Go demo API | Serves `/work`, exports Prometheus metrics, and simulates the startup delay through its readiness probe. |
| k6 | Creates repeatable HTTP traffic and records latency, errors, and dropped iterations. |
| Prometheus | Scrapes application counters, forecaster metrics, and Kubernetes state. |
| Python, NumPy, and FastAPI | Fit the live forecast and expose readiness, the prediction, and its timestamps. |
| KEDA and HPA | KEDA supplies the forecast as an external metric. HPA owns the replica count. |
| Metrics Server | Supplies the CPU measurements used by CPU HPA and hybrid scaling. |
| Grafana and Headlamp | Show telemetry over time and the current Kubernetes objects, respectively. |

### From a request to a ready pod

```mermaid
flowchart TD
    A[k6 sends traffic] --> B[Prometheus scrapes the application]
    B --> C[Forecaster estimates demand over the next 120 seconds]
    C --> D{Forecast and source scrape fresh?}
    D -->|Yes| E[KEDA supplies the forecast peak]
    D -->|No| F[External metric unavailable]
    E --> G[HPA evaluates the replica target]
    F --> G
    G --> H[Deployment starts or removes pods]
    H --> I[Pods pass readiness and receive traffic]
    I --> B
```

The default Linear Regression model fits a line to a 180-second window of recent observations on a 15-second grid. Each observation is a trailing one-minute request rate. The model predicts eight points covering the next 120 seconds, clips negative values to zero, and publishes the peak. It refreshes every ten seconds. Prometheus scrapes the workload and forecaster every five seconds.

For the default live lane, the calibrated capacity is 100 requests per second (RPS) per pod. The 20% headroom yields an effective target of **80 RPS per pod**. With an eligible peak forecast of 240 RPS, the nominal calculation is `ceil(240 / 80) = 3` pods. HPA uses an external `AverageValue` target and applies the configured 2–20 bounds, its own tolerance and rate limits, and a 300-second scale-down stabilization window. In hybrid mode HPA also evaluates CPU and uses the larger recommendation when both metrics are available.

The external query checks that the forecaster pod is ready, its scrape is healthy, and both the forecast and its source observation are at most 45 seconds old. An eligible zero is valid. An unavailable external metric blocks forecast-driven decisions, and a healthy CPU metric can still drive a scale-up in hybrid mode.

## Install and run locally

### Prerequisites

- Git and Python 3.11 or newer.
- Docker Desktop, or Docker Engine on Linux, running with enough resources for the five-node kind cluster. The local test setup used 10 Docker CPUs and about 8 GiB of Docker memory.
- kind v0.33.0 or newer for the repository's pinned node image, plus `kubectl` and Helm. Use a kubectl version compatible with the Kubernetes version in [the kind configuration](infra/kind/cluster.yaml).
- Network access for Python packages, charts, and container images on the first install.
- Optional [Headlamp](https://headlamp.dev/) for a graphical Kubernetes view. The demo runs k6 and the Go service in containers.

Start Docker, then run from a terminal:

```sh
git clone https://github.com/pradeep-git-dev/predictive-autoscaling.git
cd predictive-autoscaling
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'

pas init
pas up --lane lane-b
pas status --lane lane-b
```

On Windows PowerShell, create the environment with `py -3 -m venv .venv` and activate it with `.venv\Scripts\Activate.ps1`. Run the remaining `python` and `pas` commands from the repository root.

`pas init` creates or starts the local kind cluster and verifies KEDA and monitoring. The default kubectl context is `kind-pas`. The first `pas up` builds or loads the application and forecaster images, deploys the lane, and waits for two ready pods and an eligible idle forecast. Fresh Prometheus targets need time to accumulate observations. A healthy idle status shows `2/2/2` current/desired/ready and `HPA forecast available (ValidMetricFound)`.

### Watch and generate traffic

Open each monitoring command in its own terminal, with the environment activated:

```sh
pas dashboard --lane lane-b     # Grafana, localhost:3000 by default
pas prometheus                  # Prometheus, localhost:9090 by default
pas watch --lane lane-b         # Live CLI status
```

Open the URLs printed by the commands. Grafana's local sign-in details appear in its terminal. In Headlamp Desktop, select `kind-pas`, then **Workloads → Deployments → lane-b → demo-api**. Watch **Desired** and **Ready** separately.

Run the guided demo in another terminal:

```sh
pas demo live --lane lane-b
```

Press Enter at the prompt to start load, or add `--yes` for unattended operation. Watch Actual RPS, Predicted peak, and Replica changes. HPA requests new pods, and they begin serving after their readiness checks pass. When traffic falls, the demo waits for HPA to return to two ready pods. Allow about 10–12 minutes once the platform is warm.

```sh
pas reset --lane lane-b        # Stop active guided load and wait for baseline
pas down                       # Stop kind nodes and preserve local cluster data
```

Stop Grafana, Prometheus, and watch terminals with Ctrl+C. To resume the cluster, start Docker if needed and run `pas up --lane lane-b`. To rebuild images after changing the Go application or the forecaster, run `pas build` while the kind cluster is up and then redeploy.

### Grafana during the live ramp

![Grafana shows rising arrivals and a 415 RPS forecast while two of five desired pods are ready.](docs/media/grafana-live-demo.png)

In the same run, Headlamp showed all six replicas ready in the isolated fresh test cluster.

![Headlamp shows the lane-b deployment with six desired, ready, and available replicas.](docs/media/headlamp-live-demo.png)

## Workloads and scaling modes

A lane in [pas.yaml](pas.yaml) is a workload namespace. The chart, k6 target, Prometheus queries, forecasts, and HPAs are scoped to that namespace. The included `pas-isolation` lane uses different replica limits, capacity, and horizon. For example:

```sh
pas lane deploy pas-isolation
pas status --lane pas-isolation
```

| Strategy | Lane preset | Behavior |
| --- | --- | --- |
| Static | `static` | Pins the replica count. The benchmark pins it to the common starting minimum. |
| CPU HPA | `hpa-tuned` | Targets 50% CPU utilization relative to pod CPU requests. |
| Predictive-only | `linear-live-only` | Uses the forecast as the sole scaling metric. |
| Hybrid | `linear-live` | Evaluates both the forecast and CPU. |

For example, `pas lane deploy pas-isolation --scaler hpa-tuned` selects CPU HPA. When switching an existing lane between native HPA and KEDA, deploy it with `--scaler off` first. The guided demo accepts `--mode hybrid`.

Lane settings include `min_replicas`, `max_replicas`, `per_pod_rps`, `live_horizon_seconds`, and `scaler`. The horizon must be a multiple of the forecast step. A custom image set through `app_image.repository` and `app_image.tag` must be pullable by the cluster and implement the chart's port 8080, `/work`, `/healthz`, `/readyz`, and `/metrics` contract. Recalibrate capacity for a different application or machine.

## Reproduce the benchmarks

Run comparisons with other load generators idle. kind workers share the same Docker host resources.

```sh
pas capacity --lane pas-bench --steps 100 150 200 250 300 400 --step-seconds 60 --settle-seconds 10
pas benchmark --per-pod-rps 100 --peak-rps 280 --tail-seconds 70
```

Use `--profiles spike sustained --tail-seconds 450` to observe a longer cooldown, or `--repeats 2` for repeated trials. The report includes latency, failures, dropped iterations, replica-hours, scale timing, pod readiness delay, utilization, shortfall, excess capacity, and forecast errors. Benchmark runs create fresh namespaces, keep their measured data, and remove the workloads after collection.

### Measured local results

This matrix used two initial replicas, 100 RPS calibrated capacity per pod, a 280 RPS offered peak, and a 70-second observation tail. The 12 runs sent **281,548 HTTP requests** with zero errors and zero dropped iterations. Times below are client P95 in milliseconds.

| Profile | Static | CPU HPA | Predictive-only | Hybrid |
| --- | ---: | ---: | ---: | ---: |
| Gradual ramp | 847.54 | 283.99 | 82.52 | 168.62 |
| Sudden spike | 523.04 | 188.99 | 182.20 | 212.86 |
| Sustained traffic | 442.91 | 127.64 | 121.77 | 88.93 |

Predictive-only had lower ramp P95 than CPU HPA in both run orders. It also scaled later and used more replica-hours. None of the autoscaling strategies added ready capacity before the short spike ended. On 432 matched targets, LastValue had lower MAE and RMSE than Linear Regression (120.69 and 151.29 RPS versus 137.74 and 162.26 RPS). The forecast comparison uses observations available at each issue time and scores both models against the same future observations.

The [Phase 5 isolation check](reports/benchmarks/phase5-isolation/report.md) reproduced errors and drops even with the smaller workload running alone. The full-cooldown repeat was stopped before any arm completed.

See the [full matrix](reports/benchmarks/phase4-local/report.md), [ramp repeat](reports/benchmarks/phase4-repeat/report.md), and [capacity calibration](reports/capacity.json). These local trials show tradeoffs. They do not establish a generally superior strategy.

## Repository map

| Path | Contents |
| --- | --- |
| [app/](app/) | Go workload and unit tests |
| [src/pas/](src/pas/) | CLI, forecaster, models, scaling policy, and experiment tools |
| [charts/workload/](charts/workload/) | Workload, monitors, native HPA, and KEDA configuration |
| [infra/](infra/) | kind configuration and optional AKS Terraform |
| [k8s/monitoring/](k8s/monitoring/) | Platform chart values and Grafana dashboard definitions |
| [loadgen/](loadgen/) | k6 live, capacity, and historical replay scripts |
| [reports/](reports/) | Recorded benchmark and calibration results |
| [tests/](tests/) | Python regression tests |
| [docs/](docs/) | Architecture, operations, and research notes |

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Docker is unavailable | Start Docker and run `docker info`, then retry `pas init`. |
| kubectl context mismatch | Run `kubectl config use-context kind-pas` for the default configuration. |
| Fresh forecast is unavailable | Check `pas status --lane lane-b` and `kubectl -n lane-b logs deploy/demo-api-forecaster --tail=30`. New targets and restarted clusters may need several minutes to build usable history. |
| HPA forecast unavailable | Run `kubectl -n lane-b describe hpa keda-hpa-demo-api` and `kubectl -n keda logs deploy/keda-operator --tail=30`. Check forecast and source ages. |
| Grafana port is occupied | Use `pas dashboard --lane lane-b --port 3001`. |
| Replicas stay high after the load | Check `pas watch --lane lane-b` and wait through the 300-second stabilization window. |
| Pod probes and cluster requests time out | Check `docker ps` for another running kind cluster and review resource use with `docker stats`. Run only the demo cluster while comparing workloads. |
| A load job is already active | Let it finish, or use `pas reset --lane lane-b` for a guided job. |

## Development checks

```sh
python -m pytest
ruff check src tests
(cd app && go test ./...)    # Go toolchain version is specified in app/go.mod
helm lint charts/workload --set app.image.repository=pas/demo-api --set app.image.tag=local
git diff --check
```

## Limitations and future work

This is an experimental system. The live model sees only recent request rates and cannot anticipate an unannounced burst. The rate window smooths sharp changes, forecast peaks can overestimate demand, and warm-up can delay use of new pods. A namespace isolates telemetry and control, while kind workloads compete for host resources. The benchmarks use a synthetic application and a limited number of local trials. Useful follow-up work includes more repetitions on representative workloads, longer cooldown observations, and sizing capacity on the deployment hardware.
