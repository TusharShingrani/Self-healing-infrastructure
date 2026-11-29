# Scope

This repository concerns closed-loop healing of an HAProxy load balancer: the multi-fault engine in
`src/platform_healer/healing`, its self-contained local demo lab in `src/platform_healer/demo`, and the
VM-hosted HAProxy namespace resource constraint managed by a Kubernetes-hosted MAPE-K controller and agent.
It is not banking business logic, nginx application repair or arbitrary AI commands.

Healing playbooks are reviewed code with computed, bounded parameters; never add free-form or model-generated
repairs. Local demo results are local demo evidence, not EduCloud gateway evidence. New playbooks are not
qualified on the EduCloud gateway until they run behind the signed-intent broker and are separately evaluated.
Read docs/healer.md before changing the engine.

Read README.md, docs/architecture.md and docs/security.md before changing effects.
Keep telemetry freshness, identity, approval, expected-value checks, signed bounded
intents, durable journalling, independent verification and rollback fail-closed.

Run `python -m unittest discover -s tests -v`. Do not call mocked tests live
evidence. A changed kernel value alone does not establish recovered useful work.
Keep private keys, kubeconfigs, tokens, detailed histories and backups out of Git.

The healer bastion, K3s server and monitor are not destructive experiment targets.
Load only the owned bounded gateway or isolated regression fixtures. Never replace the gateway policy with the legacy fixture bootstrap. Automatic I/O priority repair is unsupported
until its effectiveness and safe target have been separately qualified.
