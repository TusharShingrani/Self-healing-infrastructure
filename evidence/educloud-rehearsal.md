# EduCloud multi-fault rehearsal (single machine)

Run with `sudo PYTHONPATH=src python3 experiments/educloud_rehearsal.py` on 2026-11-29.

Real: a network namespace with the 16-port baseline, HAProxy 2.8 with the multi-backend configuration from `host/bootstrap-gateway.sh`, the owned upstream replicas, the root broker journal with both plugins (`gateway-backends` and `gateway-ports`, including `host_helper` entering the namespace), signed intents, `edu_healer.EduCloud` and the healer in Auto mode. Users sent nonce-checked requests from outside the namespace through a veth link, as probe-1 does.

Simulated: systemd (replica processes started directly), HAProxy identity pinning, and the agent/mTLS hop. **This is rehearsal evidence, not EduCloud evidence.**

```

== crash: Kill r2 ==
   [monitor  ] Anomaly on r2: r2 stopped answering direct probes (unit inactive)
   [analyse  ] Confirmed over 2 consecutive observations: r2 stopped answering direct probes (unit inactive)
   [plan     ] Plan: restart_replica {'replica': 'r2'}. The process stopped answering; a restart is the least disruptive way to restore capacity.
   [execute  ] Running restart_replica: Take the replica out of rotation, restart its process, return it when healthy
   [verify   ] Waiting for the fault to clear and users to be back within SLO (deadline 30 s)
   [verify   ] Verified: fault gone and users at 100.0% success, p95 2 ms, 13.0 s after detection
   [knowledge] Recorded success of restart_replica for replica_down
   [knowledge] Incident closed: Recovered by restart_replica in 13.0 s
   result: PASS {'scenario': 'crash', 'diagnosed': 'replica_down', 'actions': [('restart_replica', 'verified')], 'escalated': False, 'worst_success': 0.844, 'passed': True}

== errors: r2 returns 70% HTTP 500 ==
   [monitor  ] Anomaly on r2: r2 returns 5xx for 26% of requests while its shallow health check passes
   [analyse  ] Confirmed over 2 consecutive observations: r2 returns 5xx for 38% of requests while its shallow health check passes
   [plan     ] Plan: restart_replica {'replica': 'r2'}. A shallow health check cannot see the errors, so HAProxy keeps routing to it. Pull it out first, then restart it.
   [execute  ] Running restart_replica: Take the replica out of rotation, restart its process, return it when healthy
   [verify   ] Waiting for the fault to clear and users to be back within SLO (deadline 30 s)
   [verify   ] Verified: fault gone and users at 100.0% success, p95 2 ms, 13.0 s after detection
   [knowledge] Recorded success of restart_replica for error_storm
   [knowledge] Incident closed: Recovered by restart_replica in 13.0 s
   result: PASS {'scenario': 'errors', 'diagnosed': 'error_storm', 'actions': [('restart_replica', 'verified')], 'escalated': False, 'worst_success': 0.927, 'passed': True}

== bad-deploy: r2 returns 70% HTTP 500 that survives restarts ==
   [monitor  ] Anomaly on r2: r2 returns 5xx for 38% of requests while its shallow health check passes
   [analyse  ] Confirmed over 2 consecutive observations: r2 returns 5xx for 41% of requests while its shallow health check passes
   [plan     ] Plan: restart_replica {'replica': 'r2'}. A shallow health check cannot see the errors, so HAProxy keeps routing to it. Pull it out first, then restart it.
   [execute  ] Running restart_replica: Take the replica out of rotation, restart its process, return it when healthy
   [verify   ] Waiting for the fault to clear and users to be back within SLO (deadline 30 s)
   [rollback ] restart_replica failed: the fault was still present after the repair settled. Replica left in maintenance so users stop reaching it
   [knowledge] Recorded failure of restart_replica for error_storm
   [plan     ] Plan: replace_replica {'replica': 'r2'}. The fault survives a restart, so it belongs to this instance. Replace it with a clean one.
   [execute  ] Running replace_replica: Start a fresh replica, add it to HAProxy, then retire the faulty one
   [verify   ] Waiting for the fault to clear and users to be back within SLO (deadline 35 s)
   [verify   ] Verified: fault gone and users at 100.0% success, p95 2 ms, 20.0 s after detection
   [knowledge] Recorded success of replace_replica for error_storm
   [knowledge] Incident closed: Recovered by replace_replica in 20.0 s
   result: PASS {'scenario': 'bad-deploy', 'diagnosed': 'error_storm', 'actions': [('restart_replica', 'rolled_back'), ('replace_replica', 'verified')], 'escalated': False, 'worst_success': 0.801, 'passed': True}

== slow: r3 +700 ms for 25 s ==
   [monitor  ] Anomaly on r3: r3 answers in 701 ms against a peer median of 1 ms
   [analyse  ] Confirmed over 2 consecutive observations: r3 answers in 701 ms against a peer median of 1 ms
   [plan     ] Plan: drain_replica {'replica': 'r3'}. A slow replica drags the tail latency for every user it serves. Stop sending new requests to it while it recovers.
   [execute  ] Running drain_replica: Drain the slow replica; restore it once direct probes are normal again
   [verify   ] Waiting for the fault to clear and users to be back within SLO (deadline 30 s)
   [verify   ] Verified: users routed around the fault and users at 100.0% success, p95 2 ms, 13.8 s after detection
   [knowledge] Recorded success of drain_replica for slow_replica
   [execute  ] drain_replica is temporary: it is held as a lease and reverted when the pressure that justified it has gone
   [rollback ] Pressure gone for 5 observations; reverting temporary drain_replica
   [rollback ] Temporary drain_replica reverted; configuration back to baseline
   [knowledge] Incident closed: Recovered by drain_replica in 13.8 s; temporary repair reverted
   result: PASS {'scenario': 'slow', 'diagnosed': 'slow_replica', 'actions': [('drain_replica', 'verified')], 'escalated': False, 'worst_success': 1.0, 'passed': True}

== port-exhaustion: 64 held connections from outside the namespace ==
   [monitor  ] Anomaly on backend: 48/48 outgoing source ports in use toward 3 replicas; HAProxy marks servers DOWN or fails connects while every replica answers a direct probe
   [analyse  ] Confirmed over 2 consecutive observations: 48/48 outgoing source ports in use toward 3 replicas; HAProxy marks servers DOWN or fails connects while every replica answers a direct probe
   [plan     ] Plan: expand_namespace_port_range {}. 48 of 48 outgoing ports are held and HAProxy cannot reach healthy replicas. Expanding the namespace range needs no restart; the broker restores the baseline itself when its lease ends and connections drain.
   [execute  ] Running expand_namespace_port_range: Expand the gateway namespace's outgoing port range through the root broker
   [verify   ] Waiting for the fault to clear and users to be back within SLO (deadline 35 s)
   [verify   ] Verified: fault gone and users at 100.0% success, p95 2 ms, 15.0 s after detection
   [knowledge] Recorded success of expand_namespace_port_range for source_port_exhaustion
   [knowledge] Incident closed: Recovered by expand_namespace_port_range in 15.0 s
   result: PASS {'scenario': 'port-exhaustion', 'diagnosed': 'source_port_exhaustion', 'actions': [('expand_namespace_port_range', 'verified')], 'escalated': False, 'worst_success': 0.673, 'passed': True}

== dependency: every running replica returns 503 for 25 s ==
   [monitor  ] Anomaly on backend: All 3 serving replicas return 5xx at a similar rate: the common cause is behind them
   [analyse  ] Confirmed over 5 consecutive observations: All 3 serving replicas return 5xx at a similar rate: the common cause is behind them
   [escalate ] No gateway-side repair can fix this. Holding off, rather than restarting or tuning blindly, and asking a person to investigate.
   [knowledge] Incident closed: Fault no longer observed
   result: PASS {'scenario': 'dependency', 'diagnosed': 'shared_dependency_failure', 'actions': [], 'escalated': True, 'worst_success': 0.155, 'passed': True}

crash            pass  [('restart_replica', 'verified')]
errors           pass  [('restart_replica', 'verified')]
bad-deploy       pass  [('restart_replica', 'rolled_back'), ('replace_replica', 'verified')]
slow             pass  [('drain_replica', 'verified')]
port-exhaustion  pass  [('expand_namespace_port_range', 'verified')]
dependency       pass  escalated
```
