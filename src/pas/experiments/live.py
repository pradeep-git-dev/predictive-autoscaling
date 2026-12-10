"""Guided local live demonstration. Only KEDA/HPA changes workload replica counts."""

from __future__ import annotations

import math
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import requests

from pas import infra
from pas.config import Config, ConfigError
from pas.experiments.lanes import APP, FORECASTER, deploy_lane
from pas.experiments.loadgen import parse_summary, start_k6
from pas.kube import CommandError, job_logs, kubectl_json, port_forward, run, wait_rollout
from pas.prometheus import Prometheus, PrometheusError

KUBE_TIMEOUT = "--request-timeout=10s"

RATES = (10, 10, 230, 230, 10)
PRESETS = {"predictive": "linear-live-only", "hybrid": "linear-live"}
JOB_SELECTOR = "app.kubernetes.io/part-of=pas,app.kubernetes.io/name=k6"
DASHBOARD_UID = "pas-overview"
BASELINE_TIMEOUT = 540


def require_local(cfg: Config) -> None:
    if not cfg.cluster.is_local:
        raise ConfigError("the guided demo requires a local kind configuration")


def validate_lane(cfg: Config, lane: str) -> None:
    if lane not in cfg.lanes:
        raise ConfigError(f"unknown lane {lane!r}; choose one of {', '.join(cfg.lanes)}")


