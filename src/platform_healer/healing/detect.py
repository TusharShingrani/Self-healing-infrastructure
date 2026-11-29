"""Differential diagnosis over a short window of observations.

Each detector names one fault and the evidence that supports it. Detectors
deliberately disagree with HAProxy's own view where HAProxy cannot know the
cause: a server that HAProxy marks DOWN while the replica answers a direct probe
is not a dead replica, and an error storm that a shallow health check cannot
see still counts. Secondary symptoms are suppressed so only the root cause is
planned against. Missing evidence never becomes a diagnosis or a "healthy".
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from .model import Finding


@dataclass(frozen=True)
class Thresholds:
    slo_p95_ms: float = 250.0
    slo_success: float = 0.98
    min_client_requests: int = 8
    error_ratio: float = 0.25
    peer_error_ratio: float = 0.05
    min_responses: int = 6
    slow_ms: float = 300.0
    slow_factor: float = 3.0
    saturation: float = 0.85
    port_used_ratio: float = 0.9
    window_s: float = 3.0


def client_breached(client, t):
    if client.requests < t.min_client_requests:
        return False
    return client.success_rate < t.slo_success or client.p95_ms > t.slo_p95_ms


def client_healthy(client, t):
    return (client.requests >= t.min_client_requests and client.success_rate >= t.slo_success
            and client.p95_ms <= t.slo_p95_ms)


def _baseline(history, now, window):
    """The newest observation at least ``window`` seconds older than ``now``."""
    for obs in reversed(history[:-1]):
        if now - obs.time >= window:
            return obs
    return history[0] if len(history) > 1 else None


def _replica_deltas(current, previous):
    """Per-replica response/5xx/connect-error deltas, summed over all slots."""
    deltas = {}
    for name, server in current.servers.items():
        old = previous.servers.get(name) if previous else None
        entry = deltas.setdefault(server.replica, {'responses': 0, 'errors_5xx': 0, 'connect_errors': 0})
        if old is None:
            continue
        # A reset/replaced slot gives no trustworthy delta: skip it.
        if server.responses < old.responses or server.econ < old.econ:
            continue
        entry['responses'] += server.responses - old.responses
        entry['errors_5xx'] += server.hrsp_5xx - old.hrsp_5xx
        entry['connect_errors'] += server.econ - old.econ
    return deltas


def _by_replica(obs):
    groups = {}
    for server in obs.servers.values():
        groups.setdefault(server.replica, []).append(server)
    return groups


def diagnose(history, t=Thresholds()):
    """Return the root-cause findings for the newest observation in ``history``."""
    if not history:
        return [Finding('telemetry_unavailable', 'backend', 'No observation yet', actionable=False)]
    current = history[-1]
    if not current.fresh:
        return [Finding('telemetry_unavailable', 'backend', 'Telemetry unreadable: ' + current.error,
                        {'error': current.error}, actionable=False)]
    previous = _baseline(history, current.time, t.window_s)
    deltas = _replica_deltas(current, previous)
    groups = _by_replica(current)
    findings = []

    # Replica-level evidence ------------------------------------------------
    probe_latency = {}
    for replica, slots in groups.items():
        probe = next((s.direct for s in slots if s.direct is not None), None)
        if probe and probe.ok:
            probe_latency[replica] = probe.latency_ms
    error_ratios = {}
    for replica, d in deltas.items():
        if d['responses'] >= t.min_responses:
            error_ratios[replica] = d['errors_5xx'] / d['responses']

    for replica, slots in groups.items():
        probe = next((s.direct for s in slots if s.direct is not None), None)
        managed = [s for s in slots if s.admin != 'maint']
        if not managed:
            continue  # deliberately out of rotation; the owning repair tracks it
        down = [s for s in managed if s.status.startswith('DOWN')]
        d = deltas.get(replica, {})

        # Outgoing source-port exhaustion: HAProxy cannot open connections
        # although the replica itself answers directly.
        measured = [s for s in managed if s.pool_used >= 0 and s.pool_size > 0]
        if probe and probe.ok and measured and len(measured) == len(managed):
            size = sum(s.pool_size for s in measured)
            used = sum(min(s.pool_used, s.pool_size) for s in measured)
            symptoms = d.get('connect_errors', 0) > 0 or bool(down)
            if used >= t.port_used_ratio * size and symptoms:
                findings.append(Finding(
                    'source_port_exhaustion', replica,
                    f'{used}/{size} outgoing source ports in use toward {replica}; HAProxy connect errors '
                    f'while the replica answers a direct probe',
                    {'ports_used': used, 'ports_total': size, 'connect_errors': d.get('connect_errors', 0),
                     'slots_down': [s.name for s in down], 'direct_probe_ms': round(probe.latency_ms, 1)},
                    0.9))
                continue

        if down and len(down) == len(managed):
            if probe is not None and not probe.ok:
                findings.append(Finding(
                    'replica_down', replica,
                    f'{replica} fails HAProxy health checks and a direct probe ({probe.error or "no answer"})',
                    {'check': down[0].check, 'direct_probe': probe.error or 'failed'}, 0.95))
            elif probe is not None:
                findings.append(Finding(
                    'health_check_mismatch', replica,
                    f'HAProxy marks {replica} DOWN but it answers directly and no port pressure is measured',
                    {'check': down[0].check}, 0.5, actionable=False))
            continue

        if probe is not None and not probe.ok:
            findings.append(Finding(
                'replica_down', replica, f'{replica} stopped answering direct probes ({probe.error})',
                {'direct_probe': probe.error, 'haproxy_status': managed[0].status}, 0.8))
            continue

        ratio = error_ratios.get(replica)
        clean_peer = any(v < t.peer_error_ratio for k, v in error_ratios.items() if k != replica)
        if ratio is not None and ratio >= t.error_ratio and clean_peer:
            findings.append(Finding(
                'error_storm', replica,
                f'{replica} returns 5xx for {ratio:.0%} of requests while its shallow health check passes',
                {'error_ratio': round(ratio, 3), 'responses': d['responses'], 'errors_5xx': d['errors_5xx'],
                 'health_check': managed[0].check}, 0.9))
            continue

        latency = probe_latency.get(replica)
        peers = [v for k, v in probe_latency.items() if k != replica]
        if latency is not None and peers:
            reference = median(peers)
            if latency >= t.slow_ms and latency >= t.slow_factor * max(reference, 1.0):
                findings.append(Finding(
                    'slow_replica', replica,
                    f'{replica} answers in {latency:.0f} ms against a peer median of {reference:.0f} ms',
                    {'probe_ms': round(latency, 1), 'peer_median_ms': round(reference, 1),
                     'haproxy_rtime_ms': managed[0].rtime_ms}, 0.85))

    # Port exhaustion toward several replicas at once is one backend-wide
    # problem: repairing one replica at a time would funnel all traffic into
    # the single new pool and exhaust it too.
    ports = [f for f in findings if f.fault == 'source_port_exhaustion']
    if len(ports) >= 2:
        findings = [f for f in findings if f.fault != 'source_port_exhaustion']
        used = sum(f.evidence['ports_used'] for f in ports)
        total = sum(f.evidence['ports_total'] for f in ports)
        findings.append(Finding(
            'source_port_exhaustion', 'backend',
            f'{used}/{total} outgoing source ports in use toward {len(ports)} replicas; HAProxy marks servers DOWN '
            f'or fails connects while every replica answers a direct probe',
            {'ports_used': used, 'ports_total': total,
             'replicas': {f.subject: {'used': f.evidence['ports_used'], 'total': f.evidence['ports_total']} for f in ports},
             'connect_errors': sum(f.evidence['connect_errors'] for f in ports)}, 0.9))

    # Shared dependency: every serving replica fails the same way. Draining or
    # restarting replicas cannot fix it and would only remove capacity.
    serving = [r for r, slots in groups.items() if any(s.serving for s in slots)]
    failing = [r for r in serving if error_ratios.get(r, 0) >= t.error_ratio]
    if len(serving) >= 2 and len(failing) == len(serving):
        findings = [f for f in findings if f.fault != 'error_storm']
        findings.append(Finding(
            'shared_dependency_failure', 'backend',
            f'All {len(serving)} serving replicas return 5xx at a similar rate: the common cause is behind them',
            {'error_ratios': {r: round(error_ratios[r], 3) for r in failing}}, 0.8, actionable=False))

    local = [f for f in findings if f.subject != 'backend']
    if not local and not any(f.fault == 'shared_dependency_failure' for f in findings):
        probes = []
        for slots in groups.values():
            probe = next((s.direct for s in slots if s.direct is not None), None)
            if probe and probe.ok and any(s.serving for s in slots):
                probes.append(probe)
        workers = sum(p.workers for p in probes)
        demand = sum(p.busy + p.waiting for p in probes)
        if probes and workers and client_breached(current.client, t) and demand >= t.saturation * workers \
                and sum(p.waiting for p in probes) > 0:
            findings.append(Finding(
                'capacity_saturation', 'backend',
                f'{demand} concurrent requests against {workers} upstream workers; users see '
                f'p95 {current.client.p95_ms:.0f} ms',
                {'demand': demand, 'workers': workers, 'replicas': len(probes),
                 'client_p95_ms': round(current.client.p95_ms, 1),
                 'client_success': round(current.client.success_rate, 4)}, 0.85))

    if not findings and client_breached(current.client, t):
        findings.append(Finding(
            'unexplained_degradation', 'backend',
            'Users see degraded service but no supported fault signature matches',
            {'client_success': round(current.client.success_rate, 4),
             'client_p95_ms': round(current.client.p95_ms, 1)}, 0.3, actionable=False))
    return findings
