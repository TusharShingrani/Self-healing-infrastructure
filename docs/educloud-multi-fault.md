# EduCloud multi-fault healing: deployment and test handoff

This document is for whoever deploys and tests on the EduCloud lab (the person or assistant with SSH access to the management host). Everything below runs from the management checkout and on the lab VMs. Nothing here touches the bastion, the K3s server or the monitor.

## What this adds

The EduCloud HAProxy gateway on **k8s-worker-2** gets a **multi-backend layout** and a **multi-fault healer**:

- **Backends.** HAProxy (still one process, never restarted by the healer) forwards to three backend replicas, `r1`–`r3`, on `127.0.0.1-3:19080` inside the gateway namespace. A fourth slot, `r4`, is an idle spare. Each replica is the existing bounded test responder, run as `platform-gateway-upstream@N.service`. systemd does **not** restart them: recovering them is the healer's job.
- **Port pool.** The namespace port baseline in this layout is **40000–40015 (16 ports)**, expanded to 40000–40255 by the existing broker lease. Reason: Linux reuses a source port for different destination addresses, so with three backends a 32-port pool holds 96 connections. The bounded probe-1 load (64, capped at 80) can then never exhaust it. With 16 ports, 64 held connections exhaust all three backends. This was measured in a rehearsal namespace: 32 ports gave 0 failures, 16 ports gave 100% failures.
- **Root broker.** It gets a second fixed target, `gateway-backends`, with three one-shot, journalled operations:
  - `state` (ready / drain / maint);
  - `restart`, only for a replica already in maintenance;
  - `replace` (start the idle spare, put it in rotation, retire the old one).

  The broker refuses to take the last serving replica out of rotation and refuses any operation without fresh independent client evidence. It also refuses a stale compare-and-set value and anything outside r1–r4, and enforces at most 30 operations per 5 minutes. The existing `gateway-ports` lease is unchanged.
- **Controller.** `platform_healer.edu_healer` replaces `platform_healer.controller` in the controller pod. It observes through the agent (mTLS) and acts **only** by signing intents for the broker. It serves the console on the same port (8085, same SSH tunnel, same operator token).
- **Observer (probe-1).** It gets one steady user (≤ 10 nonce-checked requests/s) and a `/window` endpoint with 10-second success and p95, so per-replica error rates are measurable. The once-a-second check and `/status`/`/history` are unchanged.

| Fault | Healer response (repair ladder) |
|---|---|
| Replica crash | restart → replace with spare |
| Error storm (shallow health check still passes) | take out of rotation + restart → replace with spare |
| Bad deploy (errors survive restart) | restart fails verification → replica stays out → replace with spare |
| Slow replica | drain (reverted when healthy) → restart → replace |
| Source-port exhaustion | existing namespace port lease via the broker; the broker restores the baseline itself |
| Shared dependency outage (all replicas fail alike) | **no action**: escalate to a person |

The original single-backend layout and controller remain available. Use `--bootstrap-gateway` without `--multi-fault` to go back (see the end of this document).

## Before deploying

1. On the management host, check out the branch and run the offline tests:
   ```bash
   git fetch origin claude/tender-gauss-63dxv5 && git checkout claude/tender-gauss-63dxv5
   python3 -m unittest discover -s tests -v
   ```
2. Make sure nothing else is running against the gateway (no `gateway_study.py`, `restart_comparison.py` or manual load), and that the port range is at baseline with no active lease. Bootstrap refuses otherwise.
3. Expect one deliberate HAProxy restart during bootstrap, because the configuration changes. Bootstrap then re-pins the gateway identity. Runtime repairs never restart HAProxy.

## Deploy

```bash
python3 scripts/deploy_lab.py --multi-fault
```

This copies the source to worker-1, worker-2 and probe-1, then:
- runs `host/bootstrap-gateway.sh --multi-backend` on worker-2 (the layout is remembered for reboots);
- runs `host/bootstrap-observer.sh --multi-backend` on probe-1;
- restarts the broker;
- builds the image and renders the manifests with `--multi-fault`.

## Check the deployment

On **k8s-worker-2**:
```bash
sudo ip netns exec platform-healer-gateway sysctl -n net.ipv4.ip_local_port_range     # 40000 40015
systemctl is-active platform-gateway platform-gateway-upstream@{1,2,3}               # active x4
systemctl is-active platform-gateway-upstream@4                                        # inactive (spare)
sudo python3 -c "import json;print([t['id'] for t in json.load(open('/etc/platform-healer/policy.json'))['targets']])"
                                                                                       # ['gateway-ports', 'gateway-backends']
sudo PYTHONPATH=/opt/platform-healer/src python3 -m platform_healer.gateway_chaos status
                                                                                       # r1-r3 UP, r4 MAINT, no faults
journalctl -u platform-healer-broker -n 30 --no-pager                                  # no tracebacks
```
On **probe-1**: `systemctl is-active platform-gateway-observer` → active.
On **k8s-control**: `sudo k3s kubectl -n platform-healer logs deploy/platform-controller --tail=50` → no tracebacks.

