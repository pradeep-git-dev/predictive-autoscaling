# Predictive Kubernetes Autoscaling

A predictive autoscaling system that monitors application traffic, forecasts future resource demand, and dynamically adjusts Kubernetes replicas using KEDA and the Kubernetes Horizontal Pod Autoscaler (HPA).

The project demonstrates an end-to-end autoscaling control loop using a containerized application, a Python forecasting service, Prometheus monitoring, KEDA, and Kubernetes.

## Overview

Traditional Kubernetes autoscaling commonly reacts to resource utilization, such as CPU usage. This project introduces a predictive scaling approach by using forecasted request demand as an additional scaling signal.

The system:

1. Generates application traffic using k6.
2. Collects application and infrastructure metrics.
3. Uses a forecasting service to estimate future request demand.
4. Exposes predicted request rate as a Prometheus metric.
5. Uses KEDA to connect Prometheus metrics to Kubernetes autoscaling.
6. Uses HPA to adjust the number of application replicas.

The live demo defaults to forecast-only scaling and also supports a hybrid mode with CPU-based fallback. The in-cluster Linear Regression forecaster uses a 180-second observation window and a 120-second forecast horizon.

## Guided local demo

With Docker running and kind, kubectl, and Helm installed, use an activated Python environment:

```sh
python -m pip install -e '.[dev]'
pas demo live --lane lane-b
```

In another terminal, run `pas dashboard --lane lane-b` for the Grafana URL and Headlamp navigation. The demo pauses before starting traffic, then displays actual RPS, forecast peaks, pod readiness, and HPA changes through scale-down. Use `--yes` for unattended execution or `--mode hybrid` for CPU fallback. See [DEMO.md](DEMO.md) for setup, the presentation script, and reset steps.

Phase 2 kind validation observed forecast-only scaling from two to six ready replicas, hybrid CPU fallback from six to nine during a forecast outage, and automatic scale-down to two after recovery. A proactive performance advantage over reactive scaling has yet to be established.

## Architecture

```text
                 Traffic Generator
                       |
                       | k6
                       v
                 Demo API
                       |
              Application Metrics
                       |
                       v
                  Prometheus
                       |
          +------------+------------+
          |                         |
          v                         v
    Infrastructure             Forecasting
       Metrics                   Service
          |                         |
          |                    Predicted RPS
          |                         |
          +------------+------------+
                       |
                       v
                      KEDA
                       |
                       v
              Kubernetes HPA
                       |
                       v
                Demo API Pods
                       |
             Replica Count Changes
```

## Technology Stack

| Component | Technology | Purpose |
|---|---|---|
| Application | Go | Demo API workload |
| Forecasting | Python | Predict future request demand |
| Forecasting model | Linear Regression for live traffic, seasonal naive and other models for replay | Generate request-rate predictions |
| Containerization | Docker | Package application components |
| Kubernetes | kind | Local Kubernetes cluster |
| Autoscaling | KEDA + HPA | Scale application replicas |
| Monitoring | Prometheus | Collect and query metrics |
| Visualization | Grafana | Display monitoring dashboards |
| Infrastructure metrics | cAdvisor, kube-state-metrics | Monitor containers and Kubernetes resources |
| Load testing | k6 | Generate and replay traffic |
| Cluster GUI | Headlamp | Inspect deployments, pods, and cluster resources |
| Deployment | Helm | Configure and deploy Kubernetes resources |

## How It Works

### 1. Traffic Generation

k6 sends HTTP requests to the demo API. The guided live workload ramps arrival rates directly. Historical replay uses trace windows for controlled experiments.

### 2. Metrics Collection

Prometheus collects metrics from the application and Kubernetes infrastructure.

The monitoring stack includes:

- Application request metrics
- Container CPU and resource metrics
- Kubernetes deployment and pod metrics
- Forecasting service metrics

### 3. Demand Forecasting

The Python forecasting service analyzes available request history and generates future request-rate predictions.

Live mode fits a linear regression to recent Prometheus observations. Replay supports a seasonal-naive baseline and additional forecasting models.

The service exposes its prediction through the Prometheus metric:

```promql
pas_predicted_rps{lane="lane-b",model="linear"}
```

The forecasting API also provides:

- `/healthz` — health check
- `/forecast` — forecast results

### 4. Predictive Autoscaling

KEDA monitors the Prometheus metric and makes it available to Kubernetes HPA as an external scaling metric.

The current configuration uses:

