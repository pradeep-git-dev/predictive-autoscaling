# PAS live benchmark

All arms start at the same ready minimum and require usable idle forecast history. Static stays at that count. Strategy order rotates between profiles and repetitions. Measurements cover load and the configured observation tail, which may end before the full scale-down window. Latency and error metrics come from k6. Replica-hours use running replicas. Shortfall and excess compare ready replicas with offered traffic divided by measured per-pod capacity, with the configured minimum as a floor. Scale time is measured from arrival start, and the capacity column is relative to first offered demand above the starting capacity. Desired replicas are sampled every five seconds. Pod ready P95 uses creation and Kubernetes Ready timestamps. CPU is a fraction of workload requests and memory is total working set in MiB.

Forecast scores compare both models on shared target timestamps, using only past observations on the live sample grid. Nominal horizon is measured from the last input evaluation. Per-horizon scores are in forecast-scores.csv.

## Configuration

| profile | initial_ready | max_replicas | work_units | startup_delay_seconds | per_pod_rps | target_rps | headroom | horizon_seconds | peak_rps | load_seconds | tail_seconds | app_image | k6_image |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | 2 | 6 | 20 | 30 | 100.0 | 80.0 | 0.2 | 120 | 280.0 | 155 | 70 | pas/demo-api:9cd6f1b | grafana/k6:2.2.0 |
| spike | 2 | 6 | 20 | 30 | 100.0 | 80.0 | 0.2 | 120 | 280.0 | 97 | 70 | pas/demo-api:9cd6f1b | grafana/k6:2.2.0 |
| sustained | 2 | 6 | 20 | 30 | 100.0 | 80.0 | 0.2 | 120 | 280.0 | 145 | 70 | pas/demo-api:9cd6f1b | grafana/k6:2.2.0 |

## Service and scaling measurements

| profile | strategy | rep | status | requests | p95_ms | p99_ms | error_rate | dropped_iterations | peak_ready | first_scale_s | scale_vs_capacity_s | pod_ready_p95_s | replica_hours | shortfall_replica_seconds | excess_replica_seconds | cpu_request_fraction | memory_working_set_mib |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | static | 1 | ok | 27874 | 847.5442 | 1160.7785 | 0 | 0 | 2 | — | — | — | 0.125 | 80.0 | 0.0 | 0.4478 | 20.583 |
| ramp | reactive | 1 | ok | 27874 | 283.991 | 422.5103 | 0 | 0 | 4 | 70.557 | 12.557 | 31.0 | 0.2022 | 49.0 | 180.0 | 0.2703 | 26.4833 |
| ramp | predictive | 1 | ok | 27874 | 82.5241 | 158.3734 | 0 | 0 | 6 | 106.0732 | 48.0732 | 31.0 | 0.2394 | 79.0 | 289.0 | 0.313 | 28.5894 |
| ramp | hybrid | 1 | ok | 27874 | 168.6157 | 250.2601 | 0 | 0 | 6 | 75.6749 | 17.6749 | 31.0 | 0.2525 | 49.0 | 304.0 | 0.234 | 30.8654 |
| spike | reactive | 1 | ok | 7989 | 188.9906 | 277.5133 | 0 | 0 | 4 | 60.4258 | 44.4258 | 31.0 | 0.1517 | 26.0 | 152.0 | 0.1352 | 23.7035 |
| spike | predictive | 1 | ok | 7989 | 182.1998 | 244.3545 | 0 | 0 | 3 | 91.1261 | 75.1261 | 30.0 | 0.1136 | 26.0 | 45.0 | 0.166 | 20.7655 |
| spike | hybrid | 1 | ok | 7989 | 212.8618 | 280.0833 | 0 | 0 | 4 | 45.2429 | 29.2429 | 31.0 | 0.16 | 26.0 | 182.0 | 0.1086 | 26.3796 |
| spike | static | 1 | ok | 7989 | 523.0394 | 596.7573 | 0 | 0 | 2 | — | — | — | 0.0928 | 26.0 | 0.0 | 0.174 | 16.9081 |
| sustained | predictive | 1 | ok | 34524 | 121.7731 | 228.6514 | 0 | 0 | 6 | 75.6555 | 56.6555 | 30.0 | 0.2525 | 88.0 | 326.0 | 0.3103 | 27.4074 |
| sustained | hybrid | 1 | ok | 34524 | 88.9321 | 149.8824 | 0 | 0 | 6 | 45.2061 | 26.2061 | 31.0 | 0.2692 | 57.0 | 357.0 | 0.2504 | 30.3629 |
| sustained | static | 1 | ok | 34524 | 442.907 | 540.3027 | 0 | 0 | 2 | — | — | — | 0.1194 | 119.0 | 0.0 | 0.546 | 15.7987 |
| sustained | reactive | 1 | ok | 34524 | 127.6437 | 229.4713 | 0 | 0 | 5 | 50.1985 | 31.1985 | 30.9 | 0.2308 | 62.0 | 254.0 | 0.2766 | 27.5327 |

