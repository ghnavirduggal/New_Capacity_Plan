"""Erlang A (M/M/N+M, exponential patience) checked against independent references.

The oracle below does not use the incomplete-gamma formulas of app.erlang: it builds
the birth-death chain's stationary distribution term by term in 60-digit decimal
arithmetic and follows a tagged caller through the queue (served when every caller
ahead has gone and an agent frees up, lost if their own patience runs out first) by
uniformisation of that small Markov chain, which only adds positive terms.
"""

import math
import time
from decimal import Decimal, getcontext

import pytest

from app.erlang import (
    MAX_WALK,
    average_speed_of_answer,
    erlang_a,
    erlang_c,
    required_agents,
    required_agents_a,
    service_level,
)

getcontext().prec = 60


def oracle(n: int, a: float, aht: float, patience: float, t: float) -> dict:
    """Exact M/M/n+M measures by direct summation (Decimal)."""
    mu, th = Decimal(1) / Decimal(repr(aht)), Decimal(1) / Decimal(repr(patience))
    lam = Decimal(repr(a)) * mu
    a_d = lam / mu
    # Stationary distribution, unnormalised: pi_j = a^j / j! (j <= n), then
    # pi_{n+k} = pi_{n+k-1} * lam / (n mu + k theta).
    pi = [Decimal(1)]
    for j in range(1, n + 1):
        pi.append(pi[-1] * a_d / j)
    below = sum(pi[:n], Decimal(0))
    queue = [pi[n]]
    k = 0
    while True:
        k += 1
        queue.append(queue[-1] * lam / (n * mu + k * th))
        if queue[-1] < Decimal("1e-45") * queue[0] and k > 5:
            break
    z = below + sum(queue, Decimal(0))
    kmax = len(queue) - 1
    # Tagged caller with j callers ahead: moves on at rate r_j = n mu + j theta (an agent
    # frees up or someone ahead hangs up), hangs up at rate theta. u_j(t) = P(answered by t).
    rate = [n * mu + j * th for j in range(kmax + 1)]
    served = []
    mean_wait = []
    for j in range(kmax + 1):
        p, w = Decimal(1), Decimal(0)
        for i in range(j + 1):
            p *= rate[i] / (rate[i] + th)
            w += 1 / (rate[i] + th)
        served.append(p)
        mean_wait.append(p * w)   # E[wait ; answered]: phases are Exp(r + theta) given survival
    # Uniformisation for u_j(T): states 0..kmax (callers ahead), "answered", "lost".
    big = rate[-1] + th
    tt = Decimal(repr(t))
    u = [Decimal(0)] * (kmax + 1)          # P(answered within m jumps)
    done = Decimal(1)                       # answered state's own value
    poisson = (-big * tt).exp()
    total = [poisson * x for x in u]
    m = 0
    while True:
        m += 1
        u = [(rate[j] / big) * (u[j - 1] if j else done) + (1 - (rate[j] + th) / big) * u[j] for j in range(kmax + 1)]
        poisson *= big * tt / m
        total = [total[j] + poisson * u[j] for j in range(kmax + 1)]
        if m > big * tt + 40 and poisson < Decimal("1e-50"):
            break
    answered = below + sum(queue[j] * served[j] for j in range(kmax + 1))
    within = below + sum(queue[j] * total[j] for j in range(kmax + 1))
    return {
        "prob_wait": float(sum(queue, Decimal(0)) / z),
        "prob_abandon": float(1 - answered / z),
        "service_level": float(within / z),
        "asa_seconds": float(sum(queue[j] * mean_wait[j] for j in range(kmax + 1)) / answered),
    }


CASES = [
    # agents, Erlangs, AHT s, patience s, SL threshold s
    (10, 8.0, 180.0, 90.0, 20.0),
    (5, 6.0, 300.0, 200.0, 30.0),      # overloaded: more work than agents, the queue is still stable
    (20, 18.0, 240.0, 600.0, 15.0),
    (19, 16.6667, 300.0, 120.0, 20.0),  # the Help page example
    (3, 1.2, 60.0, 15.0, 10.0),
    (12, 11.5, 420.0, 45.0, 60.0),
]


@pytest.mark.parametrize("n,a,aht,patience,t", CASES)
def test_matches_independent_exact_computation(n, a, aht, patience, t):
    got = erlang_a(n, a, aht, patience, t)
    want = oracle(n, a, aht, patience, t)
    for key, value in want.items():
        assert getattr(got, key) == pytest.approx(value, rel=1e-8, abs=1e-11), key


