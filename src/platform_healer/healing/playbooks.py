"""Repair playbooks: reviewed code with computed, bounded parameters.

Each fault has a *ladder* of playbooks ordered from least to most disruptive.
A playbook states its preconditions, computes its parameters from the
evidence (never from free text), executes only through ``Actuator`` methods,
defines what verified recovery means, and knows how to undo itself.
Temporary repairs hold a *lease* and are reverted when the pressure that
justified them has gone.
"""
from __future__ import annotations

import math
from typing import Protocol

from .detect import client_healthy

RISK_ORDER = {'low': 0, 'medium': 1, 'high': 2}


class Actuator(Protocol):
    """The only effects the healer can have on its environment."""
    def set_state(self, slot: str, state: str) -> None: ...
    def restart_replica(self, replica: str) -> None: ...
    def replace_replica(self, replica: str) -> str: ...
    def add_replica(self) -> str: ...
    def remove_replica(self, replica: str) -> None: ...
    def extend_pool(self, replica: str, ports: int) -> str: ...
    def remove_slot(self, slot: str) -> None: ...


def slots_of(obs, replica):
    return [s for s in obs.servers.values() if s.replica == replica]


def serving_replicas(obs, exclude=()):
    return sorted({s.replica for s in obs.servers.values() if s.serving and s.replica not in exclude})


def probe_of(obs, replica):
    return next((s.direct for s in slots_of(obs, replica) if s.direct is not None), None)


class Playbook:
    name = ''
    title = ''
    risk = 'low'
    temporary = False          # holds a lease and is reverted later
    suppresses_refire = False  # the fault stays visible while mitigated
    keep_on_partial = False    # keep a partially effective change and escalate
    clears_fault = True        # False: the repair routes around a fault that persists
    deadline_s = 20.0
    settle_s = 2.0

    def check(self, finding, obs, ctx):
        return True, ''

    def plan(self, finding, obs, ctx):
        return {}, self.title

    def execute(self, actuator, finding, params, obs):
        raise NotImplementedError

    def verify(self, finding, obs, findings, ctx):
        """True = recovered, False = not yet. Deadline handling is the healer's."""
        still = any(f.key == finding.key for f in findings)
        return (not still) and client_healthy(obs.client, ctx['thresholds'])

    def rollback(self, actuator, attempt, obs):
        """Undo after failed verification. Return a description."""
        return 'Nothing to undo'

    # Lease hooks (temporary playbooks only)
    def release_ready(self, lease, obs, ctx):
        return False

    def release(self, actuator, lease, obs):
        """Return True when the temporary change is fully reverted."""
        return True


class RestartReplica(Playbook):
    name = 'restart_replica'
    title = 'Take the replica out of rotation, restart its process, return it when healthy'
    risk = 'low'

    def check(self, finding, obs, ctx):
        others = serving_replicas(obs, exclude={finding.subject})
        if not others:
            return False, 'No other replica is serving; restarting the last one would interrupt every user'
        if not slots_of(obs, finding.subject):
            return False, 'Replica is no longer in the backend'
        return True, f'{len(others)} other replica(s) keep serving during the restart'

    def plan(self, finding, obs, ctx):
        why = {'replica_down': 'The process stopped answering; a restart is the least disruptive way to restore capacity.',
               'error_storm': 'A shallow health check cannot see the errors, so HAProxy keeps routing to it. '
                              'Pull it out first, then restart it.'}.get(finding.fault, self.title)
        return {'replica': finding.subject}, why

    def execute(self, actuator, finding, params, obs):
        slots = [s.name for s in slots_of(obs, params['replica'])]
        for slot in slots:
            actuator.set_state(slot, 'maint')
        actuator.restart_replica(params['replica'])
        for slot in slots:
            actuator.set_state(slot, 'ready')
        return {'slots': slots}

    def rollback(self, actuator, attempt, obs):
        # A restart cannot be undone; keep the faulty replica out of rotation so
        # users stop hitting it while the next rung is tried.
        for slot in attempt.before.get('slots', []):
            if slot in obs.servers:
                actuator.set_state(slot, 'maint')
        return 'Replica left in maintenance so users stop reaching it'


