# Workload isolation and load-generator drops

The tests ran in a fresh kind cluster on one Docker host. For the control, `pas-isolation`
started at one ready pod and used a 175-second profile with a 145 RPS peak. It used the same
profile after returning to baseline, this time beginning alongside the default 300-second
lane-b demo. The two overlapping k6 jobs began within one second. The workloads used
separate namespaces and application pools and shared the load generator worker and host.

| Trial | Ready pods | Requests | Error rate | Dropped iterations | P95 | P99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| pas-isolation alone | 1 → 5 → 1 | 13,336 | 6.87% | 488 | 4,987 ms | 5,001 ms |
| pas-isolation overlapping | 1 → 5 → 1 | 13,500 | 0.67% | 324 | 3,676 ms | 4,658 ms |
| lane-b overlapping | 2 → 6 → 2 | 29,400 | 0.00% | 0 | 6.83 ms | 31.67 ms |

Both HPA decisions used their own forecast series. The effective target was 48 RPS per
pod in pas-isolation and 80 RPS per pod in lane-b. Both controllers returned their workload
to its original baseline.

k6 logged HTTP request timeouts in both pas-isolation trials. In the solo trial it
explicitly logged that it had reached 500 active virtual users. In the overlapping trial,
the highest logged allocation was 373. The logs for that trial do not establish why
every iteration was dropped. Dropped iterations are scheduled arrivals that the generator
could not start. They are counted separately from errors after an HTTP request starts.

The one-pod baseline was asked to handle up to 145 RPS while replacement capacity was
warming. The earlier single-pod calibration passed at 100 RPS and failed at 150 RPS.
Prometheus observed peak CPU throttling above 96% of workload CPU quota periods in both
pas-isolation trials. Timeouts and drops reproduced with the workload alone. The smaller
error and drop counts during overlap do not support attributing those failures to
concurrency. These are one solo and one overlapping run on a shared host.

See [runs.csv](runs.csv) for the k6 and Prometheus measurements. Use a higher starting
replica count or a lower offered peak when demonstrating isolation without intentional
overload. Benchmark each workload separately when comparing scaling policies.
