"""Closed-loop, multi-fault HAProxy healing engine.

The engine is environment-neutral: it reads an ``Observation`` and acts only
through the fixed methods of an ``Actuator``. Nothing in this package runs a
shell command, takes a command from telemetry or accepts free-form repairs.

Monitor  -> ``Observation`` (HAProxy runtime stats + direct replica probes +
            independent client traffic)
Analyse  -> ``detect.diagnose`` (differential diagnosis, causal suppression)
Plan     -> ``playbooks`` ladders ranked by risk and learned outcomes
Execute  -> ``Actuator`` (runtime API / replica supervisor only)
Verify   -> fault cleared *and* real client traffic back within SLO
Knowledge-> ``memory.Memory`` (per fault/action outcomes, used for ranking)
"""