Open the console through the existing tunnel at http://127.0.0.1:8085 and paste the operator token (`~/.config/platform-healer/operator.token`). Check that:
- the header says *EduCloud gateway on k8s-worker-2*;
- the backend panel shows r1–r3 UP with direct probes, and r4 in maintenance;
- user success is about 100% with about 10 rps.

The healer starts in **Assist** mode. Switch to **Auto** for the self-healing demonstration.

## Run the scenarios

Before each scenario:
- reset the layout and wait until the console shows **Healthy** with no open incidents;
- wait at least 60 s after the previous repair (healer budget: 8 repairs per 5 minutes; broker: 30 operations per 5 minutes).

On **k8s-worker-2**, with `C='sudo PYTHONPATH=/opt/platform-healer/src python3 -m platform_healer.gateway_chaos'`:

| # | Command | What should happen (rehearsal timing) |
|---|---|---|
| 0 | `$C reset` | r1–r3 in rotation, r4 idle spare, no faults |
| 1 | `$C crash r2` | `replica_down` on r2 → restart_replica → verified (~13 s) |
| 2 | `$C errors r2` | `error_storm` on r2 → restart_replica → verified (~13 s) |
| 3 | `$C bad-deploy r2` | restart **fails** verification, r2 stays in maintenance → replace_replica (r4 takes over) → verified (~20 s). Run `$C reset` afterwards. |
| 4 | `$C slow r3` | `slow_replica` → drain_replica → verified (~13 s); r3 returned to rotation after the fault ends (25 s) |
| 5 | port exhaustion (below) | `source_port_exhaustion` on backend → expand_namespace_port_range (signed lease) → verified (~15 s); the broker restores 40000–40015 after the lease and drain |
| 6 | `$C dependency` | `shared_dependency_failure` → **no repair**, escalated; it clears by itself after 25 s |

Port exhaustion is injected on **probe-1** with the existing bounded load (same command as `experiments/gateway_study.py`):
```bash
sudo systemd-run --collect --unit=platform-gateway-load-demo --uid=ubuntu --property=RuntimeMaxSec=32 \
  --property=MemoryMax=128M --property=TasksMax=100 --property=CPUQuota=25% \
  --setenv=PYTHONPATH=/opt/platform-healer/src /usr/bin/python3 -m platform_healer.gateway_load \
  --seconds 24 --concurrency 64 --name demo
```

To show **learning**: run scenario 3 twice, with `$C reset` in between. In the knowledge table, restart_replica for error_storm then has 0 verified out of 2. On the third bad deploy, the plan leads with replace_replica and says "Learned: …".

To show **modes**: in *Assist*, scenario 3's replacement waits for **Approve**. In *Observe*, the plan is shown and nothing executes.

## What to report back

For each scenario:
- a screenshot of the console after recovery;
- the reasoning-log lines for that incident;
- whether users recovered, and how long it took;
- the output of `$C status`.

Also report:
- the broker journal counts from the agent metrics (`platform_broker_operations{status=...}`);
- `journalctl -u platform-healer-broker -n 100 --no-pager`;
- the controller logs, if anything failed.

Report any refusal with its exact text. A refusal is evidence; never work around a safety check.

## Known risks to watch

- **systemctl from the broker.** The broker runs with `ProtectSystem=strict` and a reduced capability set. `restart`/`replace` call `systemctl` for the replica units. If they fail with "systemctl … refused", capture `journalctl -u platform-healer-broker` and the unit status. The rehearsal could not exercise systemd.
- **Identity pinning.** The broker refuses everything if the HAProxy process, its configuration or the namespace changed after bootstrap. After any manual HAProxy restart, re-run the deploy.
- **Independent observer.** If probe-1's observer is down or its window is stale, the healer acts on nothing, by design. The console shows the telemetry error.
- **Old experiments.** `gateway_study.py`, `restart_comparison.py` and `gateway_safety.py` assume the single-backend layout and its 32-port baseline. Revert before running them.

## Revert to the original single-backend layout

```bash
python3 scripts/deploy_lab.py --bootstrap-gateway
```
This writes the original one-responder configuration and 32-port baseline, stops the replica units, restores the original controller and re-pins identity. It refuses while connections or a lease are active.

## What has and has not been verified

- **Offline:** the unit tests for the broker plugin, journal and signed controller path (`tests/test_educloud_backends.py`).
- **Rehearsal on one Linux machine** (`experiments/educloud_rehearsal.py`, root): a real network namespace with the 16-port baseline, a real HAProxy with this configuration, real replicas, the real broker journal and both broker plugins, signed intents, the EduCloud controller class and the healer. All six scenarios pass. systemd, HAProxy identity pinning and the agent/mTLS hop were simulated there.
- **Not yet verified:** anything on the EduCloud VMs. Until the steps above have been run and reported, there is no EduCloud evidence for the new playbooks.
