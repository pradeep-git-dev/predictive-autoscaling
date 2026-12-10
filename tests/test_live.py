import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from pas.cli import build_parser, main
from pas.experiments import live
from pas.kube import CommandError, port_forward
from pas.prometheus import PrometheusError


def test_live_cli_preserves_replay_and_defaults_to_forecast_only(project, monkeypatch):
    calls = []
    monkeypatch.setattr(live, "demo", lambda *args: calls.append(args[1:]))
    assert main(["--config", str(project.root / "pas.yaml"), "demo", "live", "--yes"]) == 0
    assert calls == [("lane-b", "predictive", live.RATES, 60, True)]
    parser = build_parser()
    assert parser.parse_args(["demo", "start", "--window", "WD"]).window == "WD"
    assert parser.parse_args(["demo", "stop", "--reactive-lane", "lane-a"]).action == "stop"
    for command in ("up", "status", "watch", "reset", "dashboard"):
        assert parser.parse_args([command]).lane == "lane-b"


def test_status_scopes_metrics_to_lane_and_distinguishes_zero_from_missing(monkeypatch, capsys):
    def item(kind, name, **kwargs):
        return {"kind": kind, "metadata": {"name": name}, **kwargs}

    pod = item("Pod", "demo-pod", status={"conditions": [{"type": "Ready", "status": "True"}]})
    pod["metadata"]["labels"] = {"app.kubernetes.io/name": "demo-api"}
    scaler = item("ScaledObject", "demo-api", spec={
        "minReplicaCount": 2, "maxReplicaCount": 20,
        "triggers": [{"type": "prometheus", "metadata": {"query": "scoped", "threshold": "80"}}],
    })
    scaler["metadata"]["annotations"] = {"pas.dev/model": "linear"}
    scaler["status"] = {"externalMetricNames": ["s0-prometheus"]}
    objects = [
        item("Deployment", "demo-api", spec={"replicas": 2},
             status={"replicas": 2, "readyReplicas": 2}),
        scaler, pod,
        item("HorizontalPodAutoscaler", "keda-hpa-demo-api",
             status={"conditions": [{"type": "ScalingActive", "reason": "ValidMetricFound"}]}),
    ]
    monkeypatch.setattr(live, "kubectl_json", lambda *args: {"items": objects})

    def query(expr, at):
        if expr == "scoped":
            return 0
        if "last_success" in expr:
            return float("nan")
        if "source_observation_timestamp" in expr:
            return 48.5
        assert 'namespace="lane-b",service="demo-api"' in expr
        raise PrometheusError("no samples")

    current = live.snapshot(SimpleNamespace(query_value=query), "lane-b")
    assert current.predicted == 0 and current.actual is None and current.age is None
    assert current.source_age == 48.5
    assert not current.external_metric_available
    assert current.required == 2 and current.pods == {"demo-pod": True}
    assert not live.ready_baseline(current)
    live.describe(current)
    assert "actual unavailable" in capsys.readouterr().out
    objects[-1]["status"]["currentMetrics"] = [
        {"type": "External", "external": {
            "metric": {"name": "s0-prometheus"}, "current": {"averageValue": "0"},
        }},
    ]
    assert live.snapshot(SimpleNamespace(query_value=query), "lane-b").external_metric_available


def state(ready=2, predicted=0):
    return live.Snapshot("predictive-only", "linear", ready, ready, ready, {}, 0, predicted,
                         2, "120", 2 if predicted is not None else None, "ValidMetricFound", 2,
                         external_metric_available=True)


def test_baseline_needs_forecast_metric_even_when_hybrid_cpu_is_valid():
    current = state()
    current.mode = "hybrid"
    current.external_metric_available = False
    assert not live.ready_baseline(current)
    current.external_metric_available = True
    assert live.ready_baseline(current)


