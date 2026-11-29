# HAProxy self-healing with MAPE-K

A closed-loop healer for an HAProxy load balancer. It watches what users actually experience and tells apart several fault types. For each fault it picks the least disruptive repair that is safe *right now*, applies it through the HAProxy runtime API without restarting HAProxy, and checks that real user traffic recovered. If a repair does not work it rolls back and climbs to the next repair, and it learns which repairs work here. When no reviewed repair can help, it escalates instead of guessing.

## See it heal (one command)

```bash
docker build -f Dockerfile.demo -t haproxy-healer-demo . && docker run --rm -p 127.0.0.1:8090:8090 haproxy-healer-demo
# or, with HAProxy installed locally:
PYTHONPATH=src python3 -m platform_healer.demo
```

![Live demo dashboard healing a bad deploy: restart failed verification, replacement running](docs/images/demo-dashboard.png)

Open http://localhost:8090. Inject a crash, an error storm, a bad deploy, a slow replica, a traffic surge, a source-port leak or a shared dependency outage, and watch Detect → Confirm → Plan → Act → Verify → Recovered happen live with the reasoning for every step. Or press **Run the guided tour**. The demo uses a real HAProxy, real replica processes and real HTTP traffic. See the [demo guide](docs/demo.md) for a five-minute script and the headless report (`--scenario all`).

## What it heals

| Fault | How it is recognised | Repair ladder (least disruptive first) |
|---|---|---|
| Replica crash | DOWN in HAProxy **and** the direct probe fails | restart → replace → escalate |
| Error storm | One replica's 5xx ratio is high while peers are clean and its health check still passes | pull + restart → replace → escalate |
| Slow replica | Direct probe ≥ 3× slower than peers | drain (lease) → restart → replace |
| Capacity saturation | Users outside SLO, all workers busy, requests queued | scale out, sized from demand (lease) → escalate |
| Source-port exhaustion | Outgoing source ports full, HAProxy marks servers DOWN, but replicas answer directly | add a source-port range per replica (lease) → escalate |
| Shared dependency outage | Every replica fails alike | **no action**: escalate (restarting or draining would only remove capacity) |
| Unexplained / health-check mismatch / missing telemetry | No supported signature matches | **no action**: escalate with evidence |

Every repair:
- must pass a safety check against the current state, for example "never restart the last serving replica";
- is verified only when the fault has gone **and** independent nonce-checked users are back within SLO;
- if temporary, is held as a lease and reverted when the pressure ends.

Global guardrails apply in every mode: one change at a time, cooldowns, an anti-flapping action budget, no action on stale telemetry, and a fixed, validated runtime-API vocabulary. The modes are *Observe* (plan only), *Assist* (low-risk repairs run, the rest wait for approval) and *Auto*. Design: [docs/healer.md](docs/healer.md).

```
src/platform_healer/healing/   multi-fault engine: detect, playbooks, healer loop, memory, HAProxy runtime client
src/platform_healer/demo/      local lab: HAProxy + replicas + users + chaos + live dashboard + scenario runner
src/platform_healer/*.py       EduCloud gateway deployment: controller, agent, signed-intent root broker
```

Run the tests with `python -m unittest discover -s tests -v`. The healer tests use a fake environment; they are not live evidence. The live demo's headless run (`--scenario all`) exercises real HAProxy, and its report is local demo evidence only.

## EduCloud gateway deployment

**Multi-fault healing on EduCloud:** `python3 scripts/deploy_lab.py --multi-fault` puts three backend replicas and an idle spare behind the real HAProxy on k8s-worker-2. It also runs this healer as the Kubernetes controller. The controller acts only through HMAC-signed intents that the root broker re-checks and journals; HAProxy itself is never restarted. It passed all six scenarios in a single-machine rehearsal with the real broker and HAProxy ([evidence](evidence/educloud-rehearsal.md)). It has **not yet been run on the EduCloud VMs**. Deploy, test and revert steps: [docs/educloud-multi-fault.md](docs/educloud-multi-fault.md).

**Original qualified scope:** the research deployment below heals one fault class, outgoing source-port exhaustion, using a Kubernetes-hosted controller, mTLS, HMAC-signed bounded intents and a root broker with a durable journal. That is the measured study. Without `--multi-fault`, deployment produces exactly that layout.

The motivating scenario is a bank's gateway during a retail traffic peak. The lab uses fictional, nonce-checked HTTP transactions; it processes no payments or customer data.

HAProxy forwards requests to an upstream. Each outgoing TCP connection needs a local source port. In a deliberately small, isolated namespace the approved pool has 32 port numbers. Bounded background connections can exhaust that pool, causing real client requests to fail. The healer correlates failures, proposes expanding the pool to 256, applies the temporary change after authorisation, then verifies fresh client requests while the load continues. HAProxy keeps the same process identity throughout. An unavailable upstream, missing observations, insufficient memory or a reserved-port conflict must **not** trigger this repair.

