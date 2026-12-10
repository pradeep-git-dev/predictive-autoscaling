"""Compare the existing live scalers on equivalent staged arrival profiles."""

from __future__ import annotations

import math
import re
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

from pas import infra
from pas.config import Config, ConfigError
from pas.experiments import live
from pas.experiments.export import QUERIES
from pas.experiments.lanes import APP, RELEASE, deploy_lane, lane_values
from pas.experiments.loadgen import parse_summary, start_k6
from pas.experiments.measure import _breakdown
from pas.io import write_text
from pas.kube import CommandError, job_logs, kubectl_json, port_forward, run, wait_ready_replicas
from pas.models.linear import LinearTrend
from pas.models.naive import LastValue
from pas.prometheus import Prometheus, PrometheusError

STRATEGIES = {
    "static": "static", "reactive": "hpa-tuned",
    "predictive": "linear-live-only", "hybrid": "linear-live",
}
PROFILES = ("ramp", "spike", "sustained")
INTERVAL = 5
START = re.compile(r"PAS_START ([\d.]+)")


@dataclass(frozen=True)
class Traffic:
    stages: tuple[tuple[int, float], ...]
    start_rps: float = 10

    @property
    def seconds(self) -> int:
        return sum(duration for duration, _ in self.stages)

    def rates_at(self, seconds: np.ndarray) -> np.ndarray:
        times = np.cumsum([0, *(duration for duration, _ in self.stages)])
        return np.interp(seconds, times, [self.start_rps, *(rate for _, rate in self.stages)],
                         right=0)

    def env(self, lane: str) -> dict[str, str]:
        return {
            "TARGET": f"http://{APP}.{lane}.svc",
            "RATES": ",".join(f"{r:g}" for r in [self.start_rps, *(r for _, r in self.stages)]),
            "STAGE_DURATIONS": ",".join(str(d) for d, _ in self.stages),
        }


def traffic_profile(profile: str, peak: float) -> Traffic:
    return Traffic({
        "ramp": ((15, 10), (60, peak), (55, peak), (25, 10)),
        "spike": ((15, 10), (1, peak), (25, peak), (1, 10), (55, 10)),
        "sustained": ((15, 10), (5, peak), (115, peak), (10, 10)),
    }[profile])


def forecast_pairs(observed: pd.Series, history_points: int, horizon_points: int,
                   step: int, start: float, end: float, delay: int = 5) -> pd.DataFrame:
    """Replay the live model grid with past-only inputs and exact target labels."""
    if not observed.empty:
        observed = observed.asfreq(f"{step}s")
    models = (LinearTrend(), LastValue())
    rows = []
    for i in range(history_points - 1, len(observed) - 1):
        source = observed.index[i]
        issued = source + pd.Timedelta(seconds=delay)
        if not start <= issued.timestamp() < end:
            continue
        history = observed.iloc[i - history_points + 1:i + 1]
        try:
            predictions = [model.predict(history, horizon_points) for model in models]
        except ValueError:
            continue
        for offset, (linear, last) in enumerate(zip(*predictions, strict=True), 1):
            target = source + pd.Timedelta(seconds=step * offset)
            actual = observed.get(target, np.nan)
            if issued < target and target.timestamp() <= end and math.isfinite(actual):
                rows.append((issued, target, offset * step, actual, linear, last))
    return pd.DataFrame(rows, columns=["issued_at", "target_at", "horizon_s", "actual_rps",
                                       "linear_rps", "last_value_rps"])


def accuracy(pairs: pd.DataFrame) -> dict:
    result = {"forecast_pairs": len(pairs)}
    if not pairs.empty:
        for model in ("linear", "last_value"):
            error = pairs[f"{model}_rps"] - pairs["actual_rps"]
            result.update({f"{model}_mae": error.abs().mean(),
                           f"{model}_rmse": np.sqrt((error ** 2).mean())})
    return result


