# Multi-fault healing engine

`src/platform_healer/healing/` is a closed-loop healer for an HAProxy backend. It diagnoses several fault types, picks a repair from a ranked ladder, verifies recovery against real user traffic, rolls back or escalates when a repair does not work, and learns which repairs work in this environment. It replaces the old shape, which was "one signature → one fixed parameter change → wait for a ticket to be approved".

The engine is environment-neutral. It reads an `Observation` and acts only through the fixed methods of an `Actuator`. The [local demo lab](demo.md) implements both against a real HAProxy and real upstream processes. The EduCloud gateway's root broker keeps its own signed-intent path (see [architecture](architecture.md)).

## The loop

```mermaid
flowchart LR
  M[Monitor<br/>HAProxy show stat<br/>direct replica probes<br/>independent users] --> A[Analyse<br/>differential diagnosis<br/>causal suppression]
  A --> C{Confirmed on<br/>consecutive ticks?}
  C -- no --> M
  C -- yes --> P[Plan<br/>ladder ranked by risk<br/>and learned outcomes]
  P --> G{Mode, risk,<br/>budget, cooldown}
  G -- needs a person --> H[Approve / decline]
  H --> X
  G -- allowed --> X[Execute<br/>runtime API / supervisor]
  X --> V{Verified?<br/>fault gone AND<br/>users within SLO}
  V -- yes --> K[(Knowledge)]
  V -- yes, temporary --> L[Lease<br/>revert when pressure ends]
  V -- no --> R[Roll back] --> P
  P -- ladder exhausted --> E[Escalate with<br/>everything tried]
  K --> P
```

An incident is a control episode that lasts seconds: *confirming → planning → verifying → resolved*. If the repair is temporary, it moves to *mitigated (lease held) → resolved* once the change is reverted. It only waits for a person when the mode or the repair's risk calls for that, or when no reviewed repair applies.

## What it can tell apart

| Fault | Evidence required | Why HAProxy alone does not handle it |
|---|---|---|
| `replica_down` | Every slot for the replica is DOWN **and** a direct probe fails | HAProxy routes around it but never brings the capacity back |
| `error_storm` | One replica's 5xx ratio ≥ 25% over the window while peers are < 5% | A shallow health check passes, so HAProxy keeps sending users there |
| `slow_replica` | Direct probe ≥ 300 ms and ≥ 3× the peer median | Health checks pass; tail latency rises for everyone |
| `capacity_saturation` | Users outside SLO, upstream workers ≥ 85% busy with queued requests, and no replica-local fault | Needs more capacity, not routing |
| `source_port_exhaustion` | ≥ 90% of a replica's outgoing source ports held, connect errors or DOWN checks, **and** the replica answers directly | HAProxy reports the servers DOWN, which looks like a dead backend |
| `shared_dependency_failure` | Every serving replica fails at a similar rate | Non-actionable: draining or restarting replicas only removes capacity |
| `health_check_mismatch` | DOWN in HAProxy, answers directly, no port pressure | Non-actionable: needs a person |
| `unexplained_degradation` | Users outside SLO and no signature matches | Non-actionable: the healer will not guess |
| `telemetry_unavailable` | Stats socket or observer unreadable | Missing evidence is never treated as healthy |

Diagnosis is differential. A DOWN server is classified by what the direct probe and the port pool show, not by HAProxy's status alone. Secondary symptoms are suppressed: saturation is not reported while a replica-local fault explains the latency. Port exhaustion across several replicas becomes one backend-wide finding, so it is repaired in one step rather than funnelling all traffic into a single new pool.

Findings must persist on consecutive observations. Two are needed before acting, and five before escalating a non-actionable finding: holding off needs as much certainty as acting.

## Repair ladders

Each ladder runs from least to most disruptive. A playbook declares its preconditions (the safety check), computes its parameters from the evidence, defines what verified recovery means, and knows how to undo itself.

