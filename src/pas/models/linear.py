"""Fit a local linear trend to the latest live observations."""

import numpy as np
import pandas as pd

from pas.models.base import Forecaster


class LinearTrend(Forecaster):
    name = "linear"

    def predict(self, history: pd.Series, horizon: int,
                quantile: float | None = None) -> np.ndarray:
        if quantile is not None:
            raise ValueError("linear trend supports point forecasts only")
        values = history.to_numpy(dtype=float)
        if np.isinf(values).any() or (values < 0).any():
            raise ValueError("live history contains invalid RPS")
        finite = np.isfinite(values)
        if not len(values) or not finite[-1]:
            raise ValueError("latest live observation is missing")
        if finite.sum() < max(3, (len(values) + 1) // 2):
            raise ValueError("insufficient live observations for linear regression")

        offsets = np.arange(1 - len(values), 1)
        slope, intercept = np.polyfit(offsets[finite], values[finite], deg=1)
        return np.maximum(0.0, intercept + slope * np.arange(1, horizon + 1))
