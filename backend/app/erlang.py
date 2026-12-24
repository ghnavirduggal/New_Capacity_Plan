"""Erlang C queueing maths for contact-centre staffing.

All times are in seconds unless stated otherwise.

Definitions
-----------
traffic intensity (A, Erlangs) = calls * AHT / interval_length
P(wait)  = Erlang C(N, A)
SL(T)    = 1 - P(wait) * exp(-(N - A) * T / AHT)
ASA      = P(wait) * AHT / (N - A)
occupancy = A / N
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

# Up to here Erlang B is walked agent by agent. Larger teams use the same formulas through the
# incomplete gamma function, whose cost does not grow with the team, so no volume is refused
# (owner decision, docs/specs/0005).
MAX_WALK = 10_000
# Beyond this many agents at once the queue is lost in the rounding of the workload.
WORKLOAD_ONLY = 1e9


class TooManyAgents(ValueError):
    """The workload is not a finite number. main.py answers a plan's own calculation with 422 and
    this text; roll-ups leave the plan out and name it (B21-10)."""

    def __init__(self) -> None:
        super().__init__("The volume or the AHT is too large to be a number the plan can work with: check the forecast for a "
                         "mistyped figure.")


def _stirling_gap(a: float, w: float) -> float:
    """w - a ln w + ln Gamma(a) for a large ``a``, without the cancellation of the three terms."""
    d = (w - a) / a
    return a * (d - math.log1p(d)) + 0.5 * math.log(2 * math.pi / a) + 1 / (12 * a)


def _erlang_b_large(traffic: float, n: int) -> float:
    """Erlang B(n) = Poisson pmf(n) / cdf(n) for more than MAX_WALK agents."""
    from scipy.special import gammaincc

    cdf = float(gammaincc(n + 1.0, traffic))
    if cdf < 1e-280:
        return 1.0 - n / traffic                  # far too few agents: the overflow is lost
    # ln pmf = n ln a - a - ln Gamma(n) - ln n
    return min(math.exp(-_stirling_gap(float(n), traffic) - math.log(n)) / cdf, 1.0)


def traffic_intensity(calls: float, aht_seconds: float, interval_seconds: float) -> float:
    """Offered load in Erlangs."""
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    if calls < 0 or aht_seconds < 0:
        raise ValueError("calls and aht_seconds must be non-negative")
    a = calls * aht_seconds / interval_seconds
    if math.isinf(a):
        raise TooManyAgents()
    return a


@lru_cache(maxsize=65536)
def erlang_c(agents: int, traffic: float) -> float:
    """Probability that an arriving contact has to wait.

    Uses the numerically stable Erlang B recursion:
        B(0) = 1,  B(n) = A*B(n-1) / (n + A*B(n-1))
        C(N) = N*B / (N - A*(1 - B))
    """
    if traffic <= 0:
        return 0.0
    if agents <= traffic:
        return 1.0
    if agents > MAX_WALK:
        b = _erlang_b_large(traffic, agents)
        return min(agents * b / (agents - traffic * (1 - b)), 1.0)
    b = 1.0
    for n in range(1, agents + 1):
        b = traffic * b / (n + traffic * b)
    return agents * b / (agents - traffic * (1 - b))


def service_level(agents: int, traffic: float, aht_seconds: float, target_seconds: float) -> float:
    """Fraction of contacts answered within ``target_seconds``."""
    if traffic <= 0:
        return 1.0
    if agents <= traffic:
        return 0.0
    pw = erlang_c(agents, traffic)
    return max(0.0, 1.0 - pw * math.exp(-(agents - traffic) * target_seconds / aht_seconds))


def average_speed_of_answer(agents: int, traffic: float, aht_seconds: float) -> float:
    """Mean wait in seconds across all contacts (inf if the queue is unstable)."""
    if traffic <= 0:
        return 0.0
    if agents <= traffic:
        return math.inf
    return erlang_c(agents, traffic) * aht_seconds / (agents - traffic)


@dataclass(frozen=True)
class StaffingResult:
    agents: int
    traffic: float
    service_level: float
    asa_seconds: float
    occupancy: float
    prob_wait: float


def required_agents(
    calls: float,
    aht_seconds: float,
    interval_seconds: float,
    sl_target: float,
    sl_seconds: float,
    max_occupancy: float = 1.0,
    min_agents: int = 0,
) -> StaffingResult:
    """Smallest number of agents meeting the service-level target and occupancy cap.

    ``sl_target`` and ``max_occupancy`` are fractions (0.8 = 80%).
    """
    if not 0 < sl_target < 1:
        raise ValueError("sl_target must be between 0 and 1 (exclusive)")
    if not 0 < max_occupancy <= 1:
        raise ValueError("max_occupancy must be in (0, 1]")
    if sl_seconds < 0:
        raise ValueError("sl_seconds must be non-negative")

    a = traffic_intensity(calls, aht_seconds, interval_seconds)
    if a == 0:
        n = max(0, min_agents)
        return StaffingResult(n, 0.0, 1.0, 0.0, 0.0, 0.0)

    # Start at the smallest stable size that also respects the occupancy cap.
    n = max(min_agents, math.floor(a) + 1, math.ceil(a / max_occupancy - 1e-9))
    if n > MAX_WALK:
        return _required_large(n, a, aht_seconds, sl_target, sl_seconds)
    # Walk up one agent at a time, advancing the Erlang B recursion by one step each time
    # (review RA5-1): the same numbers as service_level / erlang_c / average_speed_of_answer
    # (same operations in the same order), in O(n) total instead of a fresh O(n) recursion
    # at every step (O(n^2), ~2 min of CPU for one worst-case request before).
    b = 1.0
    for k in range(1, n + 1):
        b = a * b / (k + a * b)
    while True:
        pw = n * b / (n - a * (1 - b))           # Erlang C(n); n > a here
        sl = max(0.0, 1.0 - pw * math.exp(-(n - a) * sl_seconds / aht_seconds))
        if sl >= sl_target:
            return StaffingResult(
                agents=n,
                traffic=a,
                service_level=sl,
                asa_seconds=pw * aht_seconds / (n - a),
                occupancy=a / n,
                prob_wait=pw,
            )
        n += 1
        if n > MAX_WALK:
            return _required_large(n, a, aht_seconds, sl_target, sl_seconds)
        b = a * b / (n + a * b)


def _required_large(floor_n: int, a: float, aht_seconds: float, sl_target: float, sl_seconds: float) -> StaffingResult:
    """required_agents from ``floor_n`` (> MAX_WALK) up: gallop and bisect, as the service level
    only rises with agents."""
    if a > WORKLOAD_ONLY:
        return StaffingResult(floor_n, a, 1.0, 0.0, a / floor_n, 0.0)
    lo, hi, step = floor_n - 1, floor_n, 1
    while service_level(hi, a, aht_seconds, sl_seconds) < sl_target:
        lo, hi, step = hi, hi + step, step * 2
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if service_level(mid, a, aht_seconds, sl_seconds) >= sl_target:
            hi = mid
        else:
            lo = mid
    return StaffingResult(hi, a, service_level(hi, a, aht_seconds, sl_seconds),
                          average_speed_of_answer(hi, a, aht_seconds), a / hi, erlang_c(hi, a))


# ---------------------------------------------------------------------------
# Erlang A (M/M/N+M): Erlang C plus customer abandonment
# ---------------------------------------------------------------------------
#
# Callers arrive at rate lambda, are handled at rate mu = 1/AHT by N agents, and each
# waiting caller hangs up after an exponentially distributed patience with mean
# 1/theta seconds. Unlike Erlang C the queue is always stable (callers leave), so
# fewer agents than the offered load still give a finite queue.
#
# With x = N*mu/theta and y = lambda/theta (dimensionless), the stationary
# probabilities of the queue states relative to "all N agents busy, nobody waiting"
# are t_k = prod_{i=1..k} y/(x+i), and
#
#   S  = sum_k t_k        = x e^y y^-x  gamma(x, y)        (lower incomplete gamma)
#   M  = sum_k k t_k      = (y - x) S + x                  (mean queue, scaled)
#   E  = Erlang B(N, a)   (a = lambda/mu, the offered load in Erlangs)
#   D  = (1 - E) + E S    (normaliser)
#
#   P(wait)     = E S / D
#   P(abandon)  = E (M / y) / D                    (= theta E[queue] / lambda)
#
# A caller who finds k waiting reaches an agent after V = sum of exponential phases
# with rates N mu + j theta (j = k..0); e^{-theta V} ~ Beta(x, k+1). Mixing over k gives
# the density of theta V among waiting callers: x e^{-x s} e^{y (1 - e^{-s})}, so the
# share answered within T (they must still be there: e^{-theta V}) is, with tau = theta T,
#
#   J(tau) = x [H(x+1, y) - e^{y (1 - e^{-tau}) - tau (x+1)} H(x+1, y e^{-tau})]
#   H(a, w) = e^w w^-a gamma(a, w) = sum_k w^k / (a (a+1) ... (a+k))
#
#   SL(T)   = answered within T / offered = ((1 - E) + E J(theta T)) / D
#   ASA     = mean wait of answered callers
#           = (1/theta) E I / ((1 - E) + E J(inf)),  I = int_0^inf s x e^{-(x+1)s + y(1-e^{-s})} ds
#   occupancy = a (1 - P(abandon)) / N            (only answered calls occupy agents)
#
# Everything is evaluated in log space (series when y < x + 1, otherwise the
# continued fraction for the upper incomplete gamma), so large teams or very long
# patience neither overflow nor lose precision. As patience grows (theta -> 0) the
# results tend to Erlang C. References: Palm (1943); Garnett, Mandelbaum & Reiman,
# "Designing a call center with impatient customers" (2002); Mandelbaum & Zeltyn,
# "The M/M/n+G queue: summary of performance measures".

_TINY = 1e-300
_EPS = 1e-16


def _logaddexp(p: float, q: float) -> float:
    if p == -math.inf:
        return q
    if q == -math.inf:
        return p
    hi, lo = (p, q) if p >= q else (q, p)
    return hi + math.log1p(math.exp(lo - hi))


def _log_h(a: float, w: float) -> float:
    """log H(a, w) = log(e^w w^-a gamma(a, w)) for a > 0, w >= 0."""
    if w <= 0:
        return -math.log(a)
    if a > MAX_WALK:
        from scipy.special import gammainc

        p = float(gammainc(a, w))
        if p > 1e-280:
            return _stirling_gap(a, w) + math.log(p)
    if w < a + 1.0:
        # Series sum_k w^k / (a)_(k+1): every ratio w/(a+k) < 1, so terms only shrink.
        term = 1.0 / a
        total = term
        k = 0
        while True:
            k += 1
            term *= w / (a + k)
            total += term
            if term <= total * _EPS:
                return math.log(total)
    # Continued fraction (modified Lentz) for the upper incomplete gamma Gamma(a, w).
    b = w + 1.0 - a
    c = 1.0 / _TINY
    d = 1.0 / b
    h = d
    i = 0
    while i < 1_000_000:
        i += 1
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < _TINY:
            d = _TINY
        c = b + an / c
        if abs(c) < _TINY:
            c = _TINY
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            break
    log_q = -w + a * math.log(w) - math.lgamma(a) + math.log(h)   # regularised Q(a, w)
    q = math.exp(log_q)
    return w - a * math.log(w) + math.lgamma(a) + (math.log1p(-q) if q < 1.0 else -math.inf)


def _log_sm(x: float, y: float) -> tuple[float, float]:
    """(log S, log M): S = sum_k t_k, M = sum_k k t_k with t_k = prod_{i<=k} y/(x+i)."""
    if y < x + 1.0 and (x <= MAX_WALK or x - y > 20 * math.sqrt(x)):
        # Direct series, both sums from the same terms (no cancellation in M).
        term, s, m, k = 1.0, 1.0, 0.0, 0
        while True:
            k += 1
            term *= y / (x + k)
            s += term
            m += k * term
            if term * (k + 1) <= _EPS * (m if m > s else s):
                return math.log(s), (math.log(m) if m > 0 else -math.inf)
    log_s = math.log(x) + _log_h(x, y)
    if y <= x:                                    # large teams near balance
        m = x - (x - y) * math.exp(log_s)
        return log_s, (math.log(m) if m > 0 else -math.inf)
    # M = (y - x) S + x, both terms positive here (y > x).
    return log_s, _logaddexp(math.log(y - x) + log_s, math.log(x))


def _log_j(x: float, y: float, tau: float) -> float:
    """log J(tau): scaled share of waiting callers answered within theta*T = tau."""
    if tau <= 0:
        return -math.inf
    l_inf = math.log(x) + _log_h(x + 1.0, y)
    if math.isinf(tau):
        return l_inf
    z = y * math.exp(-tau)
    l_rest = math.log(x) + y * (-math.expm1(-tau)) - tau * (x + 1.0) + _log_h(x + 1.0, z)
    diff = l_rest - l_inf
    if diff >= 0:
        return -math.inf
    return l_inf + math.log1p(-math.exp(diff))


def _gauss_legendre(n: int) -> list[tuple[float, float]]:
    """Nodes and weights on [-1, 1] (Newton iteration on the Legendre polynomial)."""
    out = []
    for i in range(1, n + 1):
        z = math.cos(math.pi * (i - 0.25) / (n + 0.5))
        pp = 1.0
        for _ in range(100):
            p1, p2 = 1.0, 0.0
            for j in range(1, n + 1):
                p1, p2 = ((2 * j - 1) * z * p1 - (j - 1) * p2) / j, p1
            pp = n * (z * p1 - p2) / (z * z - 1.0)
            z_new = z - p1 / pp
            done = abs(z_new - z) < 1e-15
            z = z_new
            if done:
                break
        out.append((z, 2.0 / ((1.0 - z * z) * pp * pp)))
    return out


_GL = _gauss_legendre(12)


def _log_i(x: float, y: float) -> float:
    """log I, I = int_0^inf s x exp(-(x+1)s + y(1 - e^-s)) ds (scaled waiting time of
    answered callers). The log-integrand is concave, so it is integrated numerically
    around its single peak (Gauss-Legendre panels, scaled to avoid overflow)."""
    lx = math.log(x)

    def f(s: float) -> float:  # log integrand
        return lx + math.log(s) - (x + 1.0) * s - y * math.expm1(-s)

    def slope(s: float) -> float:
        return 1.0 / s - (x + 1.0) + y * math.exp(-s)

    hi = 1.0
    while slope(hi) > 0:
        hi *= 2.0
    lo = hi / 2.0
    while slope(lo) <= 0:
        lo /= 2.0
    for _ in range(200):                     # bisection for the peak
        mid = 0.5 * (lo + hi)
        if slope(mid) > 0:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-13 * hi:
            break
    peak = 0.5 * (lo + hi)
    top = f(peak)
    width = 1.0 / math.sqrt(1.0 / peak ** 2 + y * math.exp(-peak))
    left, step = peak, width
    while True:
        cand = left - step
        if cand <= 0:
            left = 0.0
            break
        left = cand
        if f(left) < top - 50:
            break
        step *= 2.0
    right, step = peak, width
    while True:
        right += step
        if f(right) < top - 50:
            break
        step *= 2.0
    panels = 32
    h = (right - left) / panels
    total = 0.0
    for p in range(panels):
        mid = left + (p + 0.5) * h
        for node, weight in _GL:
            s = mid + 0.5 * h * node
            if s > 0:
                total += weight * math.exp(f(s) - top)
    total *= 0.5 * h
    return top + math.log(total) if total > 0 else -math.inf


@dataclass(frozen=True)
class ErlangAResult:
    agents: int
    traffic: float
    service_level: float     # answered within T / offered
    asa_seconds: float       # mean wait of answered callers (inf if nobody is answered)
    occupancy: float         # answered workload / agents
    prob_wait: float
    prob_abandon: float


def _erlang_b_list(traffic: float, upto: int, start: list[float] | None = None) -> list[float]:
    """Erlang B for 0..upto agents (B(0) = 1), extending ``start`` if given."""
    b = start if start is not None else [1.0]
    prev, append = b[-1], b.append
    for n in range(len(b), upto + 1):
        prev = traffic * prev / (n + traffic * prev)
        append(prev)
    return b


def _erlang_a_core(n: int, a: float, aht: float, patience: float, target_seconds: float, e_b: float,
                   with_asa: bool = True) -> ErlangAResult:
    if a <= 0:
        return ErlangAResult(n, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
    if n <= 0:
        return ErlangAResult(0, a, 0.0, math.inf, 0.0, 1.0, 1.0)
    if e_b <= 0.0:
        # Erlang B underflowed: so many agents that nobody waits.
        return ErlangAResult(n, a, 1.0, 0.0, a / n, 0.0, 0.0)
    x = n * patience / aht            # N mu / theta
    y = a * patience / aht            # lambda / theta
    l_e = math.log(e_b)
    l_1me = math.log1p(-e_b) if e_b < 1.0 else -math.inf
    l_s, l_m = _log_sm(x, y)
    l_d = _logaddexp(l_1me, l_e + l_s)
    p_wait = min(math.exp(l_e + l_s - l_d), 1.0)
    p_ab = min(math.exp(l_e + l_m - math.log(y) - l_d), 1.0)
    tau = target_seconds / patience
    sl_num = _logaddexp(l_1me, l_e + _log_j(x, y, tau)) if tau > 0 else l_1me
    sl = min(max(math.exp(sl_num - l_d) if sl_num > -math.inf else 0.0, 0.0), 1.0)
    asa = math.nan
    if with_asa:
        l_ans = _logaddexp(l_1me, l_e + _log_j(x, y, math.inf))
        asa = math.exp(math.log(patience) + l_e + _log_i(x, y) - l_ans) if l_ans > -math.inf else math.inf
    return ErlangAResult(n, a, sl, asa, min(a * (1.0 - p_ab) / n, 1.0), p_wait, p_ab)


def erlang_a(agents: int, traffic: float, aht_seconds: float, patience_seconds: float,
             target_seconds: float, with_asa: bool = True) -> ErlangAResult:
    """Erlang A measures for ``agents`` agents facing ``traffic`` Erlangs whose callers
    hang up after ``patience_seconds`` on average (exponential patience).

    ``with_asa=False`` skips the ASA integral (the costliest part; ``asa_seconds`` is
    then NaN) for callers that do not show it. Results are memoised: a plan's intervals
    repeat the same figures often (the supply and required staffing points, roll-ups)."""
    if patience_seconds <= 0:
        raise ValueError("patience_seconds must be positive")
    if aht_seconds <= 0:
        raise ValueError("aht_seconds must be positive")
    n = max(int(agents), 0)
    return _erlang_a_cached(n, float(traffic), float(aht_seconds), float(patience_seconds),
                            max(float(target_seconds), 0.0), bool(with_asa))


_B_LISTS: dict[float, tuple[float, ...]] = {}
# Last answer per set of targets: (traffic, agents), the next search's first guess only.
_LAST_ANSWER: dict[tuple, tuple[float, int]] = {}


def _erlang_b(traffic: float, n: int) -> float:
    """Erlang B(n) for ``traffic``, from a per-traffic table that only grows (tables are
    replaced, never changed in place, so concurrent calculations cannot see half-built
    ones)."""
    if n > MAX_WALK:
        return _erlang_b_large(traffic, n)
    t = _B_LISTS.get(traffic)
    if t is None or len(t) <= n:
        t = tuple(_erlang_b_list(traffic, max(n + 4, (len(t) * 3) // 2 if t else 0), list(t) if t else None))
        if len(_B_LISTS) > 1024:        # about 80 MB when full at 2,000 agents
            _B_LISTS.clear()
        _B_LISTS[traffic] = t
    return t[n]


@lru_cache(maxsize=65536)
def _erlang_a_cached(n: int, traffic: float, aht: float, patience: float, target: float,
                     with_asa: bool) -> ErlangAResult:
    e_b = _erlang_b(traffic, n) if traffic > 0 else 0.0
    return _erlang_a_core(n, traffic, aht, patience, target, e_b, with_asa=with_asa)


def required_agents_a(
    calls: float,
    aht_seconds: float,
    interval_seconds: float,
    sl_target: float,
    sl_seconds: float,
    patience_seconds: float,
    max_abandon: float | None = None,
    max_occupancy: float = 1.0,
    min_agents: int = 0,
    with_asa: bool = True,
) -> ErlangAResult:
    """Smallest number of agents meeting the service-level target, the abandon target
    (``max_abandon``, a fraction; None = no target) and the occupancy cap, under Erlang A.

    Each test passes from some number of agents upwards (service level rises, abandon
    and occupancy fall as agents are added), so the answer is found by galloping from a
    first guess (the Erlang C answer, usually within a few agents) and bisecting. Lower
    bound: answered calls >= SL target x offered and answered workload <= cap x agents,
    so N >= offered load x SL target / cap. ``with_asa=False`` leaves the ASA of the
    answer out (NaN): the plan engine never shows it. Memoised on the arguments.
    """
    return _required_agents_a(float(calls), float(aht_seconds), float(interval_seconds), float(sl_target),
                              float(sl_seconds), float(patience_seconds),
                              None if max_abandon is None else float(max_abandon), float(max_occupancy),
                              int(min_agents), bool(with_asa))


@lru_cache(maxsize=65536)
def _required_agents_a(calls: float, aht_seconds: float, interval_seconds: float, sl_target: float, sl_seconds: float,
                       patience_seconds: float, max_abandon: float | None, max_occupancy: float, min_agents: int,
                       with_asa: bool) -> ErlangAResult:
    if not 0 < sl_target < 1:
        raise ValueError("sl_target must be between 0 and 1 (exclusive)")
    if not 0 < max_occupancy <= 1:
        raise ValueError("max_occupancy must be in (0, 1]")
    if sl_seconds < 0:
        raise ValueError("sl_seconds must be non-negative")
    if patience_seconds <= 0:
        raise ValueError("patience_seconds must be positive")
    if max_abandon is not None and not 0 < max_abandon < 1:
        raise ValueError("max_abandon must be between 0 and 1 (exclusive)")

    a = traffic_intensity(calls, aht_seconds, interval_seconds)
    if a == 0:
        return ErlangAResult(max(0, min_agents), 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)

    def ok(n: int) -> bool:
        r = _erlang_a_cached(n, a, aht_seconds, patience_seconds, sl_seconds, False)
        return (r.service_level >= sl_target and r.occupancy <= max_occupancy + 1e-12
                and (max_abandon is None or r.prob_abandon <= max_abandon))

    floor_n = max(min_agents, 1, math.floor(a * sl_target / max_occupancy - 1e-9))
    if a > WORKLOAD_ONLY:
        n = max(min_agents, math.ceil(a / max_occupancy))
        return ErlangAResult(n, a, 1.0, 0.0, a / n, 0.0, 0.0)
    # First guess (it only speeds the search up; the answer is the same whatever the
    # guess): the last answer for the same targets scaled by the traffic (consecutive
    # intervals of a plan differ a little), else Erlang C's answer (closed form).
    key = (aht_seconds, interval_seconds, sl_target, sl_seconds, patience_seconds, max_abandon, max_occupancy)
    last = _LAST_ANSWER.get(key)
    if last is not None and last[0] > 0:
        guess = int(round(last[1] * a / last[0]))
    else:
        guess = required_agents(calls, aht_seconds, interval_seconds, sl_target, sl_seconds, max_occupancy).agents
    guess = max(guess, floor_n)
    if ok(guess):
        hi, step = guess, 1
        while True:                            # hi passes: gallop down to a failing lo
            lo = hi - step
            if lo < floor_n:
                lo = floor_n - 1               # below the bound nothing passes
                break
            if not ok(lo):
                break
            hi, step = lo, step * 2
    else:
        lo, step = guess, 1
        while True:                            # lo fails: gallop up to a passing hi
            hi = lo + step
            if ok(hi):
                break
            lo, step = hi, step * 2
    while hi - lo > 1:                         # lo fails (or is below the bound), hi passes
        mid = (lo + hi) // 2
        if ok(mid):
            hi = mid
        else:
            lo = mid
    if len(_LAST_ANSWER) > 4096:
        _LAST_ANSWER.clear()
    _LAST_ANSWER[key] = (a, hi)
    # Memoised: without ASA this is the result ok(hi) computed, and the plan engine's
    # abandon rate at the required staffing finds it again.
    return _erlang_a_cached(hi, a, aht_seconds, patience_seconds, sl_seconds, with_asa)