class ReplaceReplica(Playbook):
    name = 'replace_replica'
    title = 'Start a fresh replica, add it to HAProxy, then retire the faulty one'
    risk = 'medium'
    deadline_s = 25.0

    def check(self, finding, obs, ctx):
        if not slots_of(obs, finding.subject):
            return False, 'Replica is no longer in the backend'
        if not obs.elastic:
            spares = [r for r in obs.spares if r != finding.subject]
            if not spares:
                return False, 'No idle spare backend is available'
            return True, f'Idle spare {spares[0]} is started and put in rotation before {finding.subject} is retired'
        return True, 'Fresh replica is started before the old one is removed'

    def plan(self, finding, obs, ctx):
        return {'replica': finding.subject}, ('The fault survives a restart, so it belongs to this instance. '
                                              'Replace it with a clean one.')

    def execute(self, actuator, finding, params, obs):
        new = actuator.replace_replica(params['replica'])
        return {'new_replica': new, 'old_replica': params['replica']}

    def verify(self, finding, obs, findings, ctx):
        new = ctx['attempt'].before.get('new_replica')
        fresh = any(s.serving for s in slots_of(obs, new))
        local = any(f.subject == new and f.fault in ('replica_down', 'error_storm') for f in findings)
        return fresh and not local and client_healthy(obs.client, ctx['thresholds'])

    def rollback(self, actuator, attempt, obs):
        new = attempt.before.get('new_replica')
        if new and slots_of(obs, new):
            actuator.remove_replica(new)
        return 'Removed the replacement replica'


