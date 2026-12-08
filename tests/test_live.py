import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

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
        assert 'namespace="lane-b",service="demo-api"' in expr
        raise PrometheusError("no samples")

    current = live.snapshot(SimpleNamespace(query_value=query), "lane-b")
    assert current.predicted == 0 and current.actual is None and current.age is None
    assert current.required == 2 and current.pods == {"demo-pod": True}
    assert not live.ready_baseline(current)
    live.describe(current)
    assert "actual unavailable" in capsys.readouterr().out


def state(ready=2, predicted=0):
    return live.Snapshot("predictive-only", "linear", ready, ready, ready, {}, 0, predicted,
                         2, "120", 2 if predicted is not None else None, "ValidMetricFound", 2)


def test_baseline_timeout_waits_for_metrics(monkeypatch):
    monkeypatch.setattr(live, "snapshot", lambda *_: state(predicted=None))
    monkeypatch.setattr(live.time, "monotonic", lambda: 0)
    with pytest.raises(CommandError, match="ready baseline with valid metrics"):
        live.wait_baseline(None, "lane-b", timeout=0)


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
