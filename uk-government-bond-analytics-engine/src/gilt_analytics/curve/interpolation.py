"""Pure-Python curve interpolation primitives (linear, log-linear DF, natural cubic spline)."""

from __future__ import annotations

import bisect
import math
from typing import List, Sequence, Tuple

from gilt_analytics.errors import CurveBootstrapError


def _validate_knots(xs: Sequence[float], ys: Sequence[float]) -> Tuple[List[float], List[float]]:
    if len(xs) != len(ys) or len(xs) < 2:
        raise CurveBootstrapError("Interpolator requires at least 2 matching (x, y) knots.")
    x_list = [float(x) for x in xs]
    y_list = [float(y) for y in ys]
    for i in range(len(x_list) - 1):
        if x_list[i + 1] <= x_list[i]:
            raise CurveBootstrapError(
                f"Curve knots must be strictly increasing; found {x_list[i]} >= {x_list[i + 1]}."
            )
    return x_list, y_list


class LinearInterpolator:
    """Piecewise-linear interpolator with flat boundary extrapolation."""

    def __init__(self, xs: Sequence[float], ys: Sequence[float]) -> None:
        self.xs, self.ys = _validate_knots(xs, ys)

    def __call__(self, x: float) -> float:
        x = float(x)
        if x <= self.xs[0]:
            return self.ys[0]
        if x >= self.xs[-1]:
            return self.ys[-1]
        idx = bisect.bisect_right(self.xs, x) - 1
        x0, x1 = self.xs[idx], self.xs[idx + 1]
        y0, y1 = self.ys[idx], self.ys[idx + 1]
        w = (x - x0) / (x1 - x0)
        return y0 + w * (y1 - y0)


class LogLinearDiscountInterpolator:
    """Interpolates log(discount_factor) linearly in time, anchored at t=0 -> DF=1."""

    def __init__(self, times: Sequence[float], discount_factors: Sequence[float]) -> None:
        ts, dfs = _validate_knots(times, discount_factors)
        for df in dfs:
            if df <= 0.0:
                raise CurveBootstrapError(f"Discount factors must be strictly positive, got {df}.")
        if ts[0] > 0.0:
            ts = [0.0] + ts
            dfs = [1.0] + dfs
        self.ts = ts
        self.log_dfs = [math.log(df) for df in dfs]

    def discount_factor(self, t: float) -> float:
        t = float(t)
        if t <= 0.0:
            return 1.0
        if t >= self.ts[-1]:
            # Extrapolate with last forward rate
            t0, t1 = self.ts[-2], self.ts[-1]
            slope = (self.log_dfs[-1] - self.log_dfs[-2]) / (t1 - t0)
            return math.exp(self.log_dfs[-1] + slope * (t - t1))
        idx = bisect.bisect_right(self.ts, t) - 1
        t0, t1 = self.ts[idx], self.ts[idx + 1]
        l0, l1 = self.log_dfs[idx], self.log_dfs[idx + 1]
        w = (t - t0) / (t1 - t0)
        return math.exp(l0 + w * (l1 - l0))


class NaturalCubicSplineInterpolator:
    """C2 natural cubic spline with flat extrapolation outside the knot domain."""

    def __init__(self, xs: Sequence[float], ys: Sequence[float]) -> None:
        self.xs, self.ys = _validate_knots(xs, ys)
        n = len(self.xs)
        if n == 2:
            slope = (self.ys[1] - self.ys[0]) / (self.xs[1] - self.xs[0])
            self._a = [self.ys[0]]
            self._b = [slope]
            self._c = [0.0]
            self._d = [0.0]
            return

        h = [self.xs[i + 1] - self.xs[i] for i in range(n - 1)]
        # Solve tridiagonal system for second derivatives (natural boundary: c_0 = c_{n-1} = 0)
        alpha = [0.0] * n
        for i in range(1, n - 1):
            alpha[i] = (
                3.0 / h[i] * (self.ys[i + 1] - self.ys[i])
                - 3.0 / h[i - 1] * (self.ys[i] - self.ys[i - 1])
            )

        l = [1.0] + [0.0] * (n - 1)
        mu = [0.0] * n
        z = [0.0] * n
        for i in range(1, n - 1):
            l[i] = 2.0 * (self.xs[i + 1] - self.xs[i - 1]) - h[i - 1] * mu[i - 1]
            mu[i] = h[i] / l[i]
            z[i] = (alpha[i] - h[i - 1] * z[i - 1]) / l[i]

        l[n - 1] = 1.0
        c = [0.0] * n
        b = [0.0] * (n - 1)
        d = [0.0] * (n - 1)
        for j in range(n - 2, -1, -1):
            c[j] = z[j] - mu[j] * c[j + 1]
            b[j] = (self.ys[j + 1] - self.ys[j]) / h[j] - h[j] * (c[j + 1] + 2.0 * c[j]) / 3.0
            d[j] = (c[j + 1] - c[j]) / (3.0 * h[j])

        self._a = self.ys[:-1]
        self._b = b
        self._c = c[:-1]
        self._d = d

    def __call__(self, x: float) -> float:
        x = float(x)
        if x <= self.xs[0]:
            return self.ys[0]
        if x >= self.xs[-1]:
            return self.ys[-1]
        idx = bisect.bisect_right(self.xs, x) - 1
        idx = min(idx, len(self._a) - 1)
        dx = x - self.xs[idx]
        return self._a[idx] + dx * (self._b[idx] + dx * (self._c[idx] + dx * self._d[idx]))
