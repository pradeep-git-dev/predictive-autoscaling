import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from prometheus_client import generate_latest

from pas.forecaster.engine import Engine
from pas.forecaster.service import ForecasterService, Settings, create_app
from pas.models import LastValue, SeasonalNaive
from pas.prometheus import PrometheusError

START = 1_800_000_000.0  # an arbitrary epoch, on a minute boundary
assert START % 60 == 0


def prometheus_like(values_by_minute_end: dict[float, float]):
    """Fake fetch: returns the samples whose timestamps fall in [start, end]."""
    def fetch(start, end, step):
        data = {pd.Timestamp(t, unit="s"): v for t, v in values_by_minute_end.items()
                if start - 1 <= t <= end + 1}
        return pd.Series(data, dtype=float)
    return fetch


def warm_series(minutes=1440, value=10.0):
    idx = pd.date_range("2019-07-27 04:00", periods=minutes, freq="min")
    return pd.Series(np.full(minutes, value), index=idx)


def test_experiment_mode_appends_observations_on_the_trace_clock():
    warm = warm_series()
    observed = {START + 60 * (i + 1): 100.0 + i for i in range(5)}  # minute i ends at +60(i+1)
    engine = Engine(model=LastValue(), fetch=prometheus_like(observed), horizon=5, lead=(1, 2),
                    warm_start=warm, ingest_delay_seconds=0)
    engine.start(START)
    history, n = engine.history(START + 5 * 60 + 1)
    assert n == 5
    assert history.index[-1] == warm.index[-1] + pd.Timedelta(minutes=5)
    assert history.iloc[-5:].tolist() == [100.0, 101.0, 102.0, 103.0, 104.0]
    result = engine.step(START + 5 * 60 + 1)
    assert result.predicted_rps == 104.0
    assert result.last_observed == 104.0


def test_before_start_the_forecast_covers_the_window_start():
    warm = warm_series()
    engine = Engine(model=SeasonalNaive(), fetch=prometheus_like({}), horizon=3, lead=(1, 3),
                    warm_start=warm)
    history, n = engine.history(START)
    assert n == 0 and history.index[-1] == warm.index[-1]
    assert engine.step(START).forecast.tolist() == [10.0, 10.0, 10.0]


def test_ingest_delay_holds_back_the_latest_minute():
    engine = Engine(model=LastValue(), fetch=prometheus_like({START + 60: 12.0}),
                    warm_start=warm_series(), ingest_delay_seconds=20)
    engine.start(START)
    assert engine.history(START + 70)[1] == 0     # minute 0 ended 10 s ago: not yet read
    history, count = engine.history(START + 81)
    assert count == 1
    assert history.iloc[-1] == 12.0


def test_free_running_mode_uses_wall_clock():
    now = START + 3600
    observed = {now - 60 * k: float(k) for k in range(0, 30)}
    engine = Engine(model=LastValue(), fetch=prometheus_like(observed), history_minutes=10,
                    ingest_delay_seconds=0)
    history, n = engine.history(now)
    assert len(history) == 10 and n == 10
    # The newest sample (k=0, timestamp `now`) covers the minute that ends at `now`.
    assert history.iloc[-1] == 0.0
    assert history.index[-1] == pd.Timestamp(now - 60, unit="s")


def test_start_requires_a_window():
    engine = Engine(model=LastValue(), fetch=prometheus_like({}))
    with pytest.raises(ValueError, match="window"):
        engine.start(START)


def make_service(fetch, max_stale=1):
    settings = Settings(model="last", lane="lane-a", max_stale_cycles=max_stale, horizon=3,
                        lead=(1, 2))
    engine = Engine(model=LastValue(), fetch=fetch, horizon=3, lead=(1, 2),
                    warm_start=warm_series(), ingest_delay_seconds=0)
    return ForecasterService(settings, engine)


def test_stale_forecast_stops_publishing():
    calls = {"fail": False}
    live = prometheus_like({START + 60: 10.0, START + 120: 10.0, START + 180: 10.0})

    def fetch(start, end, step):
        if calls["fail"]:
            raise ConnectionError("prometheus down")
        return live(start, end, step)

    svc = make_service(fetch, max_stale=1)
    svc.engine.start(START)
    svc.run_cycle(START + 30)
    assert b'pas_predicted_rps{lane="lane-a",model="last"} 10.0' in generate_latest(svc.registry)

    calls["fail"] = True
    svc.run_cycle(START + 120)   # 1st failure: keep last value
    assert b"pas_predicted_rps{" in generate_latest(svc.registry)
    svc.run_cycle(START + 150)   # 2nd failure > max_stale: withdraw the metric
    text = generate_latest(svc.registry)
    assert b"pas_predicted_rps{" not in text
    assert b'pas_forecast_errors_total{lane="lane-a"} 2.0' in text

    calls["fail"] = False
    svc.run_cycle(START + 180)
    assert b"pas_predicted_rps{" in generate_latest(svc.registry)