def test_hand_checked_patience_equals_handling_time():
    # When patience = AHT (theta = mu) a waiting caller leaves at rate mu, exactly like a
    # caller being handled, so the number in the system is Poisson(a) (as in M/M/inf).
    # 1 agent, a = 1 Erlang:
    #   P(wait)     = P(N >= 1)            = 1 - e^-1          = 0.632121
    #   P(abandon)  = E[(N - 1)+] / a      = (1 - 1 + e^-1) / 1 = 0.367879
    #   SL(T = 0)   = answered at once     = P(N = 0) = e^-1    = 0.367879
    #   occupancy   = a (1 - P(abandon))/1 = 1 - e^-1           = 0.632121
    r = erlang_a(1, 1.0, 100.0, 100.0, 0.0)
    assert r.prob_wait == pytest.approx(1 - math.exp(-1), rel=1e-12)
    assert r.prob_abandon == pytest.approx(math.exp(-1), rel=1e-12)
    assert r.service_level == pytest.approx(math.exp(-1), rel=1e-12)
    assert r.occupancy == pytest.approx(1 - math.exp(-1), rel=1e-12)
    # 3 agents, a = 2: P(wait) = P(N >= 3) = 1 - e^-2 (1 + 2 + 2) = 1 - 5 e^-2 = 0.323324
    # E[(N - 3)+] = E[N] - 3 + sum_{j<3} (3 - j) P(N = j) = 2 - 3 + e^-2 (3 + 4 + 2) = 9 e^-2 - 1
    # P(abandon) = (9 e^-2 - 1) / 2 = 0.108941
    r = erlang_a(3, 2.0, 240.0, 240.0, 0.0)
    assert r.prob_wait == pytest.approx(1 - 5 * math.exp(-2), rel=1e-12)
    assert r.prob_abandon == pytest.approx((9 * math.exp(-2) - 1) / 2, rel=1e-12)


def test_help_page_worked_example():
    # 100 calls per half hour, AHT 300 s -> a = 100 x 300 / 1800 = 16.67 Erlangs; 80% in 20 s.
    c = required_agents(100, 300, 1800, 0.8, 20)
    a_ = required_agents_a(100, 300, 1800, 0.8, 20, patience_seconds=120)
    assert c.agents == 21
    assert a_.agents == 19
    assert a_.service_level >= 0.8 and erlang_a(18, a_.traffic, 300, 120, 20).service_level < 0.8
    assert a_.prob_abandon == pytest.approx(0.0604, abs=5e-4)
    # The Erlang C staffing (21), with the same callers' patience, loses about 3% of them
    # and answers 91% within 20 s: Erlang C overstates the queue when callers hang up.
    at_c = erlang_a(21, a_.traffic, 300, 120, 20)
    assert at_c.prob_abandon == pytest.approx(0.0297, abs=5e-4)
    assert at_c.service_level == pytest.approx(0.9145, abs=5e-4)
    # A 3% abandon ceiling needs more agents than the SL target alone (21 > 19; 20 agents lose 4.3%).
    capped = required_agents_a(100, 300, 1800, 0.8, 20, 120, max_abandon=0.03)
    assert capped.agents == 21 and capped.prob_abandon <= 0.03
    assert erlang_a(20, a_.traffic, 300, 120, 20).prob_abandon > 0.03


@pytest.mark.parametrize("n,a,aht,t", [(14, 10.0, 180.0, 20.0), (21, 16.67, 300.0, 20.0), (55, 50.0, 240.0, 30.0),
                                       (110, 100.0, 300.0, 20.0)])
def test_tends_to_erlang_c_as_patience_grows(n, a, aht, t):
    c_sl, c_asa, c_pw = service_level(n, a, aht, t), average_speed_of_answer(n, a, aht), erlang_c(n, a)
    for patience, tol in ((1e6, 2e-3), (1e8, 2e-5), (1e10, 2e-7)):
        r = erlang_a(n, a, aht, patience, t)
        assert r.service_level == pytest.approx(c_sl, abs=tol)
        assert r.prob_wait == pytest.approx(c_pw, abs=tol)
        assert r.asa_seconds == pytest.approx(c_asa, rel=tol * 10)
        assert r.prob_abandon < tol * 5


@pytest.mark.parametrize("calls,aht,patience,occ", [(100, 300, 120, 1.0), (40, 180, 30, 0.85), (500, 420, 300, 0.9),
                                                    (8, 600, 60, 0.85), (2000, 240, 90, 0.85), (100, 300, 1e7, 1.0)])
def test_requirement_never_above_erlang_c(calls, aht, patience, occ):
    c = required_agents(calls, aht, 1800, 0.8, 20, max_occupancy=occ)
    a_ = required_agents_a(calls, aht, 1800, 0.8, 20, patience, max_occupancy=occ)
    assert a_.agents <= c.agents
    assert a_.service_level >= 0.8 and a_.occupancy <= occ + 1e-12
    # Smallest such number: one agent fewer misses a target.
    if a_.agents > 1:
        r = erlang_a(a_.agents - 1, a_.traffic, aht, patience, 20)
        assert r.service_level < 0.8 or r.occupancy > occ


