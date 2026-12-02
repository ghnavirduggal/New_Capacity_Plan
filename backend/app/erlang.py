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

# Hard ceiling to protect the API from absurd inputs.
MAX_AGENTS = 10_000


def traffic_intensity(calls: float, aht_seconds: float, interval_seconds: float) -> float:
    """Offered load in Erlangs."""
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    if calls < 0 or aht_seconds < 0:
        raise ValueError("calls and aht_seconds must be non-negative")
    return calls * aht_seconds / interval_seconds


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
    while n <= MAX_AGENTS:
        sl = service_level(n, a, aht_seconds, sl_seconds)
        if sl >= sl_target:
            return StaffingResult(
                agents=n,
                traffic=a,
                service_level=sl,
                asa_seconds=average_speed_of_answer(n, a, aht_seconds),
                occupancy=a / n,
                prob_wait=erlang_c(n, a),
            )
        n += 1
    raise ValueError(f"Required staffing exceeds {MAX_AGENTS} agents; check inputs")