## Forecast accuracy (RPS)

| profile | strategy | rep | status | forecast_pairs | linear_mae | linear_rmse | last_value_mae | last_value_rmse |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | static | 1 | ok | 44 | 148.6382 | 169.8544 | 133.8016 | 160.4261 |
| ramp | reactive | 1 | ok | 44 | 146.841 | 167.9447 | 132.1278 | 158.7044 |
| ramp | predictive | 1 | ok | 52 | 144.2455 | 166.6481 | 128.0703 | 155.4092 |
| ramp | hybrid | 1 | ok | 44 | 153.0485 | 175.081 | 135.72 | 162.6003 |
| spike | reactive | 1 | ok | 15 | 76.1273 | 86.2755 | 66.8863 | 79.7676 |
| spike | predictive | 1 | ok | 21 | 73.9907 | 84.3809 | 68.4045 | 80.1578 |
| spike | hybrid | 1 | ok | 21 | 74.6962 | 85.5487 | 69.0401 | 81.0655 |
| spike | static | 1 | ok | 15 | 72.9071 | 82.2818 | 64.4758 | 75.9815 |
| sustained | predictive | 1 | ok | 44 | 159.8676 | 184.2358 | 136.0917 | 169.4882 |
| sustained | hybrid | 1 | ok | 44 | 158.2863 | 182.2262 | 135.1303 | 167.6869 |
| sustained | static | 1 | ok | 44 | 150.9705 | 176.4489 | 128.7548 | 164.756 |
| sustained | reactive | 1 | ok | 44 | 142.4379 | 167.1714 | 121.5784 | 156.4967 |

## Median results and differences from reactive HPA

| profile | strategy | p95_ms | p99_ms | replica_hours | shortfall_replica_seconds | runs | p95_ms_vs_reactive | p99_ms_vs_reactive | replica_hours_vs_reactive | shortfall_replica_seconds_vs_reactive |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ramp | hybrid | 168.6157 | 250.2601 | 0.2525 | 49.0 | 1 | -115.3753 | -172.2502 | 0.0503 | 0.0 |
| ramp | predictive | 82.5241 | 158.3734 | 0.2394 | 79.0 | 1 | -201.4669 | -264.1369 | 0.0372 | 30.0 |
| ramp | reactive | 283.991 | 422.5103 | 0.2022 | 49.0 | 1 | 0.0 | 0.0 | 0.0 | 0.0 |
| ramp | static | 847.5442 | 1160.7785 | 0.125 | 80.0 | 1 | 563.5532 | 738.2682 | -0.0772 | 31.0 |
| spike | hybrid | 212.8618 | 280.0833 | 0.16 | 26.0 | 1 | 23.8712 | 2.57 | 0.0083 | 0.0 |
| spike | predictive | 182.1998 | 244.3545 | 0.1136 | 26.0 | 1 | -6.7908 | -33.1588 | -0.0381 | 0.0 |
| spike | reactive | 188.9906 | 277.5133 | 0.1517 | 26.0 | 1 | 0.0 | 0.0 | 0.0 | 0.0 |
| spike | static | 523.0394 | 596.7573 | 0.0928 | 26.0 | 1 | 334.0488 | 319.244 | -0.0589 | 0.0 |
| sustained | hybrid | 88.9321 | 149.8824 | 0.2692 | 57.0 | 1 | -38.7115 | -79.5888 | 0.0383 | -5.0 |
| sustained | predictive | 121.7731 | 228.6514 | 0.2525 | 88.0 | 1 | -5.8705 | -0.8198 | 0.0217 | 26.0 |
| sustained | reactive | 127.6437 | 229.4713 | 0.2308 | 62.0 | 1 | 0.0 | 0.0 | 0.0 | 0.0 |
| sustained | static | 442.907 | 540.3027 | 0.1194 | 119.0 | 1 | 315.2633 | 310.8314 | -0.1114 | 57.0 |

The run CSV includes complete settings, statuses and errors. Runs above 0.1% dropped iterations are omitted from aggregate comparisons. Single runs are descriptive, and this report makes no superiority claim.