def wait_monitoring(service: str, port: int, health_path: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            remaining = max(0.1, deadline - time.monotonic())
            with port_forward(service, port, timeout_s=min(10, remaining)) as url:
                remaining = max(0.1, deadline - time.monotonic())
                requests.get(f"{url}{health_path}", timeout=min(5, remaining)).raise_for_status()
            return
        except (CommandError, requests.RequestException) as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                namespace, name = service.split("/", 1)
                raise CommandError(f"Monitoring service {service} did not become ready. "
                                   f"Check `kubectl -n {namespace} get pods` and "
                                   f"`kubectl -n {namespace} describe svc {name}`. "
                                   f"The last failure was {exc}") from exc
            time.sleep(min(2, remaining))


def initialize(cfg: Config) -> None:
    require_local(cfg)
    docker = run(["docker", "info", "--format", "{{.ServerVersion}}"], check=False,
                 capture=True, quiet=True, timeout=15)
    if docker.returncode:
        raise CommandError("Docker is unavailable. Start Docker and rerun `pas init`.")
    if cfg.cluster.kind_name not in infra.kind_clusters():
        infra.infra_up(cfg)
    else:
        infra.ensure_context(cfg)
        nodes = infra.kind_nodes(cfg)
        state = infra.output(["docker", "inspect", "--format", "{{.State.Running}}", *nodes],
                             timeout=15)
        if "false" in state.split():
            infra.cluster_power(cfg, "start")
    infra.ensure_context(cfg)
    deadline = time.monotonic() + 120
    while True:
        ready = run(["kubectl", "wait", "--for=condition=Ready", "node", "--all",
                     "--request-timeout=10s", "--timeout=8s"],
                    check=False, capture=True, quiet=True, timeout=15)
        if ready.returncode == 0:
            print(ready.stdout.strip())
            break
        if time.monotonic() >= deadline:
            raise CommandError("kind nodes did not become Ready; see `kubectl get nodes`.")
        time.sleep(2)

    required = [["crd", "scaledobjects.keda.sh"],
                ["apiservice", "v1beta1.metrics.k8s.io"],
                ["apiservice", "v1beta1.external.metrics.k8s.io"]]
    for service in (cfg.cluster.prometheus_service, cfg.cluster.grafana_service):
        namespace, name = service.split("/", 1)
        required.append(["-n", namespace, "service", name])
    if any(not infra.output(["kubectl", "get", *resource, "--ignore-not-found", "-o", "name"],
                            timeout=15) for resource in required):
        infra.platform_install(cfg)
    for apiservice in ("v1beta1.metrics.k8s.io", "v1beta1.external.metrics.k8s.io"):
        run(["kubectl", "wait", "--for=condition=Available", "apiservice", apiservice,
             "--timeout=90s"], capture=True, timeout=100)
    for service, resource, port, health_path in (
        (cfg.cluster.prometheus_service, "statefulset", 9090, "/-/ready"),
        (cfg.cluster.grafana_service, "deployment", 80, "/api/health"),
    ):
        namespace, name = service.split("/", 1)
        # The Prometheus operator prefixes the StatefulSet name.
        target = f"prometheus-{name}" if resource == "statefulset" else name
        run(["kubectl", "-n", namespace, "rollout", "status", f"{resource}/{target}",
             "--timeout=180s"], timeout=190)
        # Rollout status can reflect the previous kubelet state after a kind restart.
        wait_monitoring(service, port, health_path)
    infra.install_dashboards(cfg)


def active_jobs(lane: str) -> list[dict]:
    jobs = kubectl_json("-n", lane, "get", "jobs", "-l", JOB_SELECTOR, KUBE_TIMEOUT)["items"]
    return [job for job in jobs if not job["metadata"].get("deletionTimestamp") and not any(
        cond.get("type") in {"Complete", "Failed"} and cond.get("status") == "True"
        for cond in job.get("status", {}).get("conditions", [])
    )]


def require_idle(lane: str) -> None:
    jobs = active_jobs(lane)
    if jobs:
        names = ", ".join(job["metadata"]["name"] for job in jobs)
        raise CommandError(f"active load in {lane}: {names}. Wait for it or use `pas reset` "
                           "to stop a guided run.")


def stop_job(lane: str, job: str) -> None:
    run(["kubectl", "-n", lane, "delete", f"job/{job}", "--ignore-not-found",
         "--timeout=30s"], timeout=40)


def up(cfg: Config, lane: str, mode: str) -> None:
    validate_lane(cfg, lane)
    initialize(cfg)
    # Check the namespace before the first deployment, when it may not exist yet.
    if infra.output(["kubectl", "get", "namespace", lane, "--ignore-not-found", "-o", "name"],
                    timeout=15):
        require_idle(lane)
        existing = kubectl_json("-n", lane, "get", "hpa", KUBE_TIMEOUT)
        if any(hpa["metadata"]["name"] == APP for hpa in existing["items"]):
            raise CommandError(f"{lane} has a legacy HPA. Remove it with "
                               f"`pas lane deploy {lane} --scaler off` before switching.")
    infra.ensure_local_images(cfg)
    deploy_lane(cfg, lane, PRESETS[mode])
    wait_rollout(lane, APP, timeout="180s")
    wait_rollout(lane, FORECASTER, timeout="180s")


@dataclass
class Snapshot:
    mode: str
    model: str
    desired: int
    ready: int
    current: int
    pods: dict[str, bool]
    actual: float | None
    predicted: float | None
    age: float | None
    horizon: str
    required: int | None
    hpa_status: str
    baseline: int
    last_scale_at: str | None = None
    source_age: float | None = None
    external_metric_available: bool = False


def metric(prom: Prometheus, query: str) -> float | None:
    try:
        value = prom.query_value(query, time.time())
        return value if math.isfinite(value) else None
    except (PrometheusError, KeyError, IndexError, ValueError):
        return None


def transient_kube_read(error: CommandError) -> bool:
    detail = str(error).rpartition("\n")[2].lower()
    return any(message in detail for message in (
        "timeout exceeded", "timed out", "i/o timeout", "tls handshake timeout",
        "deadline exceeded",
        "connection reset", "connection refused", "service unavailable",
        "server is currently unable",
    ))


def snapshot(prom: Prometheus, lane: str) -> Snapshot:
    items = kubectl_json("-n", lane, "get", "deploy,scaledobject,hpa,pods", KUBE_TIMEOUT)["items"]
    objects = {(item["kind"], item["metadata"]["name"]): item for item in items}
    app = objects.get(("Deployment", APP))
    if not app:
        raise CommandError(f"No demo-api in {lane}. Run `pas up --lane {lane}`.")
    scaler = objects.get(("ScaledObject", APP), {})
    triggers = scaler.get("spec", {}).get("triggers", [])
    trigger = next((t["metadata"] for t in triggers if t["type"] == "prometheus"), {})
    model = scaler.get("metadata", {}).get("annotations", {}).get("pas.dev/model", "none")
    mode = "hybrid" if any(t["type"] == "cpu" for t in triggers) else "predictive-only"
    hpa = objects.get(("HorizontalPodAutoscaler", f"keda-hpa-{APP}"), {})
    hpa_status = hpa.get("status", {})
    condition = next((c["reason"] for c in hpa_status.get("conditions", [])
                      if c["type"] == "ScalingActive"), "waiting for HPA")
    external_names = scaler.get("status", {}).get("externalMetricNames", [])
    external_available = any(
        entry.get("external", {}).get("metric", {}).get("name") in external_names
        for entry in hpa_status.get("currentMetrics", [])
    )
    forecaster = objects.get(("Deployment", FORECASTER), {})
    containers = forecaster.get("spec", {}).get("template", {}).get("spec", {}).get(
        "containers", [])
    env = {v["name"]: v.get("value", "") for c in containers for v in c.get("env", [])}
    pods = {p["metadata"]["name"]: any(c["type"] == "Ready" and c["status"] == "True"
                                       for c in p.get("status", {}).get("conditions", []))
            for p in items if p["kind"] == "Pod" and
            p["metadata"].get("labels", {}).get("app.kubernetes.io/name") == APP and
            not p["metadata"].get("deletionTimestamp")}
    actual = metric(prom, env.get("PAS_QUERY") or
                    f'sum(rate(demo_requests_received_total{{namespace="{lane}",service="{APP}"}}[1m]))')
    predicted = metric(prom, trigger["query"]) if trigger else None
    age = metric(prom, "time() - max(pas_forecast_last_success_timestamp_seconds"
                 f'{{namespace="{lane}",service="{FORECASTER}"}})')
    source_age = metric(prom, "time() - min(pas_source_observation_timestamp_seconds"
                        f'{{namespace="{lane}",service="{FORECASTER}"}})')
    minimum = scaler.get("spec", {}).get("minReplicaCount", 0)
    maximum = scaler.get("spec", {}).get("maxReplicaCount", 0)
    required = (max(minimum, min(maximum, math.ceil(predicted / float(trigger["threshold"]))))
                if predicted is not None else None)
    return Snapshot(mode if trigger else "no predictive scaler", model,
                    app["spec"].get("replicas", 0),
                    app.get("status", {}).get("readyReplicas", 0),
                    app.get("status", {}).get("replicas", 0), pods, actual, predicted, age,
                    env.get("PAS_LIVE_HORIZON_SECONDS", "?"), required, condition, minimum,
                    hpa_status.get("lastScaleTime"), source_age, external_available)


def describe(s: Snapshot) -> None:
    def fmt(value: float | None, unit: str) -> str:
        return f"{value:.1f}{unit}" if value is not None and math.isfinite(value) else "unavailable"

    estimate = s.required if s.required is not None else "unavailable"
    external = "available" if s.external_metric_available else "unavailable"
    print(f"{time.strftime('%H:%M:%S')}  {s.mode}/{s.model}  "
          f"actual {fmt(s.actual, ' RPS')}  forecast peak {fmt(s.predicted, ' RPS')}  "
          f"age {fmt(s.age, 's')}  source age {fmt(s.source_age, 's')}  "
          f"horizon {s.horizon}s  estimated {estimate}  "
          f"replicas current/desired/ready {s.current}/{s.desired}/{s.ready}  "
          f"HPA forecast {external} ({s.hpa_status})",
          flush=True)


def describe_changes(lane: str, previous: Snapshot, current: Snapshot) -> None:
    if current.desired != previous.desired:
        print(f"HPA desired replicas: {previous.desired} → {current.desired}", flush=True)
        if current.last_scale_at:
            after = datetime.fromisoformat(current.last_scale_at) - timedelta(seconds=2)
            try:
                events = kubectl_json(
                    "-n", lane, "get", "events", KUBE_TIMEOUT, "--field-selector",
                    "involvedObject.kind=HorizontalPodAutoscaler,"
                    f"involvedObject.name=keda-hpa-{APP},reason=SuccessfulRescale",
                )
            except CommandError:
                events = {}
            for event in reversed(events.get("items", [])):
                stamp = (event.get("lastTimestamp") or event.get("eventTime")
                         or event.get("metadata", {}).get("creationTimestamp"))
                message = event.get("message", "")
                if (message.startswith(f"New size: {current.desired};") and stamp
                        and datetime.fromisoformat(stamp) >= after):
                    print(f"HPA event: {message}", flush=True)
                    break
    for pod, ready in current.pods.items():
        if pod not in previous.pods:
            print(f"Pod created: {pod}", flush=True)
        if ready and not previous.pods.get(pod):
            print(f"Pod Ready: {pod}", flush=True)


def ready_baseline(s: Snapshot) -> bool:
    return (s.model == "linear" and s.baseline > 0 and
            s.current == s.desired == s.ready == s.baseline and
            s.actual is not None and s.required == s.baseline and
            s.hpa_status == "ValidMetricFound" and s.external_metric_available)


def baseline_blockers(s: Snapshot, lane: str) -> tuple[str, ...]:
    reasons = []
    if not s.current == s.desired == s.ready == s.baseline:
        reasons.append(f"Waiting for {s.baseline} ready replicas after HPA stabilization. "
                       f"Check `kubectl -n {lane} get pods`")
    if s.actual is None:
        reasons.append(f"Workload RPS is missing. Check the demo-api target in Prometheus and "
                       f"`kubectl -n {lane} get servicemonitor`")
    if s.predicted is None:
        reasons.append("Forecast query has no usable sample. Check forecast age, source age and "
                       "target readiness, then "
                       f"`kubectl -n {lane} logs deploy/{FORECASTER} --tail=30`")
    elif s.required != s.baseline:
        reasons.append("Forecast still requests more than the baseline replica count")
    if not s.external_metric_available or s.hpa_status != "ValidMetricFound":
        reasons.append(f"HPA forecast metric is unavailable ({s.hpa_status}). Check "
                       f"`kubectl -n {lane} describe hpa keda-hpa-{APP}` and "
                       "`kubectl -n keda logs deploy/keda-operator --tail=30`")
    return tuple(reasons)


def wait_baseline(prom: Prometheus, lane: str, timeout: float = BASELINE_TIMEOUT,
                  peak: int = 0) -> tuple[Snapshot, int]:
    deadline = time.monotonic() + timeout
    previous = None
    previous_blockers = None
    retrying = False
    while True:
        try:
            current = snapshot(prom, lane)
        except CommandError as exc:
            if not transient_kube_read(exc) or time.monotonic() >= deadline:
                raise
            if not retrying:
                print("Kubernetes status temporarily unavailable. Retrying.", flush=True)
            retrying = True
            time.sleep(5)
            continue
        retrying = False
        peak = max(peak, current.ready)
        if previous is not None:
            describe_changes(lane, previous, current)
        if current.model != "linear":
            raise CommandError(f"{lane} has no live forecaster. Run `pas up --lane {lane}`.")
        if ready_baseline(current):
            describe(current)
            return current, peak
        blockers = baseline_blockers(current, lane)
        counts = (current.current, current.desired, current.ready)
        if (previous is None or blockers != previous_blockers
                or counts != (previous.current, previous.desired, previous.ready)):
            describe(current)
            if blockers != previous_blockers:
                print("Waiting for a healthy baseline. " + ". ".join(blockers) + ".", flush=True)
        if time.monotonic() >= deadline:
            raise CommandError(f"{lane} did not reach its ready baseline with valid metrics. "
                               + ". ".join(blockers) + ".")
        previous, previous_blockers = current, blockers
        time.sleep(10)


def status(cfg: Config, lane: str, watch: bool = False) -> None:
    validate_lane(cfg, lane)
    print(f"Context {infra.cluster_info(cfg)['context']}  namespace {lane}")
    if not watch:
        run(["kubectl", "get", "nodes"], timeout=15)
    with port_forward(cfg.cluster.prometheus_service, 9090) as url:
        prom = Prometheus(url, timeout=5)
        previous = None
        while True:
            current = snapshot(prom, lane)
            describe(current)
            if previous is not None:
                describe_changes(lane, previous, current)
            previous = current
            print("Pods: " + ", ".join(f"{name} ({'Ready' if ready else 'starting'})"
                                      for name, ready in sorted(current.pods.items())))
            if not watch:
                return
            time.sleep(5)


def await_baseline(cfg: Config, lane: str) -> Snapshot:
    require_idle(lane)
    with port_forward(cfg.cluster.prometheus_service, 9090) as url:
        final, _ = wait_baseline(Prometheus(url, timeout=5), lane)
        return final


def reset(cfg: Config, lane: str) -> None:
    require_local(cfg)
    validate_lane(cfg, lane)
    for job in active_jobs(lane):
        labels = job["metadata"].get("labels", {})
        if labels.get("pas.dev/guided") == "true":
            stop_job(lane, job["metadata"]["name"])
    final = await_baseline(cfg, lane)
    print(f"{lane} reset: {final.ready} ready replicas. Completed Job logs were retained.")


def valid_load(rates: list[float] | tuple[int, ...], stage_seconds: int) -> None:
    if (stage_seconds < 1 or not any(rates)
            or not all(math.isfinite(r) and r >= 0 for r in rates)):
        raise ConfigError("live load needs a positive duration and finite non-negative rates")


def start_load(cfg: Config, lane: str, rates: list[float] | tuple[int, ...], stage_seconds: int,
               run_id: str | None = None) -> str:
    validate_lane(cfg, lane)
    valid_load(rates, stage_seconds)
    require_idle(lane)
    env = {"TARGET": f"http://{APP}.{lane}.svc", "RATES": ",".join(map(str, rates)),
           "STAGE_SECONDS": str(stage_seconds)}
    return start_k6(cfg, namespace=lane, script="live.js", env=env,
                    run_id=run_id or live_run_id("live"), guided=run_id is not None)


def live_run_id(prefix: str) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09d}"


