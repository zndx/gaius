"""Long-only paper book: shrunk covariance, capped weights, a cost band.

Cash is an asset with zero expected return. A name cap stops one
headline from becoming the book. The no-trade decision compares the
utility gain of the proposed weights with a declared round-trip cost
times the L1 turnover. Inside that band the book does not move.
"""

from __future__ import annotations

import numpy as np

CASH = "CASH"
BOOK_BP = 10_000
NAME_CAP = 0.25
NOVEL_CAP = 0.05
RISK_AVERSION = 3.0
ROUND_TRIP = 0.001  # 10 bp, charged on L1 turnover

GURU_OPT = (
    "Portfolio optimizer failed.\n"
    "  Guru: #PF.00000004.OPTFAIL\n"
    "  The book was not marked."
)


def sample_moments(returns: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Annualized mean and a covariance shrunk toward scaled identity.

    ``returns`` is T x N daily simple returns, assets only (no cash).
    """
    arr = np.asarray(returns, dtype=float)
    if arr.ndim != 2 or arr.shape[0] < 20 or arr.shape[1] < 1:
        raise RuntimeError(
            f"{GURU_OPT}\n  need at least 20 days and one name, got {arr.shape}"
        )
    daily = arr.mean(axis=0)
    grand = float(daily.mean())
    # James-Stein toward the cross-section so one noisy name does not dominate.
    mu_daily = 0.5 * daily + 0.5 * grand
    mu = mu_daily * 252.0
    sigma, shrink = _shrink_cov(arr)
    sigma = sigma * 252.0
    return mu, sigma, shrink


def _shrink_cov(returns: np.ndarray) -> tuple[np.ndarray, float]:
    """Ledoit-Wolf toward a scaled identity. Result is symmetric and PD."""
    t_count, n_count = returns.shape
    centered = returns - returns.mean(axis=0, keepdims=True)
    sample = (centered.T @ centered) / t_count
    mu_var = float(np.trace(sample) / n_count)
    target = mu_var * np.eye(n_count)
    delta = float(np.sum((sample - target) ** 2))
    squared = centered ** 2
    pi_mat = (squared.T @ squared) / t_count - sample ** 2
    pi = float(np.sum(pi_mat))
    gamma = float(np.sum(np.diag(pi_mat)))
    kappa = (pi - gamma) / (t_count * delta) if delta > 1e-18 else 1.0
    shrink = float(np.clip(kappa, 0.0, 1.0))
    cov = (1.0 - shrink) * sample + shrink * target
    floor = float(np.linalg.eigvalsh(cov).min())
    if floor < 1e-10:
        cov = cov + (1e-8 - floor) * np.eye(n_count)
    return cov, shrink


def with_cash(
    mu: np.ndarray, sigma: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Append a cash asset: zero excess return, negligible variance."""
    n_count = mu.shape[0]
    mu_c = np.zeros(n_count + 1)
    mu_c[:n_count] = mu
    cov = np.zeros((n_count + 1, n_count + 1))
    cov[:n_count, :n_count] = sigma
    cov[-1, -1] = 1e-8
    return mu_c, cov


def utility(weights: np.ndarray, mu: np.ndarray, sigma: np.ndarray, lam: float) -> float:
    return float(weights @ mu - 0.5 * lam * weights @ sigma @ weights)


def project_capped(raw: np.ndarray, caps: np.ndarray) -> np.ndarray:
    """Project onto w >= 0, w <= caps, sum w = 1.

    Excess over a cap is handed to cash, which is the last asset and
    must have cap 1. A book whose caps cannot sum to 1 fails.
    """
    v = np.asarray(raw, dtype=float).copy()
    cap = np.asarray(caps, dtype=float)
    if cap.sum() < 1.0 - 1e-9 or cap[-1] < 1.0 - 1e-9:
        raise RuntimeError(f"{GURU_OPT}\n  caps cannot fund the book: {cap.tolist()}")
    for _ in range(40):
        v = np.clip(v, 0.0, cap)
        gap = 1.0 - float(v.sum())
        if abs(gap) < 1e-10:
            return v
        if gap > 0:
            room = cap - v
            free = room > 1e-12
            if not np.any(free):
                break
            v[free] += gap * room[free] / room[free].sum()
        else:
            positive = v > 1e-12
            positive[-1] = True
            take = v[positive].sum()
            if take <= 1e-12:
                break
            v[positive] += gap * v[positive] / take
    v = np.clip(v, 0.0, cap)
    v[-1] += 1.0 - float(v.sum())
    return np.clip(v, 0.0, cap)


def optimize(
    mu: np.ndarray,
    sigma: np.ndarray,
    w0: np.ndarray,
    caps: np.ndarray,
    *,
    lam: float = RISK_AVERSION,
    cost: float = ROUND_TRIP,
) -> tuple[np.ndarray, str, float]:
    """Return (weights, 'trade'|'hold', l1 of the move or of the band)."""
    start = project_capped(np.asarray(w0, dtype=float), caps)
    weights = start.copy()
    step = 0.2
    best = start
    best_score = utility(start, mu, sigma, lam) - cost * float(np.abs(start - start).sum())
    for _ in range(60):
        grad = mu - lam * (sigma @ weights)
        grad = grad - cost * np.sign(weights - start)
        cand = project_capped(weights + step * grad, caps)
        score = utility(cand, mu, sigma, lam) - cost * float(np.abs(cand - start).sum())
        if score >= best_score - 1e-15:
            best, best_score, weights = cand, score, cand
        else:
            step *= 0.5
            if step < 1e-4:
                break
    gain = utility(best, mu, sigma, lam) - utility(start, mu, sigma, lam)
    turnover = float(np.abs(best - start).sum())
    toll = cost * turnover
    if gain <= toll + 1e-9:
        band = (max(gain, 0.0) / cost) if cost > 0 else 0.0
        return start, "hold", band
    return best, "trade", turnover


def to_basis_points(weights: np.ndarray, symbols: list[str]) -> list[tuple[str, int]]:
    """Integer basis points summing to 10000. Residual lands on cash."""
    if symbols[-1] != CASH:
        raise RuntimeError(f"{GURU_OPT}\n  cash must be the last asset")
    raw = [int(round(float(w) * BOOK_BP)) for w in weights]
    raw[-1] += BOOK_BP - sum(raw)
    if raw[-1] < 0 or any(bp < 0 for bp in raw):
        raise RuntimeError(f"{GURU_OPT}\n  basis points left the simplex: {raw}")
    if sum(raw) != BOOK_BP:
        raise RuntimeError(f"{GURU_OPT}\n  basis points sum {sum(raw)}")
    return list(zip(symbols, raw, strict=True))


def risk_contributions(weights: np.ndarray, sigma: np.ndarray, symbols: list[str]) -> list[tuple[str, float]]:
    """Share of portfolio variance by name. Cash included."""
    port = float(weights @ sigma @ weights)
    if port <= 1e-18:
        return [(s, 0.0) for s in symbols]
    marginal = sigma @ weights
    shares = weights * marginal / port
    order = sorted(zip(symbols, shares, strict=True), key=lambda it: -it[1])
    return [(s, float(v)) for s, v in order]
