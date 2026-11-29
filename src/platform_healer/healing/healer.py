"""The closed MAPE-K loop: detect, plan a ranked repair, act, verify, learn.

An incident is a short-lived control episode, not a ticket. It moves through
confirming -> planned -> verifying -> resolved / mitigated, and on a failed
verification it rolls back and climbs to the next rung of its ladder. It only
waits for a person when the mode or the repair's risk requires it, and it
escalates (with everything it tried) when no reviewed repair can help.

Guardrails that hold in every mode:
  * a fault must be seen on consecutive ticks before anything is planned;
  * one repair is in flight at a time (bounded blast radius);
  * per-subject cooldown and a global action budget stop flapping;
  * verification needs the fault gone *and* independent users back within SLO;
  * temporary repairs are leases that are reverted once pressure subsides.
"""
from __future__ import annotations

import collections
import threading
import time

from .detect import Thresholds, diagnose
from .memory import Memory
from .model import Attempt, ClientView, Observation
from .playbooks import LADDERS, PLAYBOOKS, PRIORITY, RISK_ORDER

MODES = {
    'observe': None,      # plan and explain, execute nothing
    'assist': 'low',      # low-risk repairs run, others wait for approval
    'auto': 'medium',     # reviewed low/medium repairs run automatically
}
OPEN_STATES = ('confirming', 'planning', 'queued', 'awaiting_approval', 'observing',
               'verifying', 'mitigated', 'escalated')


