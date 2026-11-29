"""Self-contained live demo: real HAProxy, real upstream replicas, real traffic.

Everything runs on loopback as ordinary processes owned by the demo. Faults are
injected into the demo's own replicas and clients only. Results from this lab
are local demo evidence, not evidence about the EduCloud gateway deployment.
"""