def watch_load(prom: Prometheus, lane: str, job: str, initial: Snapshot,
               timeout: float) -> tuple[int, dict]:
    peak, previous = initial.ready, initial
    deadline = time.monotonic() + timeout
    retrying = False
    while True:
        try:
            current = snapshot(prom, lane)
            describe(current)
            peak = max(peak, current.ready)
            describe_changes(lane, previous, current)
            previous = current
            state = kubectl_json("-n", lane, "get", "job", job, KUBE_TIMEOUT).get("status", {})
            if state.get("succeeded"):
                summary = parse_summary(job_logs(lane, job))
                if summary and summary.get("requests"):
                    return peak, summary
        except CommandError as exc:
            if not transient_kube_read(exc) or time.monotonic() >= deadline:
                raise
            if not retrying:
                print("Kubernetes status temporarily unavailable. Load continues.", flush=True)
            retrying = True
            time.sleep(5)
            continue
        retrying = False
        if state.get("succeeded") or state.get("failed") or time.monotonic() >= deadline:
            raise CommandError(f"live load failed or timed out. "
                               f"See `kubectl -n {lane} logs job/{job}`.")
        time.sleep(5)


def demo(cfg: Config, lane: str, mode: str, rates: list[float] | tuple[int, ...],
         stage_seconds: int, yes: bool) -> None:
    valid_load(rates, stage_seconds)
    print("1. Initialize the platform and deploy the live scaler", flush=True)
    up(cfg, lane, mode)
    with port_forward(cfg.cluster.prometheus_service, 9090) as url:
        prom = Prometheus(url, timeout=5)
        print(f"2. Initial pods in {lane}. Open `pas dashboard --lane {lane}` in another terminal.",
              flush=True)
        initial, _ = wait_baseline(prom, lane)
        print("Initial ready pods: " + ", ".join(sorted(initial.pods)), flush=True)
        if not yes and sys.stdin.isatty():
            input("Press Enter to start real traffic, or Ctrl+C to exit. ")
        print("3. Ramp real HTTP traffic and watch forecasts and HPA", flush=True)
        run_id = live_run_id("guided")
        job = f"k6-{run_id}"
        try:
            start_load(cfg, lane, rates, stage_seconds, run_id=run_id)
            peak, summary = watch_load(prom, lane, job, initial, stage_seconds * len(rates) + 180)
        except (KeyboardInterrupt, CommandError, subprocess.TimeoutExpired):
            try:
                if any(item["metadata"]["name"] == job for item in active_jobs(lane)):
                    stop_job(lane, job)
            except (CommandError, subprocess.TimeoutExpired) as exc:
                print(f"Could not stop {job}: {exc}. Retry with `pas reset --lane {lane}`.",
                      file=sys.stderr)
            raise
        print(f"k6 result: {summary}", flush=True)
        print("4. Traffic finished. Waiting for HPA scale-down and fresh metrics.", flush=True)
        final, peak = wait_baseline(prom, lane, peak=peak)
    print(f"Observed ready replicas: initial {initial.ready}, peak {peak}, final {final.ready}.")
    if peak == initial.ready:
        raise CommandError("No additional ready pods observed. Check forecast/threshold and "
                           "try a longer or higher load ramp.")