@pytest.mark.parametrize("a,aht,patience,t", [(30.0, 300.0, 120.0, 20.0), (8.0, 180.0, 20.0, 30.0), (60.0, 240.0, 900.0, 10.0)])
def test_monotone_in_agents(a, aht, patience, t):
    prev = None
    for n in range(1, int(a * 2) + 5):
        r = erlang_a(n, a, aht, patience, t)
        assert 0 <= r.service_level <= 1 and 0 <= r.prob_abandon <= 1 and 0 <= r.occupancy <= 1
        if prev is not None:
            assert r.service_level >= prev.service_level - 1e-12
            assert r.prob_abandon <= prev.prob_abandon + 1e-12
            assert r.prob_wait <= prev.prob_wait + 1e-12
            assert r.occupancy <= prev.occupancy + 1e-12
            assert r.asa_seconds <= prev.asa_seconds + 1e-9
        prev = r


def test_large_centre_is_stable_and_fast():
    start = time.perf_counter()
    for n, a in ((1000, 950.0), (1000, 1100.0), (5000, 4900.0), (MAX_WALK, 9800.0)):
        r = erlang_a(n, a, 300.0, 120.0, 20.0)
        for v in (r.service_level, r.prob_abandon, r.prob_wait, r.occupancy, r.asa_seconds):
            assert math.isfinite(v) and v >= 0
    req = required_agents_a(1000 * 1800 / 300, 300, 1800, 0.8, 20, 120, max_abandon=0.02, max_occupancy=0.9)
    assert 900 < req.agents <= required_agents(1000 * 1800 / 300, 300, 1800, 0.8, 20, max_occupancy=0.9).agents
    assert req.prob_abandon <= 0.02
    assert time.perf_counter() - start < 2.0
    # Very long patience at scale (the Erlang C limit) stays finite and close to Erlang C.
    r = erlang_a(1030, 1000.0, 300.0, 1e9, 20.0)
    assert r.service_level == pytest.approx(service_level(1030, 1000.0, 300.0, 20.0), abs=1e-4)


@pytest.mark.parametrize("a", [300.0, 3000.0, 9900.0])
@pytest.mark.parametrize("extra", [-100, -5, 0, 5, 60, 400])
def test_the_large_team_method_gives_the_walked_figures(monkeypatch, a, extra):
    """Spec 0005: above MAX_WALK agents the same formulas are read from the incomplete gamma function."""
    from app import erlang

    n = int(a) + extra
    b = erlang._erlang_b(a, n)
    assert erlang._erlang_b_large(a, n) == pytest.approx(b, rel=1e-9)
    walked = erlang._erlang_a_core(n, a, 300.0, 120.0, 20.0, b)
    monkeypatch.setattr(erlang, "MAX_WALK", 20)
    large = erlang._erlang_a_core(n, a, 300.0, 120.0, 20.0, b)
    for f in ("service_level", "prob_abandon", "prob_wait", "asa_seconds"):
        assert getattr(large, f) == pytest.approx(getattr(walked, f), rel=1e-5, abs=1e-6), f


@pytest.mark.parametrize("calls", [5000, 20000, 58000])
def test_large_teams_need_the_same_agents_as_the_walk(monkeypatch, calls):
    from app import erlang

    walked = required_agents(calls, 300, 1800, 0.8, 20, 1.0)
    monkeypatch.setattr(erlang, "MAX_WALK", 10)
    assert required_agents(calls, 300, 1800, 0.8, 20, 1.0).agents == walked.agents


def test_any_finite_volume_is_sized_quickly():
    start = time.perf_counter()
    for calls in (6.1e4, 1e6, 1e8, 1e10, 1e60):
        for occ in (0.85, 1.0):
            r = required_agents(calls, 300, 1800, 0.8, 20, occ)
            q = required_agents_a(calls, 300, 1800, 0.8, 20, 120, max_abandon=0.05, max_occupancy=occ, with_asa=False)
            assert r.agents >= r.traffic and r.service_level >= 0.8 and r.occupancy <= occ + 1e-9
            assert q.agents <= r.agents and q.service_level >= 0.8 and q.prob_abandon <= 0.05
    # One agent fewer misses the target.
    r = required_agents(1e6, 300, 1800, 0.8, 20, 1.0)
    assert service_level(r.agents - 1, r.traffic, 300, 20) < 0.8 <= r.service_level
    assert time.perf_counter() - start < 2.0