### Structure

```mermaid
flowchart LR
  Client[Independent client on probe-1] --> Gateway[Real HAProxy on worker-2]
  Gateway --> Upstream[Bounded test upstream]
  Monitor[Monitor and analyse]
  Broker -->|Pull independent observer status over mTLS| Client
  Agent[Non-root node agent] -->|mTLS telemetry| Monitor
  Monitor --> Plan[Typed repair proposal]
  Plan --> Approval{Observe / approval / qualified automation}
  Approval -->|Signed bounded intent over mTLS| Agent
  Agent --> Broker[Root host broker through Unix socket]
  Broker -->|Namespace port range only| Gateway
  Broker --> Journal[(Durable lease and rollback journal)]
  Approval <--> Knowledge[(SQLite Knowledge)]
  Monitor --> Knowledge
  Agent --> Prometheus[Prometheus and Grafana]
  Client --> Prometheus
  Operator[Operator through SSH tunnel] --> Approval
  Monitor -->|Allowlisted numeric evidence| Advisor[Optional Gemini advisor]
  Advisor -->|Unverified suggestions only| Monitor
```

The controller runs in Kubernetes; HAProxy is a constrained host service in its own network namespace. Kubernetes hosts the control software, rather than being the failure being repaired. The broker has a fixed protocol and root-owned policy, not an arbitrary command interface. The controller and agent have no Kubernetes API token or CloudStack credential.

For a detailed explanation, read the [design specification](docs/design.md) and [diagram gallery](docs/diagrams/README.md), including an editable four-page draw.io file. The original architecture view is retained.

### Human control and learning

The optional [human-reviewed Gemini investigation](docs/ai-investigation.md) explains incident evidence and suggests next checks without repair authority. Operators can record manual repairs and their verification evidence. These notes do not qualify automatic procedures. Provider use is disabled until configured; tests with a fake provider are not evidence of live model accuracy.

The [repeated diagnosis-quality comparison](evidence/diagnosis-quality.md) includes 42 real Gemini calls on seven constructed cases. Refined guidance improved full-report rubric compliance from two to six cases; technical caveats and single-reviewer/in-sample limits remain. Fresh-evidence admission and local safety notices protect the workflow independently of model obedience.

- **Watch only (`observe`):** collect evidence and proposals, execute nothing.
- **Ask before repairing (`reviewed`):** a named operator authorises a bounded repair with a reason.
- **Reuse reviewed repairs (`automatic`):** reuse only a procedure explicitly promoted after two distinct verified occurrences after the last failure in the same identity/policy scope.

The gateway requires two consecutive diagnostic observations, then three distinct independent successful checks over at least two seconds for verification. Root-enforced leases, cooldown, fresh admission checks and compare-and-set rollback constrain changes. Failed verification suspends reuse. Learning means remembering verified procedures and their applicability, not LLM training or inventing arbitrary fixes.

### Use it and evaluate it

Start with the [plain-language operator guide](docs/operator-guide.md) for the healer page and monitoring dashboard.

1. Read [architecture](docs/architecture.md), [gateway design](docs/gateway-design.md) and [security boundaries](docs/security.md).
2. Run `python -m unittest discover -s tests -v`.
3. Follow the administrator-only [installation](docs/install.md) and [demo protocol](docs/demo.md).
4. Read [validation](evidence/validation.md) and [research interpretation](docs/research.md). Detailed histories, keys and recovery archives remain private/off-platform.

The live comparison is `experiments/gateway_study.py`: the same bounded load under observe-only, reviewed and automatic control. Scripted approvals are labelled laboratory actions, not measured human response times. The older port/descriptor fixtures remain regression code and historical evidence; they are not additional active products or the primary gateway result.

The follow-up [hard-restart comparison](evidence/restart-comparison.md) tests the simpler alternative: three paired trials under continuing load. Hard restart achieved no sustained recovery; targeted repair recovered in all three trials, with fewer pending-request interruptions. This result is specific to the deliberately constrained lab, not a claim that restarting is always wrong or that a known static setting needs an entire healer.

Support is limited to the qualified Ubuntu 24.04 / Linux 6.8 / K3s lab. No claim of universal deployment, high availability, DORA compliance, production readiness, 50,000 requests/second or zero loss is made. The real gateway uses a synthetic bounded upstream; an enterprise gateway and workload need their own qualification. Original code is MIT licensed; upstream software retains its licences.

See the [operations console guide](docs/operator-guide.md) and [redesign rationale](docs/console-redesign.md).

### Current release status

The PR #15 console and four-chart dashboard were deployed and checked in the signed-in browser on 19 October 2026. Acceptance passed again on 20 October: 11 healthy scrape targets, four populated chart panels, fresh independent transactions, baseline rollback and transport/admission checks. The dashboard has seven query expressions. All 101 tests pass where Node is present; the management host executes 96 and skips five Node view-model tests. See the [completion review](docs/completion-review.md) for scope and remaining limits.
