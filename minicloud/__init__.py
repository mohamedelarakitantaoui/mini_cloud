"""
minicloud - the mini private cloud controller, as a package.

Split out of the original single-file cloudctl.py (a pure move, no behavior
change) so other front ends (the Part 7 FastAPI layer) can import the same
logic the CLI uses:

    config.py         constants (names, ports, quotas, tuning knobs)
    docker_utils.py   run_docker + existence/status checks
    gateway.py        init, destroy, wire_gateway (the nginx entry point)
    services.py       YAML specs, replica creation, provision
    scaling.py        scale (replica-set arithmetic)
    observability.py  list, metrics, logs, storage, check-db (read-only views)
    healing.py        the self-healing watch loop

The CLI entry point stays at the project root: python cloudctl.py <command>.
"""