def test_http_endpoints():
    svc = make_service(lambda s, e, st: pd.Series(dtype=float))
    app = create_app(Settings(model="last", lane="lane-a", interval_seconds=3600), service=svc)
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        # The lifespan loop runs one cycle immediately.
        for _ in range(50):
            if client.get("/readyz").status_code == 200:
                break
        assert client.get("/readyz").status_code == 200
        body = client.get("/forecast").json()
        assert body["model"] == "last" and len(body["forecast_rps"]) == 3
        started = client.post("/control/start", json={"at": START}).json()
        assert started["anchor"] == START
        assert "pas_predicted_rps" in client.get("/metrics").text
        assert client.post("/control/reset").json() == {"anchor": None}


def test_free_running_rejects_empty_and_all_nan_observations():
    empty_engine = Engine(model=LastValue(), fetch=lambda s, e, st: pd.Series(dtype=float),
                          history_minutes=10, ingest_delay_seconds=0)
    with pytest.raises(ValueError, match="no finite live observations"):
        empty_engine.step(START + 600)

    def all_nan(start, end, step):
        idx = pd.date_range(pd.Timestamp(start, unit="s"), pd.Timestamp(end, unit="s"), freq="min")
        return pd.Series(np.nan, index=idx, dtype=float)

    nan_engine = Engine(model=LastValue(), fetch=all_nan, history_minutes=10,
                        ingest_delay_seconds=0)
    with pytest.raises(ValueError, match="no finite live observations"):
        nan_engine.step(START + 600)

    settings = Settings(model="last", lane="lane-a", max_stale_cycles=1, horizon=3, lead=(1, 2))
    svc = ForecasterService(settings, nan_engine)
    assert svc.run_cycle(START + 600) is None
    text = generate_latest(svc.registry).decode()
    assert "pas_predicted_rps{" not in text
    assert "pas_forecast_last_success_timestamp_seconds{" not in text
    assert 'pas_forecast_errors_total{lane="lane-a"} 1.0' in text


def test_free_running_publishes_on_valid_observations():
    now = START + 3600
    observed = {now - 60: 25.0, now: 42.0}
    engine = Engine(model=LastValue(), fetch=prometheus_like(observed), history_minutes=10,
                    horizon=3, lead=(1, 2), ingest_delay_seconds=0)
    settings = Settings(model="last", lane="lane-a", max_stale_cycles=1, horizon=3, lead=(1, 2))
    svc = ForecasterService(settings, engine)

    result = svc.run_cycle(now)
    assert result is not None
    assert result.observed_minutes == 2
    assert result.last_observed == 42.0
    assert result.predicted_rps == 42.0

    text = generate_latest(svc.registry).decode()
    assert 'pas_predicted_rps{lane="lane-a",model="last"} 42.0' in text
    assert 'pas_observed_rps{lane="lane-a"} 42.0' in text
    assert svc.registry.get_sample_value(
        "pas_forecast_last_success_timestamp_seconds", {"lane": "lane-a"}) == float(now)


def test_experiment_mode_counts_finite_observations_and_rejects_missing_live_data():
    warm = warm_series(value=10.0)
    # 3 elapsed minutes: minute 0 is finite, minute 1 is NaN, minute 2 is missing.
    observed = {START + 60: 55.0, START + 120: np.nan}
    engine = Engine(model=LastValue(), fetch=prometheus_like(observed), horizon=3, lead=(1, 2),
                    warm_start=warm, ingest_delay_seconds=0)
    engine.start(START)

    history, count = engine.history(START + 180)
    assert count == 1  # elapsed is 3, but only 1 finite live observation arrived
    assert len(history) == len(warm) + 3
    res = engine.step(START + 180)
    assert res.observed_minutes == 1
    assert res.last_observed == 55.0

    # Empty live range after start must not refresh success timestamp or publish new predictions.
    svc = make_service(lambda s, e, st: pd.Series(dtype=float), max_stale=1)
    svc.engine.start(START)
    pre = svc.run_cycle(START + 30)  # n == 0: warm-start is allowed before minute 1 arrives
    assert pre is not None
    initial_ts = svc.registry.get_sample_value(
        "pas_forecast_last_success_timestamp_seconds", {"lane": "lane-a"})
    assert initial_ts == float(START + 30)

    assert svc.run_cycle(START + 120) is None  # n == 2, empty Prometheus response -> invalid
    assert svc.registry.get_sample_value(
        "pas_forecast_last_success_timestamp_seconds", {"lane": "lane-a"}) == initial_ts
    assert svc.registry.get_sample_value(
        "pas_predicted_rps", {"lane": "lane-a", "model": "last"}) == 10.0

    assert svc.run_cycle(START + 150) is None  # 2nd invalid cycle > max_stale -> withdrawn
    assert "pas_predicted_rps{" not in generate_latest(svc.registry).decode()
    assert svc.registry.get_sample_value(
        "pas_forecast_last_success_timestamp_seconds", {"lane": "lane-a"}) == initial_ts