- Prometheus-based predicted request demand
- CPU utilization as an additional scaling signal in hybrid mode
- Minimum replicas: 2
- Maximum replicas: 20
- Live KEDA target: 80 RPS per replica after headroom
- Scale-down stabilization window: 300 seconds

### 5. Kubernetes Scaling

The Kubernetes HPA evaluates the available scaling metrics and adjusts the desired number of demo API replicas.

When demand increases, Kubernetes creates additional pods. When demand decreases, replicas can scale down according to the configured stabilization policy.

## Project Workflow

```text
1. Start the Kubernetes environment
             |
2. Deploy application and monitoring components
             |
3. Generate traffic using k6
             |
4. Collect metrics using Prometheus
             |
5. Forecast future request demand
             |
6. Expose predicted RPS to Prometheus
             |
7. KEDA reads the external metric
             |
8. HPA calculates the desired replica count
             |
9. Kubernetes scales the application
             |
10. Observe the results in Headlamp and Grafana
```

## Running the Smoke Test

Activate the Python virtual environment from the project root:

```bash
source .venv/bin/activate
```

Run the end-to-end smoke test:

```bash
pas smoke
```

The smoke test exercises the autoscaling workflow and verifies that the major components are connected.

It checks:

- k6 traffic replay
- Kubernetes metrics-server
- HPA external metrics
- KEDA ScaledObject readiness
- Application request metrics
- k6 metrics
- kube-state-metrics
- cAdvisor container metrics
- Forecasting service metrics
- Application replica scaling

A successful run ends with:

```text
all checks passed: the control loop is wired up end to end
```

## Monitoring and Visualization

### Prometheus

Open:

http://localhost:9091

Example query:

```promql
max(pas_predicted_rps{lane="lane-b",model="linear"})
```

This query displays the predicted request rate for the application lane.

### Grafana

Open:

http://localhost:3000

Use Grafana dashboards to inspect application and infrastructure metrics.

**Note:** Select the `lane-a` namespace in dashboards that provide a namespace filter.

### Headlamp

Headlamp provides a graphical view of Kubernetes resources.

Use it to inspect:

- Deployments
- Pods
- Replica counts
- Pod readiness
- Kubernetes nodes
- KEDA resources

For autoscaling demonstrations, inspect:

`Workloads → Deployments → lane-a → demo-api`

The Pods view shows the individual application instances, while the Deployment view shows desired, ready, up-to-date, and available replicas.

## Demonstration Results

During a successful smoke-test run, the system demonstrated:

| Verification | Result |
|---|---|
| k6 traffic replay | Passed |
| Metrics-server CPU metrics | Passed |
| KEDA ScaledObject | Ready |
| HPA external metric | Available |
| Application request metrics | Available |
| Prometheus forecast metric | Available |
| Kubernetes replica scaling | Passed |

A verified deployment snapshot showed:

| Deployment metric | Value |
|---|---:|
| Desired replicas | 11 |
| Ready replicas | 11 |
| Up-to-date replicas | 11 |
| Available replicas | 11 |

The HPA reported scale-up events from 4 to 8 and then 11 replicas in a successful test run.

This confirms that the Kubernetes autoscaling control loop operated successfully. The configured HPA uses both the Prometheus external metric and CPU utilization, so the observed scaling should not be attributed exclusively to forecasting.

## Key Features

- Predictive request-demand estimation
- Prometheus-based metric collection
- Hybrid predictive and CPU-based autoscaling
- KEDA integration with Kubernetes HPA
- Automated traffic generation using k6
- Kubernetes workload monitoring
- Grafana dashboards for metric visualization
- Headlamp GUI for inspecting cluster resources
- Automated end-to-end smoke testing

## Current Limitations

- The live model uses linear regression, which can lag abrupt ramps or overpredict as a burst levels off.
- The environment is designed for local Kubernetes experimentation using kind.
- Scaling decisions depend on the configured metrics, thresholds, and HPA policies.
- Operational validation covers a local kind cluster and controlled traffic patterns.

## Future Improvements

- Evaluate advanced time-series forecasting models.
- Compare reactive and predictive autoscaling performance.
- Measure scaling response time and resource utilization.
- Evaluate prediction accuracy using forecasting metrics.
- Test the system under different workload patterns.
- Improve forecast-aware scaling policies.
- Extend deployment to a cloud Kubernetes environment.

## Conclusion

This project demonstrates how predictive workload estimation can complement traditional reactive Kubernetes autoscaling.

By integrating a forecasting service, Prometheus, KEDA, and Kubernetes HPA, the system connects workload prediction with real infrastructure scaling decisions and provides observable evidence of the complete control loop.
