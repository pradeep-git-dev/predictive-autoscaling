# PAS live benchmark

All arms start at the same ready minimum and require usable idle forecast history. Static stays at that count. Strategy order rotates between profiles and repetitions. Measurements cover load and the configured observation tail, which may end before the full scale-down window. Latency and error metrics come from k6. Replica-hours use running replicas. Shortfall and excess compare ready replicas with offered traffic divided by measured per-pod capacity, with the configured minimum as a floor. Scale time is measured from arrival start, and the capacity column is relative to first offered demand above the starting capacity. Desired replicas are sampled every five seconds. Pod ready P95 uses creation and Kubernetes Ready timestamps. CPU is a fraction of workload requests and memory is total working set in MiB.

Forecast scores compare both models on shared target timestamps, using only past observations on the live sample grid. Nominal horizon is measured from the last input evaluation. Per-horizon scores are in forecast-scores.csv.

## Configuration

| profile | initial_ready | max_replicas | work_units | startup_delay_seconds | per_pod_rps | target_rps | headroom | horizon_seconds | peak_rps | load_seconds | tail_seconds | app_image | k6_image |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | 2 | 6 | 20 | 30 | 100.0 | 80.0 | 0.2 | 120 | 280.0 | 155 | 70 | pas/demo-api:9cd6f1b | grafana/k6:2.2.0 |

## Service and scaling measurements

| profile | strategy | rep | status | requests | p95_ms | p99_ms | error_rate | dropped_iterations | peak_ready | first_scale_s | scale_vs_capacity_s | pod_ready_p95_s | replica_hours | shortfall_replica_seconds | excess_replica_seconds | cpu_request_fraction | memory_working_set_mib |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | predictive | 1 | ok | 27874 | 144.6307 | 204.613 | 0 | 0 | 6 | 106.0682 | 48.0682 | 30.0 | 0.2394 | 79.0 | 289.0 | 0.3062 | 26.8385 |
| ramp | reactive | 1 | ok | 27874 | 360.324 | 555.4169 | 0 | 0 | 4 | 65.5643 | 7.5643 | 31.0 | 0.205 | 38.0 | 185.0 | 0.277 | 28.1624 |

## Forecast accuracy (RPS)

| profile | strategy | rep | status | forecast_pairs | linear_mae | linear_rmse | last_value_mae | last_value_rmse |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | predictive | 1 | ok | 52 | 144.6041 | 167.5365 | 128.8332 | 156.4726 |
| ramp | reactive | 1 | ok | 44 | 148.5665 | 169.813 | 133.7769 | 160.1729 |

## Median results and differences from reactive HPA

| profile | strategy | p95_ms | p99_ms | replica_hours | shortfall_replica_seconds | runs | p95_ms_vs_reactive | p99_ms_vs_reactive | replica_hours_vs_reactive | shortfall_replica_seconds_vs_reactive |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | predictive | 144.6307 | 204.613 | 0.2394 | 79.0 | 1 | -215.6933 | -350.8039 | 0.0344 | 41.0 |
| ramp | reactive | 360.324 | 555.4169 | 0.205 | 38.0 | 1 | 0.0 | 0.0 | 0.0 | 0.0 |

The run CSV includes complete settings, statuses and errors. Runs above 0.1% dropped iterations are omitted from aggregate comparisons. Single runs are descriptive, and this report makes no superiority claim.
