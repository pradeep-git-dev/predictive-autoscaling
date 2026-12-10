from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import yaml

from pas.cli import main
from pas.config import load_config
from pas.experiments import benchmark
from pas.experiments.lanes import lane_values

IMAGES = {"demo-api": ("pas/demo-api", "a"), "forecaster": ("pas/forecaster", "b")}


def test_workload_settings_are_independent(project):
    demo = lane_values(project, "lane-b", "linear-live-only", images=IMAGES)
    other = lane_values(project, "pas-isolation", "linear-live-only", images=IMAGES)
    assert demo["scaler"]["minReplicas"] == 2
    assert demo["scaler"]["thresholdRps"] == 80
    assert demo["forecaster"]["liveHorizonSeconds"] == 120
    assert other["scaler"]["minReplicas"] == 1
    assert other["scaler"]["maxReplicas"] == 6
    assert other["scaler"]["thresholdRps"] == 48
    assert other["forecaster"]["liveHorizonSeconds"] == 90
    assert other["app"]["startupDelaySeconds"] == 30
    assert demo["app"]["nodePool"] != other["app"]["nodePool"]
    with pytest.raises(ValueError, match="multiple"):
        project.lanes["pas-isolation"]["live_horizon_seconds"] = 91
        lane_values(project, "pas-isolation", "linear-live-only", images=IMAGES)


@pytest.mark.parametrize("settings", [
    {"min_replicas": 5, "max_replicas": 2}, {"per_pod_rps": float("nan")},
    {"scaler": "unknown"}, {"live_horizon_seconds": True},
])
def test_invalid_workload_settings_fail_before_deployment(project, settings):
    config = project.root / "pas.yaml"
    raw = yaml.safe_load(config.read_text())
    raw["lanes"]["lane-test"] = settings
    config.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match=r"lanes\.lane-test"):
        load_config(config)


def test_workload_can_use_its_own_compatible_application_image(project):
    project.lanes["pas-isolation"]["app_image"] = {"repository": "pas/other", "tag": "test"}
    other = lane_values(project, "pas-isolation", "linear-live-only",
                        images={"forecaster": IMAGES["forecaster"]})
    assert other["app"]["image"] == {"repository": "pas/other", "tag": "test"}


def test_forecast_replay_never_uses_target_as_input_and_keeps_shared_labels():
    times = pd.date_range("2026-01-01", periods=9, freq="15s")
    observations = pd.Series(np.arange(9, dtype=float) * 2, index=times)
    issue = times[3].timestamp() + 5
    pairs = benchmark.forecast_pairs(observations, 4, 3, 15, issue, issue + 79)
    scores = benchmark.accuracy(pairs)
    assert scores["linear_mae"] == pytest.approx(0, abs=1e-10)
    assert scores["last_value_mae"] > 0
    first = pairs[pairs["issued_at"] == pairs["issued_at"].iloc[0]]
    changed = observations.copy()
    changed.iloc[4:] += 100
    changed = benchmark.forecast_pairs(changed, 4, 3, 15, issue, issue + 79)
    same_issue = changed[changed["issued_at"] == first["issued_at"].iloc[0]]
    assert list(first["linear_rps"]) == list(same_issue["linear_rps"])
    assert list(first["last_value_rps"]) == list(same_issue["last_value_rps"])
    assert list(first["target_at"]) == list(times[4:7])
    assert list(same_issue["actual_rps"]) == list(observations.iloc[4:7] + 100)


def test_capacity_accounting_uses_running_and_ready_separately():
    traffic = benchmark.Traffic(((1, 240), (6, 240), (1, 10)))
    samples = pd.DataFrame({"time": [99, 103, 106, 109], "ready": [2, 2, 4, 4],
                            "desired": [2, 4, 4, 4], "current": [2, 4, 4, 4]})
    out = benchmark.capacity_metrics(samples, 100, 110, traffic, 2, 100)
    assert out["replica_hours"] == pytest.approx(34 / 3600)
    assert out["shortfall_replica_seconds"] == 5
    assert out["excess_replica_seconds"] == 6
    assert out["first_scale_s"] == 3
    assert out["scale_vs_capacity_s"] == 2


def test_capacity_accounting_does_not_impute_a_monitoring_outage():
    samples = pd.DataFrame({"time": [99, 117], "ready": [2, 2],
                            "desired": [2, 2], "current": [2, 2]})
    with pytest.raises(RuntimeError, match="gap in replica"):
        benchmark.capacity_metrics(samples, 100, 118, benchmark.Traffic(((3, 10),)), 2, 100)


def test_static_baseline_waits_for_same_idle_forecast_history(project, monkeypatch):
    source = 180
    times = pd.date_range(pd.Timestamp(source, unit="s") - pd.Timedelta(seconds=75),
                          periods=6, freq="15s")
    histories = iter([pd.Series(0.0, index=times[1:]), pd.Series(0.0, index=times)])
    prom = SimpleNamespace(query_range_single=lambda *_: next(histories))
    state = SimpleNamespace(current=2, ready=2, desired=2, actual=0)
    pauses = []
    monkeypatch.setattr(benchmark, "wait_ready_replicas", lambda *_, **__: None)
    monkeypatch.setattr(benchmark, "port_forward", lambda *args: nullcontext("http://monitoring"))
    monkeypatch.setattr(benchmark, "Prometheus", lambda *_, **__: prom)
    monkeypatch.setattr(benchmark, "kubectl_json", lambda *args: {})
    monkeypatch.setattr(benchmark.live, "snapshot", lambda *args: state)
    monkeypatch.setattr(benchmark.time, "time", lambda: source + 6)
    monkeypatch.setattr(benchmark.time, "sleep", pauses.append)
    benchmark.wait_start(project, "pas-bench", "static", 2, 180, 15)
    assert pauses == [5]


def test_report_keeps_failed_rows_and_compares_only_complete_runs(tmp_path):
    rows = [
        {"profile": "ramp", "strategy": name, "status": status, "rep": 1,
         "p95_ms": p95, "p99_ms": p95, "replica_hours": 1, "shortfall_replica_seconds": 2}
        for name, status, p95 in [("static", "failed", 100), ("predictive", "ok", 3),
                                  ("reactive", "ok", 2)]
    ]
    benchmark.write_reports(tmp_path, rows, [])
    comparisons = pd.read_csv(tmp_path / "comparisons.csv")
    assert dict(zip(comparisons.strategy, comparisons.p95_ms_vs_reactive, strict=True)) == {
        "predictive": 1, "reactive": 0,
    }
    assert "failed" in (tmp_path / "report.md").read_text()


def test_benchmark_cli_defaults_to_all_profiles_and_strategies(project, monkeypatch, tmp_path):
    args = []
    monkeypatch.setattr(benchmark, "benchmark", lambda *params: args.extend(params[1:]))
    assert main(["--config", str(project.root / "pas.yaml"), "benchmark", "--peak-rps", "420",
                 "--per-pod-rps", "100", "--out", str(tmp_path)]) == 0
    assert args == ["pas-bench", list(benchmark.PROFILES), list(benchmark.STRATEGIES),
                    1, 420, 100, 90, tmp_path]
