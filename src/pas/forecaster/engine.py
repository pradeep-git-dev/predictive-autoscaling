"""Forecasting logic of the live service, independent of HTTP and Prometheus.

Two clock modes:

* Free-running (no window file): history = the last `history_minutes` of observed load, on
  wall-clock time.
* Experiment (window file given): history = the trace minutes that precede the window
  (warm start) followed by what has been observed since the run was started with
  `POST /control/start`. Observed minute i is placed at trace time window_start + i, so models
  see one continuous series on the trace clock. Before the start, the forecast covers the first
  minutes of the window, which lets the predictive scaler pre-scale before load arrives.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from pas.models.base import Forecaster
from pas.policy import lead_target

#: fetch(start_epoch, end_epoch, step_seconds) -> Series indexed by UTC timestamp. Each value
#: must be the average RPS over the minute that ends at its timestamp.
Fetch = Callable[[float, float, float], pd.Series]


@dataclass
class ForecastResult:
    wall_time: float
    trace_time: pd.Timestamp
    forecast: np.ndarray
    predicted_rps: float
    last_observed: float | None
    history_minutes: int
    observed_minutes: int
    step_seconds: int = 60
    observation_timestamp: float | None = None

    def as_dict(self) -> dict:
        count_unit = "minutes" if self.step_seconds == 60 else "samples"
        return {
            "wall_time": self.wall_time,
            "trace_time": self.trace_time.isoformat(),
            "forecast_rps": [round(float(x), 3) for x in self.forecast],
            "predicted_rps": round(self.predicted_rps, 3),
            "last_observed_rps": None if self.last_observed is None
            else round(self.last_observed, 3),
            f"history_{count_unit}": self.history_minutes,
            f"observed_{count_unit}": self.observed_minutes,
            "step_seconds": self.step_seconds,
            "observation_timestamp": self.observation_timestamp,
            "forecast_ends_at": [
                (self.trace_time + pd.Timedelta(seconds=(h + 1) * self.step_seconds)).isoformat()
                for h in range(1, len(self.forecast) + 1)
            ],
        }


@dataclass
class Engine:
    model: Forecaster
    fetch: Fetch
    horizon: int = 10
    lead: tuple[int, int] = (2, 4)
    quantile: float | None = None
    history_minutes: int = 4320
    #: wait this long after a minute ends before reading it, so Prometheus has scraped it
    ingest_delay_seconds: float = 20.0
    warm_start: pd.Series | None = None
    anchor: float | None = field(default=None)
    live_step_seconds: int = 60
    live_history_samples: int | None = None
    fetch_observation_timestamp: Callable[[float], float] | None = None
    max_observation_age_seconds: int = 45

    @property
    def window_start(self) -> pd.Timestamp | None:
        if self.warm_start is None or self.warm_start.empty:
            return None
        return self.warm_start.index[-1] + pd.Timedelta(minutes=1)

    def start(self, at: float) -> None:
        """Mark wall-clock time `at` as the first second of the replay window."""
        if self.warm_start is None:
            raise ValueError("control/start needs a window file (PAS_WINDOW_FILE)")
        self.anchor = at

    def reset(self) -> None:
        self.anchor = None

    def _elapsed_minutes(self, now: float) -> int:
        if self.anchor is None:
            return 0
        return max(0, int((now - self.anchor - self.ingest_delay_seconds) // 60))

    # History -----------------------------------------------------------------------------
    def history(self, now: float) -> tuple[pd.Series, int]:
        """Return (history on the model's clock, number of observed minutes in it)."""
        if self.warm_start is None:
            step = self.live_step_seconds
            samples = self.live_history_samples or self.history_minutes
            end = math.floor((now - self.ingest_delay_seconds) / step) * step
            start = end - step * (samples - 1)
            obs = self.fetch(start, end, step)
            first = pd.Timestamp(start, unit="s")
            index = pd.date_range(first - pd.Timedelta(seconds=step), periods=samples,
                                  freq=pd.Timedelta(seconds=step))
            values = _align(obs, first, samples, step)
            return pd.Series(values, index=index), int(np.isfinite(values).sum())

        warm = self.warm_start
        n = self._elapsed_minutes(now)
        if self.anchor is None or n <= 0:
            return warm.iloc[-self.history_minutes:], 0
        obs = self.fetch(self.anchor + 60, self.anchor + 60 * n, 60)
        values = _align(obs, pd.Timestamp(self.anchor + 60, unit="s"), n)
        observed = pd.Series(values, index=pd.date_range(self.window_start, periods=n,
                                                         freq="min"))
        history = pd.concat([warm, observed]).iloc[-self.history_minutes:]
        return history, int(np.isfinite(values[-self.history_minutes:]).sum())

    # Forecast ----------------------------------------------------------------------------
    def step(self, now: float) -> ForecastResult:
        history, observed = self.history(now)
        if history.empty:
            raise ValueError("no history available yet")
        expects_live = self.warm_start is None or self._elapsed_minutes(now) > 0
        if expects_live and observed == 0:
            raise ValueError("no finite live observations available")
        observation_timestamp = None
        if self.fetch_observation_timestamp is not None:
            # A range query timestamps its evaluations, not the underlying scrape.
            end = (history.index[-1] - pd.Timestamp(0)).total_seconds() + self.live_step_seconds
            observation_timestamp = self.fetch_observation_timestamp(end)
            if not (now - self.max_observation_age_seconds <= observation_timestamp <= end):
                raise ValueError("live source observation is stale or invalid")
        forecast = np.asarray(self.model.predict(history, self.horizon, quantile=self.quantile))
        if (forecast.shape != (self.horizon,) or not np.isfinite(forecast).all()
                or (forecast < 0).any()):
            raise ValueError("model returned an invalid forecast vector")
        predicted = lead_target(forecast, self.lead)
        if not math.isfinite(predicted):
            raise ValueError("forecast produced non-finite predicted_rps")
        finite = history[np.isfinite(history)]
        return ForecastResult(
            wall_time=now,
            trace_time=history.index[-1],
            forecast=forecast,
            predicted_rps=predicted,
            last_observed=float(finite.iloc[-1]) if observed and len(finite) else None,
            history_minutes=len(history),
            observed_minutes=observed,
            observation_timestamp=observation_timestamp,
            step_seconds=self.live_step_seconds if self.warm_start is None else 60,
        )


def _align(obs: pd.Series, first: pd.Timestamp, n: int, step: int = 60) -> np.ndarray:
    """Align fetched samples to the time grid, filling absent values with NaN."""
    grid = pd.date_range(first, periods=n, freq=pd.Timedelta(seconds=step))
    if obs is None or obs.empty:
        return np.full(n, np.nan)
    obs = obs.copy()
    obs.index = pd.DatetimeIndex(obs.index).round("s")
    tolerance = pd.Timedelta(seconds=min(5, step / 3))
    return obs.reindex(grid, method="nearest", tolerance=tolerance).to_numpy(dtype=float)