class DrainReplica(Playbook):
    name = 'drain_replica'
    title = 'Drain the slow replica; restore it once direct probes are normal again'
    risk = 'low'
    temporary = True
    suppresses_refire = True
    clears_fault = False       # the replica stays slow; users are routed around it

    def check(self, finding, obs, ctx):
        others = serving_replicas(obs, exclude={finding.subject})
        if not others:
            return False, 'It is the only serving replica; draining it would be an outage'
        workers = sum((probe_of(obs, r).workers if probe_of(obs, r) else 0) for r in others)
        demand = sum((p.busy + p.waiting) for p in (probe_of(obs, r) for r in serving_replicas(obs)) if p)
        if workers and demand > workers:
            return False, f'Remaining replicas ({workers} workers) cannot absorb current demand ({demand})'
        return True, f'{len(others)} healthy replica(s) with {workers} workers absorb its share'

    def plan(self, finding, obs, ctx):
        return {'replica': finding.subject}, ('A slow replica drags the tail latency for every user it serves. '
                                              'Stop sending new requests to it while it recovers.')

    def execute(self, actuator, finding, params, obs):
        slots = [s.name for s in slots_of(obs, params['replica']) if s.admin == 'ready']
        for slot in slots:
            actuator.set_state(slot, 'drain')
        return {'slots': slots, 'replica': params['replica']}

    def verify(self, finding, obs, findings, ctx):
        slots = ctx['attempt'].before.get('slots', [])
        drained = all(obs.servers[s].admin == 'drain' for s in slots if s in obs.servers)
        return drained and client_healthy(obs.client, ctx['thresholds'])

    def release_ready(self, lease, obs, ctx):
        replica = lease['before']['replica']
        probe = probe_of(obs, replica)
        peers = [probe_of(obs, r) for r in serving_replicas(obs, exclude={replica})]
        peers = [p.latency_ms for p in peers if p and p.ok]
        if not probe or not probe.ok or not peers:
            return False
        t = ctx['thresholds']
        return probe.latency_ms < t.slow_ms and probe.latency_ms < t.slow_factor * max(sorted(peers)[len(peers) // 2], 1)

    def release(self, actuator, lease, obs):
        for slot in lease['before']['slots']:
            if slot in obs.servers:
                actuator.set_state(slot, 'ready')
        return True


class ScaleOut(Playbook):
    name = 'scale_out'
    title = 'Add replicas sized from measured demand; remove them when demand falls'
    risk = 'medium'
    temporary = True
    keep_on_partial = True
    deadline_s = 25.0

    def check(self, finding, obs, ctx):
        replicas = len(obs.replicas())
        if replicas >= obs.max_replicas:
            return False, f'Already at the approved maximum of {obs.max_replicas} replicas'
        return True, f'{obs.max_replicas - replicas} replica(s) of headroom under the approved maximum'

    def plan(self, finding, obs, ctx):
        e = finding.evidence
        replicas = max(e.get('replicas', 1), 1)
        per_replica = max(e['workers'] // replicas, 1)
        wanted = math.ceil(e['demand'] * 1.25 / per_replica)
        count = max(1, min(wanted - len(obs.replicas()), obs.max_replicas - len(obs.replicas())))
        capped = wanted - len(obs.replicas()) > count
        why = (f'Demand is {e["demand"]} concurrent requests for {e["workers"]} workers. With 25% headroom that '
               f'needs {wanted} replicas; adding {count}' + (f' (capped at the maximum of {obs.max_replicas})' if capped else '') + '.')
        return {'count': count, 'baseline_replicas': len(obs.replicas())}, why

    def execute(self, actuator, finding, params, obs):
        added = [actuator.add_replica() for _ in range(params['count'])]
        return {'added': added, 'baseline_replicas': params['baseline_replicas'],
                'workers_per_replica': max(finding.evidence['workers'] // max(finding.evidence.get('replicas', 1), 1), 1)}

    def release_ready(self, lease, obs, ctx):
        probes = [probe_of(obs, r) for r in obs.replicas()]
        demand = sum(p.busy + p.waiting for p in probes if p and p.ok)
        baseline = lease['before']['baseline_replicas'] * lease['before']['workers_per_replica']
        return demand <= 0.5 * baseline and client_healthy(obs.client, ctx['thresholds'])

    def release(self, actuator, lease, obs):
        remaining = False
        for replica in lease['before']['added']:
            slots = slots_of(obs, replica)
            if not slots:
                continue
            if any(s.admin == 'ready' for s in slots):
                for s in slots:
                    actuator.set_state(s.name, 'drain')
                remaining = True
            elif all(s.scur == 0 for s in slots):
                actuator.remove_replica(replica)
            else:
                remaining = True
        return not remaining


class ExtendPortPool(Playbook):
    name = 'extend_port_pool'
    title = 'Give HAProxy an additional outgoing source-port range toward the same replica(s)'
    risk = 'medium'
    temporary = True

    @staticmethod
    def targets(finding):
        replicas = finding.evidence.get('replicas')
        if replicas:
            return {r: v['total'] for r, v in sorted(replicas.items())}
        return {finding.subject: finding.evidence['ports_total']}

    def check(self, finding, obs, ctx):
        for replica in self.targets(finding):
            extensions = [s for s in slots_of(obs, replica) if s.role == 'pool-extension']
            if len(extensions) >= 2:
                return False, f'{replica} already has two pool extensions; the pressure looks unbounded'
            probe = probe_of(obs, replica)
            if not probe or not probe.ok:
                return False, f'{replica} does not answer directly; more ports cannot help it'
        return True, 'Every affected replica answers directly; only the outgoing port pool is exhausted'

    def plan(self, finding, obs, ctx):
        targets = self.targets(finding)
        ports = {r: max(32, min(128, 2 ** math.ceil(math.log2(max(total, 1) * 2)))) for r, total in targets.items()}
        names = ', '.join(targets)
        return {'ports': ports}, (
            f'All {finding.evidence["ports_total"]} outgoing source ports toward {names} are held, so new requests '
            f'fail before reaching healthy replicas. Adding a second range per replica needs no HAProxy restart.')

    def execute(self, actuator, finding, params, obs):
        slots = {}
        for replica, ports in params['ports'].items():
            slots[actuator.extend_pool(replica, ports)] = replica
        return {'slots': slots}

    def release_ready(self, lease, obs, ctx):
        replicas = set(lease['before']['slots'].values())
        primaries = [s for r in replicas for s in slots_of(obs, r) if s.role != 'pool-extension']
        return bool(primaries) and all(0 <= s.pool_used <= 0.5 * s.pool_size and s.status.startswith('UP')
                                       for s in primaries)

    def release(self, actuator, lease, obs):
        remaining = False
        for name in lease['before']['slots']:
            slot = obs.servers.get(name)
            if slot is None:
                continue
            if slot.admin == 'ready':
                actuator.set_state(name, 'drain')
                remaining = True
            elif slot.scur == 0:
                actuator.remove_slot(name)
            else:
                remaining = True
        return not remaining


class ExpandNamespacePortRange(Playbook):
    """The EduCloud gateway's qualified repair, sent as a signed intent to the root broker."""
    name = 'expand_namespace_port_range'
    title = "Expand the gateway namespace's outgoing port range through the root broker"
    risk = 'medium'
    deadline_s = 25.0

    def check(self, finding, obs, ctx):
        unhealthy = [r for r in ExtendPortPool.targets(finding) if not (probe_of(obs, r) and probe_of(obs, r).ok)]
        if unhealthy:
            return False, f'{", ".join(unhealthy)} does not answer directly; more ports cannot help'
        return True, ('Replicas answer directly. The root broker re-checks identity, upstream health, memory '
                      'headroom and reserved ports before it applies anything')

    def plan(self, finding, obs, ctx):
        return {}, (f'{finding.evidence["ports_used"]} of {finding.evidence["ports_total"]} outgoing ports are held '
                    'and HAProxy cannot reach healthy replicas. Expanding the namespace range needs no restart; the '
                    'broker restores the baseline itself when its lease ends and connections drain.')

    def execute(self, actuator, finding, params, obs):
        return {'operation': actuator.expand_port_range()}


PLAYBOOKS = {p.name: p for p in (RestartReplica(), ReplaceReplica(), DrainReplica(), ScaleOut(), ExtendPortPool(),
                                 ExpandNamespacePortRange())}

LADDERS = {
    'replica_down': ['restart_replica', 'replace_replica'],
    'error_storm': ['restart_replica', 'replace_replica'],
    'slow_replica': ['drain_replica', 'restart_replica', 'replace_replica'],
    'capacity_saturation': ['scale_out'],
    'source_port_exhaustion': ['extend_port_pool'],
}

PRIORITY = {'replica_down': 0, 'source_port_exhaustion': 0, 'error_storm': 1, 'slow_replica': 2,
            'capacity_saturation': 3}