| Fault | Ladder | Parameters computed from evidence |
|---|---|---|
| `replica_down` | `restart_replica` → `replace_replica` → escalate | – |
| `error_storm` | `restart_replica` (pull first) → `replace_replica` → escalate | – |
| `slow_replica` | `drain_replica` (lease) → `restart_replica` → `replace_replica` | Drain is refused if the remaining workers cannot absorb current demand |
| `capacity_saturation` | `scale_out` (lease) → escalate | `ceil(demand × 1.25 / workers_per_replica)`, capped at the approved maximum |
| `source_port_exhaustion` | `extend_port_pool` (lease) → escalate | Per replica, the next power of two ≥ 2 × current pool, between 32 and 128 |

Safety checks run against the current observation. For example, a replica is never restarted when it is the last one serving.

**Verification** requires two things on three consecutive ticks after a settle delay: the specific finding is gone, *and* the independent synthetic users are back within SLO (≥ 98% nonce-checked success and p95 ≤ 250 ms). A successful runtime command alone never counts as recovery.

**Failure** happens when the same fault is still confirmed after the repair has settled, or the deadline passes. On failure:
- a temporary change is reverted through its lease (drained first, removed once idle);
- a restart that did not help leaves the replica in maintenance, so users stop reaching it while the next rung runs;
- a partially effective scale-out is kept, and the healer looks further.

**Leases.** Temporary repairs are reverted once the pressure that justified them has gone for five observations:
- scale-out → drain, then remove the added replicas;
- pool extension → drain, then delete the extra slots;
- drain → return the replica to rotation once direct probes are normal again.

A drained replica that does not recover within 30 s is moved up its ladder (restarted) while it is still safely out of rotation.

## Guardrails (every mode)

- One repair in flight at a time; other confirmed incidents queue. This bounds the blast radius.
- A per-subject cooldown and a global action budget (8 repairs per 5 minutes). Spending the budget pauses automatic repair and escalates, which stops flapping.
- No effect on stale or missing telemetry.
- The runtime client has a fixed vocabulary. Names, addresses and numbers are validated: only loopback upstreams, source ports 20000–29999, weights 0–256. No telemetry, model output or API caller can supply a runtime command.
- HAProxy itself is never restarted or rewritten from disk. Every repair is a runtime change you can see in `show stat`.

## Modes

| Mode | Behaviour |
|---|---|
| `observe` | Diagnoses and shows the full ranked plan; executes nothing |
| `assist` | Low-risk repairs (restart, drain) run; medium-risk repairs (replace, scale-out, pool extension) wait for *Approve* or *Decline, try next option* |
| `auto` | Reviewed low- and medium-risk repairs run automatically; non-actionable faults still escalate |

## Learning

`healing.memory.Memory` records every verified and failed attempt per (fault, repair), with the time to recover. When a repair has at least two attempts and fewer than half were verified, the planner moves it behind the other rungs, and says so in the plan ("Learned: verified only 0 of 2 times for error_storm here"). Pass `--memory knowledge.db` to keep this across runs. This is procedural learning from verified outcomes. It is not model training, and it never creates a repair that is not in a reviewed ladder.

## Relation to the EduCloud gateway

The same engine drives the real EduCloud gateway through `platform_healer.edu_healer`. Deploy it with `scripts/deploy_lab.py --multi-fault`; [the handoff](educloud-multi-fault.md) has the deploy, check and test steps.

There, the observer and actuator never touch HAProxy directly:
- **Observe:** through the node agent (mTLS) from the root broker's `gateway-backends` sample. This combines HAProxy `show stat`, direct unix-socket probes of each replica, the namespace port pool, and probe-1's independent 10-second user window.
- **Act:** only by HMAC-signed, compare-and-set intents that the root broker re-validates and journals. Backend repairs are one-shot `state` / `restart` / `replace` operations on the fixed slots r1–r4 (r4 is an idle spare, so "replace" means promoting it). Source-port exhaustion uses the existing qualified `gateway-ports` lease, and the broker restores that baseline itself.
- **Ladders:** restart → replace for crashes and error storms; drain → restart → replace for slowness; the namespace port lease for port exhaustion. Saturation escalates, because the fixed layout cannot add capacity.

**Status:** offline tests pass, and a single-machine rehearsal passes all six scenarios with the real broker, plugins and HAProxy ([evidence](../evidence/educloud-rehearsal.md)). The new playbooks are **not yet qualified on the EduCloud VMs**: that needs the live run described in the handoff. Automatic I/O-priority repair remains unsupported.