class Healer:
    def __init__(self, observe, actuator, memory=None, thresholds=None, mode='auto', clock=time.time,
                 confirm_ticks=2, clear_ticks=4, release_ticks=5, budget=8, budget_window_s=300.0,
                 cooldown_s=4.0, drain_timeout_s=30.0, fail_fast_ticks=4, ladders=None, deadline_extra_s=0.0):
        if mode not in MODES:
            raise ValueError('Unknown mode')
        self.observe_fn = observe
        self.actuator = actuator
        self.memory = memory or Memory()
        self.t = thresholds or Thresholds()
        self.mode = mode
        self.clock = clock
        self.confirm_ticks = confirm_ticks
        self.clear_ticks = clear_ticks
        self.release_ticks = release_ticks
        self.budget = budget
        self.budget_window_s = budget_window_s
        self.cooldown_s = cooldown_s
        self.drain_timeout_s = drain_timeout_s
        self.fail_fast_ticks = fail_fast_ticks
        self.ladders = ladders if ladders is not None else LADDERS
        self.deadline_extra_s = deadline_extra_s
        self.lock = threading.RLock()
        self.history = collections.deque(maxlen=40)
        self.series = collections.deque(maxlen=300)
        self.events = collections.deque(maxlen=400)
        self.incidents = {}
        self.closed = collections.deque(maxlen=25)
        self.leases = []
        self.executions = collections.deque()
        self.last_action = {}
        self.next_id = self.memory.next_incident_id()
        self.findings = []

    # ------------------------------------------------------------------ API
    def set_mode(self, mode, actor='operator'):
        with self.lock:
            if mode not in MODES:
                raise ValueError('Unknown mode')
            self.mode = mode
            self._event(None, 'knowledge', f'Mode set to {mode} by {actor}')

    def approve(self, ident, actor='operator'):
        with self.lock:
            inc = self.incidents.get(ident)
            if not inc or inc['state'] != 'awaiting_approval':
                raise ValueError('That incident is not waiting for approval')
            inc['approved'] = inc['plan']['action']
            inc['state'] = 'planning'
            self._event(inc, 'plan', f'{actor} approved {inc["plan"]["action"]}')

    def decline(self, ident, actor='operator'):
        with self.lock:
            inc = self.incidents.get(ident)
            if not inc or inc['state'] not in ('awaiting_approval', 'observing'):
                raise ValueError('That incident has no plan to decline')
            inc['tried'][inc['plan']['action']] = 'declined by ' + actor
            inc['state'] = 'planning'
            self._event(inc, 'plan', f'{actor} declined {inc["plan"]["action"]}; considering the next option')

    def acknowledge(self, ident, actor='operator'):
        with self.lock:
            inc = self.incidents.get(ident)
            if not inc or inc['state'] != 'escalated':
                raise ValueError('Only escalated incidents can be acknowledged')
            self._close(inc, 'acknowledged', f'Acknowledged by {actor}')

    # ----------------------------------------------------------------- loop
    def tick(self):
        with self.lock:
            now = self.clock()
            try:
                obs = self.observe_fn()
            except Exception as exc:  # unreadable telemetry is visible, never healthy
                obs = Observation(now, '', {}, ClientView(0, 0, 0.0, 0.0, 0.0), 0, error=type(exc).__name__ + ': ' + str(exc)[:160])
            self.history.append(obs)
            self.series.append({'t': obs.time, 'success': obs.client.success_rate, 'p95': obs.client.p95_ms,
                                'rps': obs.client.rps, 'requests': obs.client.requests})
            findings = diagnose(list(self.history), self.t)
            if not obs.fresh:
                self.findings = findings
                return  # never act on stale or missing evidence
            self._leases(obs)
            held = {(lease['fault'], lease['subject']) for lease in self.leases
                    if PLAYBOOKS[lease['action']].suppresses_refire}
            findings = [f for f in findings if f.key not in held]
            busy = any(i['fault'] != 'unexplained_degradation' for i in self.incidents.values()) or self.leases
            if busy or any(f.fault != 'unexplained_degradation' for f in findings):
                # Degradation while a known fault is being handled is its symptom, not a new mystery.
                findings = [f for f in findings if f.fault != 'unexplained_degradation']
            self.findings = findings
            self._track(obs, findings)
            self._drive(obs, findings)

    # ------------------------------------------------------------ internals
    def _event(self, inc, stage, text):
        self.events.append({'t': self.clock(), 'incident': inc['id'] if inc else None, 'stage': stage, 'text': text})
        if inc is not None:
            inc['timeline'].append({'t': self.clock(), 'stage': stage, 'text': text})
            inc['updated'] = self.clock()

    def _track(self, obs, findings):
        now = self.clock()
        seen = set()
        for finding in findings:
            inc = next((i for i in self.incidents.values() if (i['fault'], i['subject']) == finding.key), None)
            seen.add(finding.key)
            if inc is None:
                inc = {'id': self.next_id, 'fault': finding.fault, 'subject': finding.subject, 'opened': now,
                       'updated': now, 'state': 'confirming', 'confirmations': 1, 'absent': 0,
                       'finding': finding.json(), 'plan': None, 'attempts': [], 'tried': {}, 'timeline': [],
                       'approved': None, 'outcome': ''}
                self.next_id += 1
                self.incidents[inc['id']] = inc
                if finding.actionable:
                    self._event(inc, 'monitor', f'Anomaly on {finding.subject}: {finding.summary}')
            else:
                inc['confirmations'] += 1
                inc['absent'] = 0
                inc['finding'] = finding.json()
        for inc in list(self.incidents.values()):
            if (inc['fault'], inc['subject']) in seen:
                continue
            inc['absent'] += 1
            if inc['state'] == 'confirming' and inc['absent'] >= 2:
                if not inc['finding'].get('actionable', True):
                    self.incidents.pop(inc['id'], None)   # an unconfirmed "unknown" is noise
                    continue
                self._event(inc, 'analyse', 'Signal did not persist; treated as transient, nothing planned')
                self._close(inc, 'transient', 'Not confirmed')
            elif inc['state'] in ('queued', 'awaiting_approval', 'observing') and inc['absent'] >= self.clear_ticks:
                self._close(inc, 'cleared', 'Fault cleared before any repair ran')
            elif inc['state'] == 'escalated' and not inc['attempts'] and inc['absent'] >= self.clear_ticks:
                self._close(inc, 'cleared', 'Fault no longer observed')
            elif inc['state'] == 'planning' and not inc['attempts'] and inc['absent'] >= self.clear_ticks:
                self._close(inc, 'cleared', 'Fault cleared before any repair ran')

    def _drive(self, obs, findings):
        active = [i for i in self.incidents.values() if i['state'] == 'verifying']
        for inc in active:
            self._verify(inc, obs, findings)
        if any(i['state'] == 'verifying' for i in self.incidents.values()):
            for inc in self._ready():
                if inc['state'] != 'queued':
                    inc['state'] = 'queued'
                    self._event(inc, 'plan', 'Queued: another repair is being verified (one change at a time)')
            return
        for inc in self._ready():
            self._plan_and_act(inc, obs)
            if inc['state'] == 'verifying':
                break

    def _ready(self):
        ready = []
        for inc in self.incidents.values():
            confirmed = inc['confirmations'] >= self.confirm_ticks
            if not inc['finding'].get('actionable', True):
                # Holding off needs as much certainty as acting: wait longer.
                confirmed = inc['confirmations'] >= self.confirm_ticks + 3
            if inc['state'] == 'confirming' and confirmed:
                if not inc['finding'].get('actionable', True):
                    self._event(inc, 'monitor', f'Anomaly on {inc["subject"]}: {inc["finding"]["summary"]}')
                self._event(inc, 'analyse', f'Confirmed over {inc["confirmations"]} consecutive observations: '
                                            f'{inc["finding"]["summary"]}')
                inc['state'] = 'planning'
            if inc['state'] in ('planning', 'queued', 'awaiting_approval', 'observing'):
                ready.append(inc)
        return sorted(ready, key=lambda i: (PRIORITY.get(i['fault'], 9), i['opened']))

    def _plan(self, inc, obs):
        from .model import Finding
        finding = Finding(**inc['finding'])
        ladder = self.ladders.get(finding.fault, [])
        ordered = sorted(ladder, key=lambda n: (self.memory.unreliable(finding.fault, n), ladder.index(n)))
        ctx = {'thresholds': self.t, 'memory': self.memory}
        options, choice = [], None
        for name in ordered:
            pb = PLAYBOOKS[name]
            record = self.memory.stats(finding.fault, name)
            option = {'action': name, 'title': pb.title, 'risk': pb.risk, 'record': record}
            if self.memory.unreliable(finding.fault, name):
                option['learned'] = (f'Verified only {record["successes"]} of {record["attempts"]} times for '
                                     f'{finding.fault} here, so it is tried later')
            if name in inc['tried']:
                option.update(status='tried', reason=inc['tried'][name])
            else:
                ok, reason = pb.check(finding, obs, ctx)
                if ok and choice is None:
                    params, why = pb.plan(finding, obs, ctx)
                    option.update(status='chosen', reason=reason, params=params, why=why)
                    choice = option
                else:
                    option.update(status='fallback' if ok else 'blocked', reason=reason)
            options.append(option)
        return finding, choice, options

    def _plan_and_act(self, inc, obs):
        finding, choice, options = self._plan(inc, obs)
        if not finding.actionable:
            if inc['state'] != 'escalated':
                inc['state'] = 'escalated'
                inc['plan'] = {'action': None, 'options': []}
                self._event(inc, 'escalate', 'No gateway-side repair can fix this. Holding off, rather than '
                                             'restarting or tuning blindly, and asking a person to investigate.')
            return
        previous = (inc['plan'] or {}).get('action')
        inc['plan'] = dict(choice or {'action': None}, options=options)
        if choice is None:
            inc['state'] = 'escalated'
            tried = ', '.join(f'{k} ({v})' for k, v in inc['tried'].items()) or 'nothing (every option was blocked)'
            self._event(inc, 'escalate', f'Repair ladder exhausted. Tried: {tried}. A person needs to look.')
            return
        if choice['action'] != previous:
            self._event(inc, 'plan', f'Plan: {choice["action"]} {choice.get("params", {})}. {choice["why"]}')
        ceiling = MODES[self.mode]
        if ceiling is None:
            if inc['state'] != 'observing':
                inc['state'] = 'observing'
                self._event(inc, 'plan', f'Observe mode: would run {choice["action"]}, executing nothing')
            return
        if RISK_ORDER[choice['risk']] > RISK_ORDER[ceiling] and inc['approved'] != choice['action']:
            if inc['state'] != 'awaiting_approval':
                inc['state'] = 'awaiting_approval'
                self._event(inc, 'plan', f'{choice["risk"].capitalize()}-risk repair needs approval in {self.mode} mode')
            return
        now = self.clock()
        while self.executions and now - self.executions[0] > self.budget_window_s:
            self.executions.popleft()
        if len(self.executions) >= self.budget:
            inc['state'] = 'escalated'
            self._event(inc, 'escalate', f'Action budget spent ({self.budget} repairs in {self.budget_window_s:.0f} s). '
                                         'Automatic repair paused to prevent flapping.')
            return
        if now - self.last_action.get(inc['subject'], 0) < self.cooldown_s:
            inc['state'] = 'planning'
            return
        self._execute(inc, finding, choice, obs)

    def _execute(self, inc, finding, choice, obs):
        pb = PLAYBOOKS[choice['action']]
        attempt = Attempt(choice['action'], choice['params'], choice['why'], self.clock(), pb.risk)
        inc['attempts'].append(attempt)
        inc['client_before'] = {'success': obs.client.success_rate, 'p95': obs.client.p95_ms}
        self.executions.append(self.clock())
        self.last_action[inc['subject']] = self.clock()
        self._event(inc, 'execute', f'Running {pb.name}: {pb.title}')
        try:
            attempt.before = pb.execute(self.actuator, finding, choice['params'], obs) or {}
        except Exception as exc:
            attempt.outcome, attempt.detail, attempt.finished = 'failed', f'{type(exc).__name__}: {exc}'[:200], self.clock()
            inc['tried'][pb.name] = 'execution failed'
            inc['state'] = 'planning'
            self.memory.record(finding.fault, pb.name, False)
            self._event(inc, 'execute', f'{pb.name} failed to execute: {attempt.detail}')
            return
        inc['state'] = 'verifying'
        self._event(inc, 'verify', f'Waiting for the fault to clear and users to be back within SLO '
                                   f'(deadline {pb.deadline_s + self.deadline_extra_s:.0f} s)')

    def _verify(self, inc, obs, findings):
        from .model import Finding
        attempt = inc['attempts'][-1]
        pb = PLAYBOOKS[attempt.action]
        finding = Finding(**inc['finding'])
        elapsed = self.clock() - attempt.started
        if elapsed < pb.settle_s:
            return
        ctx = {'thresholds': self.t, 'attempt': attempt, 'memory': self.memory}
        try:
            passed = pb.verify(finding, obs, findings, ctx)
        except Exception:
            passed = False
        attempt.passes = attempt.passes + 1 if passed else 0
        persists = any(f.key == finding.key for f in findings)
        attempt.persisting = attempt.persisting + 1 if persists else 0
        if attempt.passes >= 3:
            attempt.outcome, attempt.finished = 'verified', self.clock()
            recovery = self.clock() - inc['opened']
            self.memory.record(finding.fault, pb.name, True, recovery)
            c = obs.client
            how = 'fault gone' if pb.clears_fault else 'users routed around the fault'
            self._event(inc, 'verify', f'Verified: {how} and users at {c.success_rate:.1%} success, '
                                       f'p95 {c.p95_ms:.0f} ms, {recovery:.1f} s after detection')
            self._event(inc, 'knowledge', f'Recorded success of {pb.name} for {finding.fault}')
            inc['outcome'] = f'Recovered by {pb.name} in {recovery:.1f} s'
            if pb.temporary:
                self._lease(inc, attempt)
                inc['state'] = 'mitigated'
            else:
                self._close(inc, 'resolved', inc['outcome'])
            return
        # The same fault re-confirmed after the repair settled: it did not work.
        # Fail early rather than leave users exposed until the deadline.
        failed_fast = (pb.clears_fault and attempt.persisting >= self.fail_fast_ticks
                       and elapsed >= pb.settle_s + self.t.window_s)
        deadline = pb.deadline_s + self.deadline_extra_s
        if elapsed <= deadline and not failed_fast:
            return
        self.memory.record(finding.fault, pb.name, False)
        attempt.finished = self.clock()
        before = inc.get('client_before', {})
        improved = (obs.client.p95_ms < 0.7 * before.get('p95', 0)) or (obs.client.success_rate > before.get('success', 1) + 0.02)
        if pb.keep_on_partial and improved:
            attempt.outcome, attempt.detail = 'kept', 'Partially effective; kept in place'
            if pb.temporary:
                self._lease(inc, attempt)
            self._event(inc, 'verify', f'{pb.name} improved things but did not restore the SLO; keeping it and '
                                       'looking for another option')
        elif pb.temporary:
            # Temporary changes are reverted through a lease so that a slot still
            # carrying requests is drained before it is removed.
            attempt.outcome, attempt.detail = 'rolled_back', 'Reverting the temporary change (drain, then remove when idle)'
            self._lease(inc, attempt, releasing=True)
        else:
            try:
                attempt.detail = pb.rollback(self.actuator, attempt, obs)
                attempt.outcome = 'rolled_back'
            except Exception as exc:
                attempt.outcome, attempt.detail = 'failed', f'Rollback failed: {exc}'[:200]
            reason = ('the fault was still present after the repair settled' if failed_fast
                      else f'it was not verified within {deadline:.0f} s')
            self._event(inc, 'rollback', f'{pb.name} failed: {reason}. {attempt.detail}')
        self._event(inc, 'knowledge', f'Recorded failure of {pb.name} for {finding.fault}')
        inc['tried'][pb.name] = 'not verified'
        inc['state'] = 'planning'

    def _lease(self, inc, attempt, releasing=False):
        self.leases.append({'incident': inc['id'], 'action': attempt.action, 'fault': inc['fault'],
                            'subject': inc['subject'], 'before': attempt.before, 'started': self.clock(),
                            'calm': 0, 'releasing': releasing})
        if not releasing:
            self._event(inc, 'execute', f'{attempt.action} is temporary: it is held as a lease and reverted when the '
                                        'pressure that justified it has gone')

    def _leases(self, obs):
        ctx = {'thresholds': self.t}
        for lease in list(self.leases):
            inc = self.incidents.get(lease['incident'])
            pb = PLAYBOOKS[lease['action']]
            try:
                if not lease['releasing']:
                    lease['calm'] = lease['calm'] + 1 if pb.release_ready(lease, obs, ctx) else 0
                    if lease['calm'] >= self.release_ticks:
                        lease['releasing'] = True
                        self._event(inc, 'rollback', f'Pressure gone for {self.release_ticks} observations; '
                                                     f'reverting temporary {pb.name}')
                    elif pb.name == 'drain_replica' and self.clock() - lease['started'] > self.drain_timeout_s and inc:
                        self.leases.remove(lease)
                        inc['tried'][pb.name] = 'contained, but the replica did not recover by itself'
                        inc['state'] = 'planning'
                        self._event(inc, 'plan', f'Drained replica has not recovered in {self.drain_timeout_s:.0f} s; '
                                                 'moving up the ladder while it is safely out of rotation')
                        continue
                if lease['releasing'] and pb.release(self.actuator, lease, obs):
                    self.leases.remove(lease)
                    self._event(inc, 'rollback', f'Temporary {pb.name} reverted; configuration back to baseline')
                    if inc and inc['state'] == 'mitigated' and not any(l['incident'] == inc['id'] for l in self.leases):
                        self._close(inc, 'resolved', (inc['outcome'] or 'Recovered') + '; temporary repair reverted')
            except Exception as exc:
                self._event(inc, 'rollback', f'Lease reconciliation for {pb.name} deferred: {exc}'[:200])

    def _close(self, inc, state, text):
        inc['state'] = state
        inc['outcome'] = text
        inc['closed'] = self.clock()
        self._event(inc, 'knowledge', f'Incident closed: {text}')
        self.incidents.pop(inc['id'], None)
        self.closed.appendleft(inc)
        try:
            self.memory.close_incident(self._json(inc))
        except Exception:
            pass

    @staticmethod
    def _json(inc):
        out = dict(inc)
        out['attempts'] = [a.json() if hasattr(a, 'json') else a for a in inc['attempts']]
        return out

    def snapshot(self):
        with self.lock:
            obs = self.history[-1] if self.history else None
            return {
                'mode': self.mode,
                'time': self.clock(),
                'observation': None if obs is None else {
                    'time': obs.time, 'error': obs.error, 'max_replicas': obs.max_replicas,
                    'client': obs.client.__dict__,
                    'servers': [dict(s.__dict__, direct=None if s.direct is None else s.direct.__dict__)
                                for s in sorted(obs.servers.values(), key=lambda s: (s.replica, s.name))]},
                'findings': [f.json() for f in self.findings],
                'incidents': [self._json(i) for i in sorted(self.incidents.values(), key=lambda i: i['id'])],
                'closed': [self._json(i) for i in self.closed],
                'leases': [dict(l) for l in self.leases],
                'events': list(self.events)[-120:],
                'series': list(self.series),
                'knowledge': self.memory.table(),
                'budget': {'used': len(self.executions), 'limit': self.budget, 'window_s': self.budget_window_s},
                'slo': {'p95_ms': self.t.slo_p95_ms, 'success': self.t.slo_success},
                'ladders': self.ladders,
            }
