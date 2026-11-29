"""Data the healer reasons about. Telemetry is data, never an instruction."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Probe:
    """A direct health probe of one replica that bypasses HAProxy."""
    ok: bool
    latency_ms: float = 0.0
    workers: int = 0
    busy: int = 0
    waiting: int = 0
    error: str = ''


@dataclass(frozen=True)
class ServerView:
    """One HAProxy server slot as seen through the runtime API.

    ``replica`` names the upstream process behind the slot. Several slots can
    point at the same replica: a pool-extension slot reuses the replica with a
    second, separate outgoing source-port range.
    """
    name: str
    replica: str
    role: str                 # primary | scaled | pool-extension
    status: str               # UP, DOWN, MAINT, DRAIN, NOLB ...
    admin: str                # ready | drain | maint
    check: str
    weight: int
    scur: int
    qcur: int
    econ: int                 # cumulative connection errors
    eresp: int
    hrsp_5xx: int
    responses: int            # cumulative HTTP responses (all classes)
    rtime_ms: int             # HAProxy average response time (last 1024)
    pool_size: int = 0        # outgoing source ports available to this slot
    pool_used: int = -1       # -1 = not measurable (fail closed)
    direct: Optional[Probe] = None

    @property
    def serving(self) -> bool:
        return self.status.startswith('UP') and self.admin == 'ready'


@dataclass(frozen=True)
class ClientView:
    """Independent synthetic users measured outside HAProxy and the healer."""
    window_s: float
    requests: int
    success_rate: float
    p95_ms: float
    rps: float


@dataclass(frozen=True)
class Observation:
    time: float
    backend: str
    servers: dict
    client: ClientView
    max_replicas: int
    rate_limit: int = 0       # 0 = no session-rate limit
    error: str = ''
    elastic: bool = True      # False: a fixed set of backend slots (no new replicas)
    spares: tuple = ()        # idle slots that a fixed layout can promote

    @property
    def fresh(self) -> bool:
        return not self.error

    def replicas(self):
        return sorted({s.replica for s in self.servers.values()})


@dataclass(frozen=True)
class Finding:
    """One diagnosed fault with the evidence that supports it."""
    fault: str
    subject: str              # replica name, or 'backend'
    summary: str
    evidence: dict = field(default_factory=dict)
    confidence: float = 0.9
    actionable: bool = True   # False: no gateway-side repair can fix it

    @property
    def key(self):
        return (self.fault, self.subject)

    def json(self):
        return asdict(self)


@dataclass
class Attempt:
    action: str
    params: dict
    why: str
    started: float
    risk: str
    outcome: str = 'running'  # running | verified | failed | rolled_back | kept
    detail: str = ''
    finished: float = 0.0
    passes: int = 0
    persisting: int = 0
    before: dict = field(default_factory=dict)

    def json(self):
        return asdict(self)