def sample_lane(lane: str, seen: dict) -> dict:
    items = kubectl_json("-n", lane, "get", "deployment,pods,jobs", live.KUBE_TIMEOUT)["items"]
    when = time.time()
    dep = next(item for item in items if item["kind"] == "Deployment"
               and item["metadata"]["name"] == APP)
    for item in items:
        metadata = item["metadata"]
        if (item["kind"] == "Pod" and metadata.get("labels", {}).get(
                "app.kubernetes.io/name") == APP
                and any(c["type"] == "Ready" and c["status"] == "True"
                        for c in item.get("status", {}).get("conditions", []))):
            seen.setdefault(metadata["uid"], (metadata["creationTimestamp"], _breakdown(item)))
    return {
        "time": when, "desired": dep["spec"]["replicas"],
        "ready": dep.get("status", {}).get("readyReplicas", 0),
        "current": dep.get("status", {}).get("replicas", 0),
        "jobs": {i["metadata"]["name"]: i.get("status", {}) for i in items if i["kind"] == "Job"},
    }


def monitor(lane: str, job: str, traffic: Traffic, tail: int,
            samples: list[dict], pods: dict, log_path: Path) -> tuple[float, dict]:
    limit = time.monotonic() + traffic.seconds + tail + 180
    start = None
    summary = None
    while time.monotonic() < limit:
        sample = sample_lane(lane, pods)
        status = sample.pop("jobs").get(job, {})
        samples.append(sample)
        if start is None and (status.get("succeeded") or status.get("failed")):
            log = job_logs(lane, job)
            write_text(log_path, log)
            marker = START.search(log)
            summary = parse_summary(log)
            if (not status.get("succeeded") or not marker or not summary
                    or not summary.get("requests")):
                raise CommandError(f"k6 job {lane}/{job} did not emit usable measurements")
            start = float(marker[1])
        if start is not None and sample["time"] >= start + traffic.seconds + tail:
            return start, summary
        time.sleep(INTERVAL)
    raise CommandError(f"timed out collecting benchmark job {lane}/{job}")


def capacity_metrics(samples: pd.DataFrame, start: float, end: float, traffic: Traffic,
                     baseline: int, capacity: float) -> dict:
    points = samples.sort_values("time").drop_duplicates("time").set_index("time")
    grid = start + np.arange(math.ceil(end - start))
    carried = points.reindex(points.index.union(grid)).ffill().loc[grid]
    if carried[["current", "ready"]].isna().any().any():
        raise CommandError("missing initial replica observation")
    if np.diff(points.index).max(initial=0) > INTERVAL * 3:
        raise CommandError("gap in replica observations exceeds 15 seconds")
    needed = np.maximum(baseline, np.ceil(traffic.rates_at(grid - start) / capacity))
    gap = carried["ready"].to_numpy() - needed
    decisions = points[(points.index >= start) & (points.index < end)]
    first = decisions[decisions["desired"] > baseline].index.min()
    crossing = np.flatnonzero(needed > baseline)
    weights = np.minimum(1, end - grid)
    return {
        "peak_desired": int(carried["desired"].max()), "peak_ready": int(carried["ready"].max()),
        "replica_hours": np.dot(carried["current"], weights) / 3600,
        "shortfall_replica_seconds": np.dot(np.maximum(-gap, 0), weights),
        "excess_replica_seconds": np.dot(np.maximum(gap, 0), weights),
        "first_scale_s": first - start if math.isfinite(first) else None,
        "scale_vs_capacity_s": (first - start - int(crossing[0])
                                if len(crossing) and math.isfinite(first) else None),
    }


