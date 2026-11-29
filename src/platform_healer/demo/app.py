"""Wires the lab, the healer loop and the guided scenarios together."""
from __future__ import annotations

import threading
import time

from ..healing.healer import Healer
from ..healing.memory import Memory
from .lab import FAULTS, Lab

SCENARIOS = [
    {'name': 'crash', 'fault': 'crash', 'expect': 'replica_down', 'title': 'Replica crash',
     'story': 'A replica process dies. HAProxy routes around it, but capacity and redundancy are lost. '
              'The healer confirms with a direct probe and restarts it.'},
    {'name': 'errors', 'fault': 'errors', 'expect': 'error_storm', 'title': 'Error storm',
     'story': 'A replica returns HTTP 500 while its shallow health check still passes, so HAProxy keeps '
              'sending users to it. The healer spots the per-replica error ratio, pulls it and restarts it.'},
    {'name': 'bad_deploy', 'fault': 'bad_deploy', 'expect': 'error_storm', 'title': 'Bad deploy (escalation)',
     'story': 'The same errors, but they survive a restart. Verification fails, the replica stays out of '
              'rotation, and the healer climbs its ladder to replace the instance.'},
    {'name': 'slow', 'fault': 'slow', 'expect': 'slow_replica', 'title': 'Slow replica',
     'story': 'One replica becomes 700 ms slower. The healer drains it (a temporary lease), keeps probing it '
              'directly, and returns it to rotation once it is normal again.'},
    {'name': 'surge', 'fault': 'surge', 'expect': 'capacity_saturation', 'title': 'Traffic surge',
     'story': '100 extra users arrive. Every replica is saturated. The healer sizes a scale-out from measured '
              'demand, then scales back in when the surge ends.'},
    {'name': 'port_leak', 'fault': 'port_leak', 'expect': 'source_port_exhaustion', 'title': 'Source-port exhaustion',
     'story': 'Long-held connections use up HAProxy\'s outgoing source ports. HAProxy marks every server DOWN, '
              'but the replicas answer directly. The healer adds a second port range without a restart.'},
    {'name': 'dependency', 'fault': 'dependency', 'expect': 'shared_dependency_failure',
     'title': 'Shared dependency outage (no blind repair)',
     'story': 'Every replica fails the same way because something behind them is down. No gateway repair can '
              'fix that, so the healer refuses to restart or drain anything and escalates to a person.'},
]