def test_baseline_timeout_explains_missing_metrics_without_repeating_status(monkeypatch, capsys):
    monkeypatch.setattr(live, "snapshot", lambda *_: state(predicted=None))
    ticks = iter([0, 0, 10, 20])
    monkeypatch.setattr(live.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(live.time, "sleep", lambda _: None)
    with pytest.raises(CommandError, match="Forecast query has no usable sample"):
        live.wait_baseline(None, "lane-b", timeout=20)
    out = capsys.readouterr().out
    assert out.count("forecast peak unavailable") == 1
    assert "kubectl -n lane-b logs deploy/demo-api-forecaster" in out


def test_reset_only_stops_active_guided_jobs(project, monkeypatch):
    stopped = []
    jobs = [{"metadata": {"name": "guided", "labels": {"pas.dev/guided": "true"}}},
            {"metadata": {"name": "replay", "labels": {"pas.dev/run": "W1"}}}]
    monkeypatch.setattr(live, "active_jobs", lambda _: [job for job in jobs
                        if job["metadata"]["name"] not in stopped])
    monkeypatch.setattr(live, "stop_job", lambda lane, job: stopped.append(job))
    with pytest.raises(CommandError, match="active load in lane-b: replay"):
        live.reset(project, "lane-b")
    assert stopped == ["guided"]


@pytest.mark.parametrize("interrupted", [False, True])
def test_guided_demo_reports_peak_and_stops_its_owned_job_on_interrupt(
    project, monkeypatch, capsys, interrupted,
):
    actions = []
    monkeypatch.setattr(live, "up", lambda cfg, lane, mode: actions.append((lane, mode)))
    monkeypatch.setattr(live, "port_forward", lambda *args: nullcontext("http://example"))
    monkeypatch.setattr(live, "live_run_id", lambda prefix: "guided-test")
    monkeypatch.setattr(live, "start_load", lambda *args, **kw: actions.append(kw["run_id"]))
    monkeypatch.setattr(live, "wait_baseline", lambda *args, **kw: (state(), kw.get("peak", 2)))
    monkeypatch.setattr(live, "active_jobs",
                        lambda _: [{"metadata": {"name": "k6-guided-test"}}])
    monkeypatch.setattr(live, "stop_job", lambda lane, job: actions.append(job))

    def watch(*args):
        if interrupted:
            raise KeyboardInterrupt
        return 6, {"requests": 200}

    monkeypatch.setattr(live, "watch_load", watch)
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            live.demo(project, "lane-b", "predictive", live.RATES, 60, True)
        assert actions[-1] == "k6-guided-test"
    else:
        live.demo(project, "lane-b", "predictive", live.RATES, 60, True)
        assert "initial 2, peak 6, final 2" in capsys.readouterr().out
    assert actions[:2] == [("lane-b", "predictive"), "guided-test"]


def test_port_forward_rejects_an_unrelated_listener(monkeypatch):
    def busy(address):
        raise OSError("address already in use")

    monkeypatch.setattr("pas.kube.socket.socket",
                        lambda: nullcontext(SimpleNamespace(bind=busy)))
    with pytest.raises(CommandError, match="local port .* unavailable"), port_forward(
        "monitoring/prometheus", 9090, 9090,
    ):
        pytest.fail("a conflicting listener must not be treated as our forward")


def test_watch_load_keeps_job_running_on_transient_kube_read(monkeypatch, capsys):
    current = state(ready=3)
    errors = iter([CommandError("command failed\nClient.Timeout exceeded while awaiting headers"),
                   CommandError("command failed\ncontext deadline exceeded")])
    pauses = []

    def sample(*_):
        error = next(errors, None)
        if error:
            raise error
        return current

    monkeypatch.setattr(live, "snapshot", sample)
    monkeypatch.setattr(live, "kubectl_json", lambda *_: {"status": {"succeeded": 1}})
    monkeypatch.setattr(live, "job_logs", lambda *_: 'PAS_SUMMARY {"requests": 100}')
    monkeypatch.setattr(live.time, "sleep", pauses.append)
    assert live.watch_load(None, "lane-b", "load", state(), 30) == (3, {"requests": 100})
    assert pauses == [5, 5]
    assert capsys.readouterr().out.count("Load continues.") == 1


def test_nontransient_kube_read_errors_still_fail(monkeypatch):
    def sample(*_):
        raise CommandError("command failed: kubectl --request-timeout=10s\nForbidden")

    monkeypatch.setattr(live, "snapshot", sample)
    with pytest.raises(CommandError, match="Forbidden"):
        live.watch_load(None, "lane-b", "load", state(), 30)


def test_dashboard_uses_installed_capacity_and_labels_forecast_issue_time():
    root = Path(__file__).resolve().parents[1]
    dashboard = json.loads((root / "k8s/monitoring/dashboards/predictive-autoscaling.json")
                           .read_text())
    panels = {p["title"]: p for p in dashboard["panels"]}
    assert dashboard["uid"] == live.DASHBOARD_UID
    assert {"Overview", "Traffic and prediction", "Kubernetes scaling",
            "Application performance", "Reliability"} <= panels.keys()
    targets = panels["Replica changes"]["targets"]
    requirement = next(t["expr"] for t in targets if t["legendFormat"] == "Forecast requirement")
    assert all(name in requirement for name in ("pas_scaler_valid_forecast_rps",
                                               "pas_scaler_threshold_rps",
                                               "pas_scaler_min_replicas",
                                               "pas_scaler_max_replicas"))
    assert "evaluation time" in panels["Arrivals and forecast issues"]["description"]
    assert panels["Predicted peak"]["fieldConfig"]["defaults"]["noValue"] == "Unavailable"


def test_init_reports_docker_failure_before_touching_kind(project, monkeypatch):
    commands = []

    def failed(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(live, "run", failed)
    with pytest.raises(CommandError, match="Start Docker and rerun"):
        live.initialize(project)
    assert commands == [["docker", "info", "--format", "{{.ServerVersion}}"]]


def test_monitoring_ready_retries_stale_pod_and_unready_http(monkeypatch):
    connections = iter([CommandError("pod not found"), "http://localhost", "http://localhost"])
    urls = []
    delays = []

    def forward(service, port, **kwargs):
        result = next(connections)
        if isinstance(result, CommandError):
            raise result
        return nullcontext(result)

    def get(url, **kwargs):
        urls.append(url)
        response = requests.Response()
        response.status_code = 503 if len(urls) == 1 else 200
        return response

    monkeypatch.setattr(live, "port_forward", forward)
    monkeypatch.setattr(live.requests, "get", get)
    monkeypatch.setattr(live.time, "sleep", delays.append)
    live.wait_monitoring("monitoring/prometheus", 9090, "/-/ready")
    assert urls == ["http://localhost/-/ready"] * 2
    assert delays == [2, 2]


def test_monitoring_timeout_reports_service_and_last_failure(monkeypatch):
    def forward(*args, **kwargs):
        raise CommandError("pod not found")

    monkeypatch.setattr(live, "port_forward", forward)
    with pytest.raises(CommandError, match="describe svc prometheus.*pod not found"):
        live.wait_monitoring("monitoring/prometheus", 9090, "/-/ready", timeout=0)


def test_down_stops_kind_without_deleting_it(project, monkeypatch):
    actions = []
    monkeypatch.setattr(live.infra, "ensure_context", lambda cfg: None)
    monkeypatch.setattr(live.infra, "cluster_power", lambda cfg, action: actions.append(action))
    assert main(["--config", str(project.root / "pas.yaml"), "down"]) == 0
    assert actions == ["stop"]


def test_scaling_event_excludes_old_runs_with_same_replica_count(monkeypatch, capsys):
    transition = state(ready=4)
    transition.last_scale_at = "2026-01-01T10:10:00Z"
    events = [
        {"lastTimestamp": "2026-01-01T10:10:00Z",
         "message": "New size: 4; reason: external metric above target"},
        {"lastTimestamp": "2026-01-01T09:20:00Z",
         "message": "New size: 4; reason: All metrics below target"},
    ]
    monkeypatch.setattr(live, "kubectl_json", lambda *args: {"items": events})
    live.describe_changes("lane-b", state(), transition)
    output = capsys.readouterr().out
    assert "external metric above target" in output
    assert "All metrics below target" not in output