def test_edge_cases():
    assert erlang_a(5, 0.0, 300, 120, 20).service_level == 1.0
    r = erlang_a(0, 5.0, 300, 120, 20)
    assert r.service_level == 0.0 and r.prob_abandon == 1.0 and math.isinf(r.asa_seconds)
    assert required_agents_a(0, 300, 1800, 0.8, 20, 120).agents == 0
    # Fewer agents than Erlangs: Erlang C cannot cope, Erlang A gives a finite answer.
    r = erlang_a(8, 10.0, 300, 60, 20)
    assert math.isfinite(r.asa_seconds) and 0 < r.prob_abandon < 1


@pytest.mark.parametrize("kwargs", [{"sl_target": 1.0}, {"sl_target": 0}, {"max_occupancy": 0}, {"sl_seconds": -1},
                                    {"patience_seconds": 0}, {"patience_seconds": -5}, {"max_abandon": 0},
                                    {"max_abandon": 1.0}])
def test_invalid_inputs(kwargs):
    base = dict(calls=10, aht_seconds=300, interval_seconds=1800, sl_target=0.8, sl_seconds=20, patience_seconds=120)
    base.update(kwargs)
    with pytest.raises(ValueError):
        required_agents_a(**base)


# ---------------------------------------------------------------------------
# Round 4
# ---------------------------------------------------------------------------

def test_erlang_a_can_need_more_agents_than_erlang_c_when_patience_is_short():
    # R4-8: service level = answered within T / ALL offered, so callers who hang up before the
    # threshold count as misses. With patience shorter than the threshold Erlang A can need MORE
    # agents than Erlang C (Help and ARCHITECTURE say so).
    # 100 calls / 30 min, AHT 120 s (6.67 Erlangs), 95% in 60 s, patience 5 s: C 10, A 11
    # (Erlang A's service level at 10 agents is 94.22% < 95%).
    c = required_agents(100, 120, 1800, 0.95, 60)
    a_ = required_agents_a(100, 120, 1800, 0.95, 60, 5)
    assert (c.agents, a_.agents) == (10, 11)
    assert erlang_a(10, a_.traffic, 120, 5, 60).service_level == pytest.approx(0.9422, abs=5e-5)
    # 2,000 calls / 30 min, AHT 30 s, 95% in 20 s, patience 0.5 s: C 37, A 39.
    assert required_agents(2000, 30, 1800, 0.95, 20).agents == 37
    assert required_agents_a(2000, 30, 1800, 0.95, 20, 0.5).agents == 39


@pytest.mark.parametrize("seed", range(4))
def test_requirement_search_matches_a_linear_scan(seed):
    # R4-7 changed the search (first guess = Erlang C's answer, gallop either way, memoised):
    # it must still return the smallest number of agents meeting every target.
    import random

    rnd = random.Random(seed)
    for _ in range(60):
        calls, aht = rnd.uniform(1, 800), rnd.uniform(20, 900)
        sl, t = rnd.uniform(0.5, 0.95), rnd.choice([0.0, 10.0, 20.0, 60.0])
        patience = rnd.choice([0.5, 5.0, 30.0, 120.0, 600.0, 1e6])
        occ = rnd.choice([0.7, 0.85, 1.0])
        ab = rnd.choice([None, 0.01, 0.05, 0.2])
        got = required_agents_a(calls, aht, 1800, sl, t, patience, ab, occ).agents
        a = calls * aht / 1800
        n = 1
        while True:
            r = erlang_a(n, a, aht, patience, t, with_asa=False)
            if r.service_level >= sl and r.occupancy <= occ + 1e-12 and (ab is None or r.prob_abandon <= ab):
                break
            n += 1
        assert got == n, (calls, aht, sl, t, patience, occ, ab)


def test_asa_can_be_skipped_without_changing_anything_else():
    full = erlang_a(21, 18.0, 300, 120, 20)
    lite = erlang_a(21, 18.0, 300, 120, 20, with_asa=False)
    assert math.isnan(lite.asa_seconds) and math.isfinite(full.asa_seconds)
    assert (lite.service_level, lite.prob_abandon, lite.occupancy) == (full.service_level, full.prob_abandon, full.occupancy)
    r = required_agents_a(1200, 300, 3600, 0.8, 20, 120, with_asa=False)
    assert math.isnan(r.asa_seconds) and r.agents == required_agents_a(1200, 300, 3600, 0.8, 20, 120).agents


def test_erlang_b_tables_are_capped():
    # One table per traffic, kept for the life of the process: at most about 1,000 (B03-15).
    from app import erlang
    erlang._B_LISTS.clear()
    for k in range(1500):
        erlang._erlang_b(1 + k / 1000, 3)
    assert len(erlang._B_LISTS) <= 1025
    assert erlang._erlang_b(2.0, 2) == pytest.approx(0.4)      # B(2 erlangs, 2) = 2 / (1 + 2 + 2)
