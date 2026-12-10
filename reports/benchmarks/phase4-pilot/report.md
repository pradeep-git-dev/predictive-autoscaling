# PAS live benchmark

All arms start at the same ready minimum. Static stays at that count. Strategy order rotates between profiles and repetitions. Measurements cover load and the configured observation tail, which may end before the full scale-down window. Latency and error metrics come from k6. Replica-hours use running replicas. Shortfall and excess compare ready replicas with offered traffic divided by measured per-pod capacity, with the configured minimum as a floor. Scale time is measured from arrival start, and the capacity column is relative to first offered demand above the starting capacity. Desired replicas are sampled every five seconds. Pod ready P95 uses creation and Kubernetes Ready timestamps. CPU is a fraction of workload requests and memory is total working set in MiB.

Forecast scores compare both models on shared target timestamps, using only past observations on the live sample grid. Nominal horizon is measured from the last input evaluation. Per-horizon scores are in forecast-scores.csv.

## Configuration

| profile | initial_ready | max_replicas | work_units | startup_delay_seconds | per_pod_rps | target_rps | headroom | horizon_seconds | peak_rps | load_seconds | tail_seconds | app_image | k6_image |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | 2.0 | 6.0 | 20.0 | 30.0 | 100.0 | 80.0 | 0.2 | 120.0 | 280.0 | 155.0 | 70.0 | pas/demo-api:9cd6f1b | grafana/k6:2.2.0 |
| ramp | — | — | — | — | — | — | — | — | — | — | — | — | — |
| spike | — | — | — | — | — | — | — | — | — | — | — | — | — |
| sustained | — | — | — | — | — | — | — | — | — | — | — | — | — |

## Service and scaling measurements

| profile | strategy | rep | status | requests | p95_ms | p99_ms | error_rate | dropped_iterations | peak_ready | first_scale_s | scale_vs_capacity_s | pod_ready_p95_s | replica_hours | shortfall_replica_seconds | excess_replica_seconds | cpu_request_fraction | memory_working_set_mib |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | static | 1 | incomplete | 27829.0 | 2406.3207 | 3358.4376 | 0.0001 | 45.0 | 2.0 | — | — | — | 0.125 | 100.0 | 0.0 | 0.4501 | 17.7384 |
| ramp | reactive | 1 | interrupted | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| ramp | predictive | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| ramp | hybrid | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| spike | reactive | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| spike | predictive | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| spike | hybrid | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| spike | static | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| sustained | predictive | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| sustained | hybrid | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| sustained | static | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |
| sustained | reactive | 1 | pending | — | — | — | — | — | — | — | — | — | — | — | — | — | — |

## Forecast accuracy (RPS)

| profile | strategy | rep | status | forecast_pairs | linear_mae | linear_rmse | last_value_mae | last_value_rmse |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | static | 1 | incomplete | 0.0 | — | — | — | — |
| ramp | reactive | 1 | interrupted | — | — | — | — | — |
| ramp | predictive | 1 | pending | — | — | — | — | — |
| ramp | hybrid | 1 | pending | — | — | — | — | — |
| spike | reactive | 1 | pending | — | — | — | — | — |
| spike | predictive | 1 | pending | — | — | — | — | — |
| spike | hybrid | 1 | pending | — | — | — | — | — |
| spike | static | 1 | pending | — | — | — | — | — |
| sustained | predictive | 1 | pending | — | — | — | — | — |
| sustained | hybrid | 1 | pending | — | — | — | — | — |
| sustained | static | 1 | pending | — | — | — | — | — |
| sustained | reactive | 1 | pending | — | — | — | — | — |

The run CSV includes complete settings, statuses and errors. Single runs are descriptive, and this report makes no superiority claim.
