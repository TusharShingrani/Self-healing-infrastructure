# Local demo run

Real HAProxy 2.x, real replica processes and real HTTP traffic on loopback. This is local demo evidence, not EduCloud gateway evidence.

| Scenario | Diagnosis | Detected | Repairs (outcome) | Recovered | Worst user success | Result |
|---|---|---|---|---|---|---|
| Replica crash | replica_down | 2.0 s | restart_replica (verified) | 6.0 s | 96.9% | pass |
| Error storm | error_storm | 2.9 s | restart_replica (verified) | 7.9 s | 78.3% | pass |
| Bad deploy (escalation) | error_storm | 2.9 s | restart_replica (rolled_back), replace_replica (verified) | 13.9 s | 76.4% | pass |
| Slow replica | slow_replica | 2.3 s | drain_replica (verified) | 6.3 s | 100.0% | pass |
| Traffic surge | capacity_saturation | 2.3 s | scale_out (verified) | 7.3 s | 100.0% | pass |
| Source-port exhaustion | source_port_exhaustion | 3.3 s | extend_port_pool (verified) | 7.3 s | 100.0% | pass |
| Shared dependency outage (no blind repair) | error_storm, shared_dependency_failure | 6.2 s | none: escalated | - | 14.5% | pass |