def wait_start(cfg: Config, lane: str, strategy: str, minimum: int,
               history: int, step: int) -> None:
    wait_ready_replicas(lane, APP, minimum, timeout_s=180)
    predictive = strategy in {"predictive", "hybrid"}
    name = f"keda-hpa-{APP}" if predictive else APP
    with port_forward(cfg.cluster.prometheus_service, 9090) as url:
        prom = Prometheus(url, timeout=5)
        deadline = time.monotonic() + 210
        required = max(3, (history // step + 1) // 2)
        print(f"{lane} waiting for {required} usable idle observations", flush=True)
        while time.monotonic() < deadline:
            hpa = kubectl_json("-n", lane, "get", "hpa", name, live.KUBE_TIMEOUT).get("status", {})
            sample = live.snapshot(prom, lane)
            source = math.floor((time.time() - 5) / step) * step
            observed = prom.query_range_single(QUERIES["offered_rps"].format(ns=lane),
                                               source - history + step, source, step).dropna()
            idle_history = (len(observed) >= required and observed.eq(0).all()
                            and observed.index[-1] == pd.Timestamp(source, unit="s"))
            if (sample.current == sample.ready == sample.desired == minimum
                    and sample.actual == 0 and idle_history
                    and (strategy == "static" or hpa.get("currentMetrics"))
                    and (not predictive or live.ready_baseline(sample))):
                return
            time.sleep(INTERVAL)
    raise CommandError(f"{lane} did not reach the idle baseline with the configured metrics")


def collect_prometheus(cfg: Config, lane: str, start: float, end: float,
                       history: int, step: int) -> tuple[pd.Series, dict]:
    with port_forward(cfg.cluster.prometheus_service, 9090) as url:
        prom = Prometheus(url)
        grid_start = math.floor(start / step) * step - history
        observed = prom.query_range_single(QUERIES["offered_rps"].format(ns=lane),
                                           grid_start, end, step)
        observed = observed.reindex(pd.date_range(pd.Timestamp(grid_start, unit="s"),
                                                  pd.Timestamp(end, unit="s"), freq=f"{step}s"))
        metrics = {}
        metric_queries = {
            "cpu_request_fraction": QUERIES["cpu_utilisation"].format(ns=lane),
            "memory_working_set_mib": (
                f'sum(container_memory_working_set_bytes{{namespace="{lane}",'
                'container="demo-api"}) / 1048576'),
        }
        for field, query in metric_queries.items():
            series = prom.query_range_single(query, start, end, INTERVAL).dropna()
            metrics[field] = series.mean() if not series.empty else None
            metrics[f"{field}_samples"] = len(series)
    return observed, metrics


def one_run(cfg: Config, lane: str, strategy: str, profile: str, peak: float, tail: int,
            path: Path, row: dict) -> pd.DataFrame:
    workload = cfg.lanes[lane]
    minimum = workload.get("min_replicas", cfg.capacity.min_replicas)
    capacity = workload["per_pod_rps"]
    preset = STRATEGIES[strategy]
    values = lane_values(cfg, lane, preset, static_replicas=minimum)
    scrape = cfg.scaler("linear-live")["scrape_interval"]
    forecast = lane_values(cfg, lane, "linear-live")["forecaster"]
    step = forecast["liveStepSeconds"]
    history = forecast["liveHistorySeconds"]
    horizon = forecast["liveHorizonSeconds"]
    traffic = traffic_profile(profile, peak)
    row.update(lane=lane, strategy=strategy, profile=profile, initial_ready=minimum,
               peak_rps=peak, per_pod_rps=capacity, max_replicas=values["scaler"]["maxReplicas"],
               work_units=values["app"]["workUnits"], load_seconds=traffic.seconds,
               tail_seconds=tail, startup_delay_seconds=values["app"]["startupDelaySeconds"],
               horizon_seconds=horizon, headroom=cfg.forecast.headroom,
               target_rps=values["scaler"]["thresholdRps"],
               cpu_target_percent=(values["scaler"]["cpuTargetPercent"]
                                   if strategy in {"reactive", "hybrid"} else None),
               app_image=values["app"]["image"]["repository"] + ":" + values["app"]["image"]["tag"],
               k6_image=cfg.cluster.k6_image, stages=str(traffic.stages))
    print(f"{strategy}/{profile} on {lane}", flush=True)
    # Fail before cleanup if the supposedly fresh namespace already exists.
    run(["kubectl", "create", "namespace", lane])
    job = None
    finished = False
    samples = []
    pods = {}
    try:
        deploy_lane(cfg, lane, preset, static_replicas=minimum, service_monitor_interval=scrape)
        wait_start(cfg, lane, strategy, minimum, history, step)
        initial = sample_lane(lane, pods)
        initial.pop("jobs")
        samples.append(initial)
        job = start_k6(cfg, namespace=lane, run_id=lane, script="live.js", env=traffic.env(lane))
        start, summary = monitor(lane, job, traffic, tail, samples, pods, path / f"{lane}.k6.log")
        finished = True
        end = start + traffic.seconds + tail
        for field, timestamp in (("started_at", start), ("load_end", start + traffic.seconds),
                                 ("measurement_end", end)):
            row[field] = pd.Timestamp(timestamp, unit="s", tz="UTC").isoformat()
        readiness = [entry["create_to_ready_s"] for created, entry in pods.values()
                     if start <= pd.Timestamp(created).timestamp() < end
                     and entry["create_to_ready_s"] is not None]
        row.update(summary)
        row.update(capacity_metrics(pd.DataFrame(samples), start, end, traffic, minimum, capacity))
        row["pod_ready_p95_s"] = np.percentile(readiness, 95) if readiness else None
        row["pods_timed"] = len(readiness)
        observed, resources = collect_prometheus(cfg, lane, start, end, history, step)
        row.update(resources)
        pairs = forecast_pairs(observed, history // step, horizon // step, step,
                               start, start + traffic.seconds)
        row.update(accuracy(pairs))
        required = ("p95_ms", "p99_ms", "error_rate", "cpu_request_fraction",
                    "memory_working_set_mib")
        if not all(row.get(key) is not None for key in required) or pairs.empty:
            row["status"] = "incomplete"
        elif row["dropped_iterations"] > 0.001 * (row["requests"] + row["dropped_iterations"]):
            row["status"] = "load-generator-drops"
        else:
            row["status"] = "ok"
        return pairs.assign(lane=lane, strategy=strategy, profile=profile)
    finally:
        pd.DataFrame(samples).to_csv(path / f"{lane}.replicas.csv", index=False)
        if job and not finished:
            run(["kubectl", "-n", lane, "delete", f"job/{job}", "--ignore-not-found"], check=False)
        run(["helm", "uninstall", RELEASE, "-n", lane, "--ignore-not-found",
             "--cascade", "foreground", "--wait",
             "--timeout", "90s"])


def write_reports(out: Path, rows: list[dict], forecasts: list[pd.DataFrame]) -> None:
    frame = pd.DataFrame(rows)
    frame.to_csv(out / "runs.csv", index=False)
    if forecasts:
        pairs = pd.concat(forecasts, ignore_index=True)
        pairs.to_csv(out / "forecast-pairs.csv", index=False)
        scores = pd.DataFrame([
            {"profile": profile, "strategy": strategy, "horizon_s": horizon, **accuracy(group)}
            for (profile, strategy, horizon), group in
            pairs.groupby(["profile", "strategy", "horizon_s"])
        ])
        scores.to_csv(out / "forecast-scores.csv", index=False)
    columns = ["profile", "strategy", "rep", "status", "requests", "p95_ms", "p99_ms", "error_rate",
               "dropped_iterations", "peak_ready", "first_scale_s", "scale_vs_capacity_s",
               "pod_ready_p95_s", "replica_hours", "shortfall_replica_seconds",
               "excess_replica_seconds", "cpu_request_fraction", "memory_working_set_mib",
               "forecast_pairs", "linear_mae", "linear_rmse", "last_value_mae", "last_value_rmse"]
    text = ("# PAS live benchmark\n\n"
            "All arms start at the same ready minimum and require usable idle forecast history. "
            "Static stays at that count. Strategy "
            "order rotates between profiles and repetitions. Measurements cover load and the "
            "configured observation tail, which may end before the full scale-down window. "
            "Latency and error metrics come from k6. Replica-hours use running replicas. "
            "Shortfall and excess compare ready replicas with offered traffic divided by "
            "measured per-pod capacity, with the configured minimum as a floor. "
            "Scale time is measured from arrival start, and the capacity column is relative "
            "to first offered demand above the starting capacity. Desired replicas are sampled "
            "every five seconds. Pod ready P95 uses creation "
            "and Kubernetes Ready timestamps. CPU is a fraction of workload requests and "
            "memory is total working set in MiB.\n\n"
            "Forecast scores compare both models on shared target timestamps, using only past "
            "observations on the live sample grid. Nominal horizon is measured from the last "
            "input evaluation. Per-horizon scores are in forecast-scores.csv.\n\n"
            "## Configuration\n\n")
    settings = ["profile", "initial_ready", "max_replicas", "work_units", "startup_delay_seconds",
                "per_pod_rps", "target_rps", "headroom", "horizon_seconds", "peak_rps",
                "load_seconds", "tail_seconds", "app_image", "k6_image"]
    text += report_table(frame.reindex(columns=settings).drop_duplicates().round(3))
    text += "\n\n## Service and scaling measurements\n\n"
    text += report_table(frame.reindex(columns=columns[:-5]).round(4))
    text += "\n\n## Forecast accuracy (RPS)\n\n"
    text += report_table(frame.reindex(columns=[*columns[:4], *columns[-5:]]).round(4))
    comparisons = compare_strategies(frame)
    comparisons.to_csv(out / "comparisons.csv", index=False)
    if not comparisons.empty:
        text += ("\n\n## Median results and differences from reactive HPA\n\n"
                 + report_table(comparisons.round(4)))
    text += ("\n\nThe run CSV includes complete settings, statuses and errors. Runs above "
             "0.1% dropped iterations are omitted from aggregate comparisons. "
             "Single runs are descriptive, and this report makes no superiority claim.\n")
    write_text(out / "report.md", text)


def compare_strategies(frame: pd.DataFrame) -> pd.DataFrame:
    fields = ["p95_ms", "p99_ms", "replica_hours", "shortfall_replica_seconds"]
    complete = frame[frame["status"] == "ok"]
    if complete.empty:
        return pd.DataFrame(columns=["profile", "strategy", "runs", *fields])
    groups = complete.groupby(["profile", "strategy"])
    comparison = groups[fields].median().join(groups.size().rename("runs")).reset_index()
    baseline = comparison[comparison["strategy"] == "reactive"].set_index("profile")
    for key in fields:
        reference = comparison["profile"].map(baseline[key])
        comparison[f"{key}_vs_reactive"] = comparison[key] - reference
    return comparison


def report_table(frame: pd.DataFrame) -> str:
    def line(values) -> str:
        return "| " + " | ".join(str(value).replace("|", "\\|") for value in values) + " |"

    return "\n".join([line(frame.columns), line(["---"] * len(frame.columns)),
                      *(line(row) for row in frame.astype(object).fillna("—").itertuples(
                          index=False, name=None))])


def benchmark(cfg: Config, lane: str, profiles: list[str], strategies: list[str],
              repeats: int, peak: float, capacity: float, tail: int, out: Path) -> None:
    live.validate_lane(cfg, lane)
    if (not math.isfinite(peak) or peak <= 10 or not math.isfinite(capacity)
            or capacity <= 0 or repeats < 1 or tail < INTERVAL):
        raise ConfigError("need peak > 10 RPS, positive capacity and repeats, and at least 5s tail")
    if len(set(profiles)) != len(profiles) or len(set(strategies)) != len(strategies):
        raise ConfigError("benchmark profiles and strategies cannot be repeated in one selection")
    if out.exists():
        raise ConfigError(f"benchmark output already exists: {out}")
    live.initialize(cfg)
    infra.ensure_local_images(cfg)
    out.mkdir(parents=True)
    batch = live.live_run_id("pas-bench")
    rows = []
    forecasts = []
    for rep in range(1, repeats + 1):
        for pi, profile in enumerate(profiles):
            offset = (rep - 1 + pi) % len(strategies)
            for strategy in strategies[offset:] + strategies[:offset]:
                ns = f"{batch}-{len(rows) + 1}"
                rows.append({"rep": rep, "status": "pending", "lane": ns,
                             "strategy": strategy, "profile": profile})
    write_reports(out, rows, forecasts)
    for row in rows:
        ns = row["lane"]
        local = replace(cfg, lanes={**cfg.lanes, ns: {
            **cfg.lanes[lane], "per_pod_rps": capacity,
        }})
        row["status"] = "running"
        try:
            forecasts.append(one_run(local, ns, row["strategy"], row["profile"],
                                     peak, tail, out, row))
        except (CommandError, ConfigError, PrometheusError, subprocess.TimeoutExpired) as exc:
            row.update(status="failed", error=str(exc))
            print(f"{ns} failed. {exc}", flush=True)
        except KeyboardInterrupt:
            row["status"] = "interrupted"
            raise
        finally:
            write_reports(out, rows, forecasts)
    print(f"Benchmark reports in {out}", flush=True)
    if any(row["status"] != "ok" for row in rows):
        raise CommandError("benchmark contains failed, incomplete or generator-limited runs")