def test_live_linear_uses_subminute_prometheus_history_and_withdraws_on_gap(monkeypatch):
    now = START + 5
    latest_available = START
    source_age = 0

    def query_range(self, query, start, end, step):
        assert query == "sum(live_rps)"
        assert step == 15 and end - start == 165
        return pd.Series(
            {pd.Timestamp(t, unit="s"): 30 + (t - START) / 15
             for t in range(int(start), int(end) + 1, int(step))
             if t <= latest_available and t != START - 30}, dtype=float
        ).to_frame()

    monkeypatch.setattr("pas.prometheus.Prometheus.query_range", query_range)
    def query_value(self, query, at):
        assert query == "min(timestamp(live_counter))"
        if source_age is None:
            raise PrometheusError("Prometheus unavailable")
        return at - source_age

    monkeypatch.setattr("pas.prometheus.Prometheus.query_value", query_value)
    settings = Settings(model="linear", query="sum(live_rps)", live_horizon_seconds=45,
                        observation_timestamp_query="min(timestamp(live_counter))")
    app = create_app(settings)
    service = app.state.service
    client = TestClient(app)
    result = service.run_cycle(now)
    assert result is not None
    assert client.get("/readyz").status_code == 200
    body = client.get("/forecast").json()
    assert body["forecast_rps"] == [31.0, 32.0, 33.0]
    assert body["observed_samples"] == 11
    assert body["step_seconds"] == 15
    assert body["forecast_ends_at"][-1] == pd.Timestamp(START + 45, unit="s").isoformat()
    assert service.registry.get_sample_value(
        "pas_predicted_rps", {"lane": "default", "model": "linear"}
    ) == pytest.approx(33.0)

    assert service.run_cycle(now + 15) is None
    assert client.get("/readyz").status_code == 503
    assert "pas_predicted_rps{" not in client.get("/metrics").text
    assert "pas_forecast_rps{" not in client.get("/metrics").text

    latest_available += 15
    assert service.run_cycle(now + 15) is not None
    source_age = 60  # Prometheus still evaluates a finite rate on a current query grid.
    assert service.run_cycle(now + 15) is None
    assert service.registry.get_sample_value(
        "pas_source_observation_timestamp_seconds", {"lane": "default"}
    ) == START + 15
    source_age = None
    assert service.run_cycle(now + 15) is None
    source_age = 10
    assert service.run_cycle(now + 15) is not None


def test_live_linear_rejects_insufficient_or_invalid_input():
    from pas.models.linear import LinearTrend

    model = LinearTrend()
    with pytest.raises(ValueError, match="insufficient"):
        model.predict(pd.Series([np.nan, 1.0, 2.0]), 4)
    with pytest.raises(ValueError, match="invalid"):
        model.predict(pd.Series([1.0, np.inf, 2.0]), 4)
    assert model.predict(pd.Series([10.0, 5.0, 0.0]), 2).tolist() == [0.0, 0.0]


def test_live_linear_settings_reject_replay_and_incompatible_timing():
    with pytest.raises(ValueError, match="multiples"):
        Settings(model="linear", live_horizon_seconds=50)
    with pytest.raises(ValueError, match="live observations"):
        Settings(model="linear", window_file="replay.json")
    with pytest.raises(ValueError, match="source observation timestamp"):
        Settings(model="linear", query="sum(custom_rps)")


def test_engine_rejects_invalid_forecast_outside_lead_window(monkeypatch):
    model = LastValue()
    monkeypatch.setattr(model, "predict", lambda *args, **kwargs: [1.0, 2.0, float("nan")])
    engine = Engine(model=model, fetch=prometheus_like({START: 42.0}), horizon=3, lead=(1, 2))
    with pytest.raises(ValueError, match="invalid forecast vector"):
        engine.step(START + 20)