class DemoApp:
    def __init__(self, mode='auto', memory_path=':memory:', **lab_options):
        self.lab = Lab(**lab_options)
        self.memory = Memory(memory_path)
        self.healer = None
        self.running = False
        self.scenario = {'name': None, 'status': 'idle', 'results': []}
        self.mode = mode
        self.thread = None
        self.scenario_lock = threading.Lock()

    def start(self):
        self.lab.start()
        self.healer = Healer(self.lab.observe, self.lab, self.memory, mode=self.mode)
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return self

    def _loop(self):
        while self.running:
            started = time.time()
            try:
                self.healer.tick()
            except Exception as exc:  # keep the loop alive and visible
                self.healer.events.append({'t': time.time(), 'incident': None, 'stage': 'monitor',
                                           'text': f'Healer loop error: {type(exc).__name__}: {exc}'[:200]})
            time.sleep(max(0.05, 1.0 - (time.time() - started)))

    def stop(self):
        self.running = False
        self.lab.stop()

    def inject(self, kind, target=None):
        text = self.lab.inject(kind, target)
        self.healer.events.append({'t': time.time(), 'incident': None, 'stage': 'chaos', 'text': 'Chaos: ' + text})
        return text

    def clear(self):
        text = self.lab.clear()
        self.healer.events.append({'t': time.time(), 'incident': None, 'stage': 'chaos', 'text': text})
        return text

    # ------------------------------------------------------------ scenarios
    def settled(self):
        snap = self.healer.snapshot()
        obs = snap['observation']
        if not obs or obs['error']:
            return False
        c = obs['client']
        all_up = all(s['status'].startswith('UP') and s['admin'] == 'ready' for s in obs['servers'])
        return (not snap['incidents'] and not snap['leases'] and all_up and c['requests'] >= 8
                and c['success_rate'] >= 0.99 and c['p95_ms'] <= snap['slo']['p95_ms'])

    def wait_settled(self, timeout=90):
        deadline = time.time() + timeout
        stable = 0
        while time.time() < deadline:
            stable = stable + 1 if self.settled() else 0
            if stable >= 3:
                return True
            time.sleep(1)
        return False

    def run_scenario(self, spec, timeout=100, log=None):
        log = log or (lambda text: None)
        self.scenario['name'], self.scenario['status'] = spec['name'], 'waiting for a healthy baseline'
        if not self.wait_settled():
            log(f'{spec["name"]}: lab did not settle before injection')
        first_event = len(self.healer.events)
        started = time.time()
        self.scenario['status'] = 'fault injected'
        injected = self.inject(spec['fault'])
        log(f'\n== {spec["title"]} ==\n   chaos: {injected}')
        worst = 1.0
        while time.time() - started < timeout:
            time.sleep(1)
            snap = self.healer.snapshot()
            c = snap['observation']['client'] if snap['observation'] else None
            if c and c['requests']:
                worst = min(worst, c['success_rate'])
            if time.time() - started > 8 and self.settled():
                break
        self.scenario['status'] = 'settling'
        self.clear()
        self.wait_settled(60)
        events = [e for e in list(self.healer.events)[first_event:] if e['incident'] is not None]
        incidents = {}
        for inc in list(self.healer.closed) + list(self.healer.incidents.values()):
            if inc['opened'] >= started - 1:
                incidents[inc['id']] = inc
        relevant = [i for i in incidents.values() if i['fault'] == spec['expect']]
        detected = next((e['t'] - started for e in events if e['stage'] == 'analyse' and 'Confirmed' in e['text']
                         and any(e['incident'] == i['id'] for i in relevant)), None)
        verified = next((e['t'] - started for e in events if e['stage'] == 'verify' and e['text'].startswith('Verified')
                         and any(e['incident'] == i['id'] for i in relevant)), None)
        actions = [(a.action, a.outcome) for i in relevant for a in i['attempts']]
        escalated = any(e['stage'] == 'escalate' and any(e['incident'] == i['id'] for i in relevant) for e in events)
        reverted = any('reverted' in e['text'] for e in events)
        result = {'scenario': spec['name'], 'title': spec['title'], 'expected': spec['expect'],
                  'diagnosed': sorted({i['fault'] for i in incidents.values()}),
                  'detected_s': None if detected is None else round(detected, 1),
                  'recovered_s': None if verified is None else round(verified, 1),
                  'actions': actions, 'escalated': escalated, 'temporary_change_reverted': reverted,
                  'worst_success': round(worst, 3),
                  'passed': bool(relevant) and (verified is not None or (escalated and not actions))}
        for e in events:
            log(f'   [{e["stage"]:9}] {e["text"]}')
        log(f'   result: {"PASS" if result["passed"] else "FAIL"} {result}')
        self.scenario['results'].append(result)
        self.scenario['status'] = 'idle'
        return result

    def run_all(self, names=None, log=None):
        with self.scenario_lock:
            self.scenario['results'] = []
            chosen = [s for s in SCENARIOS if not names or s['name'] in names]
            return [self.run_scenario(spec, log=log) for spec in chosen]

    def state(self):
        snap = self.healer.snapshot()
        snap['scenario'] = dict(self.scenario)
        snap['scenarios'] = [{k: s[k] for k in ('name', 'title', 'story', 'fault')} for s in SCENARIOS]
        snap['faults'] = FAULTS
        snap['users'] = self.lab.traffic.users if self.lab.traffic else 0
        return snap


__all__ = ['DemoApp', 'SCENARIOS']
