# Demonstrating the healer

There are two demonstrations:

- **The live local demo**: one command, on any Linux machine or in Docker. It runs a real HAProxy, real upstream replica processes and real HTTP users on loopback. You inject faults from a dashboard and watch the healer detect, plan, act, verify, roll back, escalate and learn. Use it to show what the healer *does*.
- **The EduCloud gateway demonstration**: the qualified lab deployment with the signed-intent root broker. Use it to show the security boundary and the measured study.

## Part A: live local demo

### Start it

With Docker:

```bash
docker build -f Dockerfile.demo -t haproxy-healer-demo .
docker run --rm -p 127.0.0.1:8090:8090 haproxy-healer-demo
```

Without Docker (Linux, Python ≥ 3.11, HAProxy ≥ 2.6 on `PATH`, e.g. `sudo apt install haproxy`):

```bash
PYTHONPATH=src python3 -m platform_healer.demo            # dashboard on http://127.0.0.1:8090
PYTHONPATH=src python3 -m platform_healer.demo --mode assist --memory knowledge.db
```

The lab starts:
- HAProxy on `127.0.0.1:18080` with an admin runtime socket;
- three replicas (`r1`–`r3`), each with 8 workers and 60 ms service time;
- eight synthetic users sending nonce-checked requests.

Each replica slot has its own 64-port outgoing source range. Everything is owned by the demo and stops with Ctrl+C. Port counting reads `/proc/net/tcp`, so source-port measurements need Linux; elsewhere they read "n/a", and port exhaustion is never diagnosed from missing data.

### The screen

- **Top tiles**: what users see right now (success, p95, throughput), replica count against the approved maximum, and the repair budget.
- **What users experience**: a five-minute chart of success and p95 against the SLO. Red lines mark injected faults, blue lines repairs, thick green lines verified recovery, amber lines rollbacks and lease reverts.
- **Incidents being healed**: each incident shows a pipeline (Detect → Confirm → Plan → Act → Verify → Recovered), the evidence, and the **ranked repair options**: which was chosen and why, which were blocked by a safety check and why, what has already been tried, and what the healer has learned. *Approve* and *Decline, try next option* appear when the mode needs you.
- **Backend**: every HAProxy slot with its status, a direct probe that bypasses HAProxy, worker load, sessions, errors and the source-port pool bar.
- **Reasoning log**: every MAPE-K step in plain words.
- **Chaos**, **Guided tour**, **What it has learned** and **Repair ladders** are on the right.

### A five-minute script

1. **Baseline (20 s).** "Real HAProxy, three replicas, users at 100% and about 110 ms. The healer is in *Auto*."
2. **Error storm.** Click *Error storm*. Point out that HAProxy still shows `r2` as UP with L7OK, because its health check is shallow. Within ~3 s the healer confirms a per-replica 5xx ratio, explains why it chose `restart_replica`, pulls the replica, restarts it, and verifies against *users*, not against the command. The chart dips and recovers.
3. **Bad deploy (escalation).** Click *Bad deploy*. The restart is *not verified* because the fault survives it. The replica is left in maintenance, so users stop hitting it, and the healer moves up its ladder to `replace_replica`. Run it again and the knowledge table shows restart at 0/2: the plan now leads with replacement and says "Learned: …".
4. **Traffic surge.** The healer sizes the scale-out from measured demand ("needs 14, adding 3, capped at the maximum of 6"), verifies, then scales back in once the surge ends. This is a lease, not a permanent change.
5. **Source-port exhaustion.** HAProxy marks *every* server DOWN, which looks like a dead backend. The direct probes say otherwise, the port bars are red, and the healer adds a second source range per replica without restarting HAProxy. It removes the ranges again when the leak ends.
6. **Shared dependency outage.** Every replica returns 503. The healer refuses to restart or drain anything and escalates, because no gateway repair can fix a dependency behind every replica. Knowing when *not* to act is part of healing.
7. **Modes.** Switch to *Assist* and inject *Traffic surge*: the medium-risk scale-out waits for *Approve*. Switch to *Observe*: the full plan appears and nothing executes.

The **Guided tour** button runs all seven scenarios back to back with no operator input. It waits for a healthy baseline before each one and fills in a results table.

### Headless run and report

```bash
PYTHONPATH=src python3 -m platform_healer.demo --scenario all --report evidence/demo-run
PYTHONPATH=src python3 -m platform_healer.demo --scenario errors bad_deploy port_leak
```

For each scenario this prints the full reasoning timeline and writes `<report>.md` / `<report>.json`. The exit status is non-zero if any scenario did not pass. A pass means one of two things:
- the expected fault was diagnosed and a repair was **verified against user traffic**;
- or, for non-actionable faults, the healer escalated **without** acting.

