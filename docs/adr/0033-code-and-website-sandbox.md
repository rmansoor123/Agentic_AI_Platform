# ADR-0033: how code and websites from outside are kept apart

**Decision.** `sandbox-runner` runs model-written Python in a container with no network interface, a read-only disk and a memory limit. Each job gets its
own user ID, folder, time limit (30 s) and memory limit, and everything it started is stopped afterwards. Jobs arrive over a socket file that only
`sandbox-tools` shares. `sandbox-tools` also reads websites: plain HTTP, three pages, listed hosts only, each redirect checked again, on a network that
holds nothing but the made-up sites.

**Not done.** The spec suggests gVisor and a browser. Docker Desktop has no gVisor, so jobs share the kernel of the Docker machine: enough against mistakes
and planted code of the usual kind, not against a kernel exploit. A page that needs JavaScript is read without it, and there is no screenshot; the
evidence is a hash of the page. For real use: gVisor or a virtual machine per job.