### What this demo is and is not

It is real HAProxy behaviour, real processes and real HTTP failures on one machine. The thresholds and the replica model are lab choices. It is **local demo evidence**, not evidence about the EduCloud gateway, a production workload, or any performance level. Faults are injected only into the demo's own replicas and clients. The dashboard has no authentication and binds to loopback by default.

## Part B: EduCloud gateway demonstration

The original single-repair demonstration of the qualified lab deployment follows unchanged.

### Explain the service

“This real HAProxy gateway forwards HTTP requests. During a peak, outgoing connections exhaust a deliberately small source-port pool in its isolated namespace. A separate host sees actual transaction failures. The healer increases only that approved pool, verifies fresh transactions under continuing load, and later restores baseline without restarting HAProxy.”

The banking peak is motivation; the upstream is a bounded test instrument. No payments, customer data, attack emulation or 50,000-RPS claim is involved.

### Screens

Open the SSH-tunnelled **Gateway operations** console at localhost:8085 and select your private operator token file. **Overview** shows measurements, request path and safety checks. **Incidents** opens the list and recorded MAPE-K ledger. **Knowledge** shows scoped procedure outcomes. **Audit log** retains decisions. **Settings** opens the **Automation policy** drawer. Grafana **Gateway operations - performance trends** (UID platform-mapek) has four charts: HTTP-check duration, port use/range ceiling, new errors and memory. See the [operator guide](operator-guide.md).

### Reproducible comparison

On the management host in the checkout run `python3 experiments/gateway_study.py`. It creates two reviewed qualification incidents, explicitly promotes their procedure, then runs a seeded ordering of three observe-only, three reviewed and three automatic trials. Each uses the same bounded 24-second/64-connection background load from probe-1. Scripted approval after two seconds is a declared laboratory protocol, not real operator response-time measurement. Separate nonce transactions measure useful client recovery; cancelled background holds are not business transaction failures.

The script proves no new approval on the automatic recurrence, no gateway identity restart, no host port-range change, rollback between trials, and no tuning when the upstream alone is unavailable. Detailed evidence remains private under ~/.local/state/platform-healer/evidence and must be copied off-platform.

### Manual video

Do not run a manual demonstration concurrently with the automated study. Begin at idle with range 40000-40031 and zero active backend connections. An administrator on probe-1 starts the bounded load, using the same systemd-run invocation shown in experiments/gateway_study.py. The console cannot execute arbitrary shell commands.

1. Open **Settings** and its **Automation policy** drawer, set **Ask before repairing**, and supply your name and a reason. Show the independent client's failing transactions and two correlated diagnostic observations.
2. Inspect the incident: healthy upstream, actual namespace EADDRNOTAVAIL, new HAProxy backend/5xx failures, exact namespace identity and approved range. Show the unchanged range before approval.
3. Select **Approve the fixed port-range repair**. Show range size 256, three distinct independent successful checks and a **Repair verified** outcome while background connections remain active. HAProxy's identity stays the same.
4. Let bounded load finish. Show zero active connections and baseline rollback after the lease expires. Wait out cooldown before another run.
5. Demonstrate two verified reviewed occurrences followed by **Qualify this scoped procedure**, then **Reuse reviewed repairs**. A matching recurrence repairs without another approval. Use **Suspend automatic reuse** to revoke that permission.
6. Stop only the owned upstream service as an administrator. Show dependency diagnosis and no executable repair/range change, then restore it. Unknown failures need investigation, not a blind restart or blind tuning.

Observe mode executes nothing, including already approved proposals. Changing mode never cancels safe reconciliation of an existing lease. Automatic mode never manufactures a new repair or bypasses root policy. A new process/configuration/namespace scope needs fresh qualification.

### Honest interpretation

To answer “why not just restart?”, show the [paired restart results](../evidence/restart-comparison.md). The administrator-only command is `python3 experiments/restart_comparison.py --confirm-owned-gateway-restart`; run it only when no other demo or experiment is active. It hard-restarts only the owned test HAProxy service, keeps the same bounded load running, then repins after draining and explicitly requalifies the final process scope. Restart is not added to the runtime catalogue. Raw timelines remain private. Pending held GETs are test traffic, not payment operations, and planned shutdown cancellation is excluded from interruption counts.

This demonstrates scoped procedural learning and closed-loop verification. It does not train an LLM, prevent every recurrence, fix a leak's source, or prove enterprise high availability. Failure to recover or a refused change is evidence to preserve, not a reason to suppress a safety check. Earlier fixture and I/O results are historical/regression evidence, not gateway comparison results.

There is no Reject control. Requests stay pending until approved or resolved by the server. Stale or unsafe evidence disables approval. AI advice cannot authorise a repair.
