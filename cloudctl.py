"""
cloudctl - the mini private cloud's CLI entry point.

All the actual logic lives in the minicloud/ package (config, docker_utils,
gateway, services, scaling, observability, healing); this file is ONLY the
argparse setup and dispatch. Splitting it this way lets other front ends
(the Part 7 FastAPI layer) import the same functions the CLI calls.

Run it from the project root as before:  python cloudctl.py <command>
(Python puts this script's own directory on sys.path, so the minicloud
package imports cleanly no matter which directory you call it from.)
"""
import argparse

from minicloud.config import (MAX_REPLICAS, STORAGE_QUOTA_MB,
                              STORAGE_ALERT_PCT, DB_CONTAINER, DB_PORT)
from minicloud.gateway import cmd_init, cmd_destroy
from minicloud.services import cmd_provision
from minicloud.scaling import cmd_scale
from minicloud.observability import (cmd_list, cmd_metrics, cmd_logs,
                                     cmd_storage, cmd_check_db)
from minicloud.healing import cmd_heal
from minicloud.sandbox import cmd_run
from minicloud.config import SANDBOX_TIMEOUT_S


# ---------------------------------------------------------------------------
# Argument parsing: turn 'init/list/destroy' into clean subcommands.
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        prog="cloudctl",
        description="Mini private cloud controller (Part 6A: + database, "
                    "check-db, storage quota).",
    )
    # 'dest=command' stores which subcommand was chosen; 'required=True'
    # forces the user to pick one instead of running nothing.
    sub = parser.add_subparsers(dest="command", required=True)

    # Each subcommand is wired to its handler function via set_defaults(func=...).
    sub.add_parser("init", help="create the network and start the gateway").set_defaults(func=cmd_init)
    sub.add_parser("list", help="list cloud containers (gateway + services)").set_defaults(func=cmd_list)
    sub.add_parser("destroy", help="remove the gateway and the network").set_defaults(func=cmd_destroy)

    # 'provision' takes the YAML file that describes the service.
    provision = sub.add_parser("provision", help="provision a service from a YAML file")
    provision.add_argument("file", help="path to the service YAML file (e.g. service.yaml)")
    provision.set_defaults(func=cmd_provision)

    # 'scale' takes the service name and the desired replica count.
    scale = sub.add_parser("scale", help=f"scale a service to N replicas (1..{MAX_REPLICAS})")
    scale.add_argument("service", help="service name (must match 'name' in the YAML)")
    # type=int makes argparse reject non-numbers with its own clear error.
    scale.add_argument("replicas", type=int, help=f"desired replica count (1..{MAX_REPLICAS})")
    scale.add_argument("--file", default="service.yaml",
                       help="service YAML file (default: service.yaml)")
    scale.set_defaults(func=cmd_scale)

    # 'metrics' takes an optional scope; only 'service' also takes a name.
    # choices=... makes argparse itself reject an unknown scope clearly.
    metrics = sub.add_parser("metrics", help="show CPU/mem metrics (read-only)")
    metrics.add_argument("scope", nargs="?", default="infra",
                         choices=["infra", "group", "service"],
                         help="infra = whole cloud (default), group = by role, "
                              "service = one service's replicas")
    metrics.add_argument("name", nargs="?",
                         help="service name (only used with the 'service' scope)")
    metrics.set_defaults(func=cmd_metrics)

    # 'logs' takes a service name plus optional replica/line filters.
    logs = sub.add_parser("logs", help="show recent logs for a service's replicas")
    logs.add_argument("service", help="service name (e.g. web-host)")
    logs.add_argument("--replica", type=int,
                      help="show only this replica number (e.g. 2)")
    logs.add_argument("--lines", type=int, default=50,
                      help="lines per replica, passed to 'docker logs --tail' (default 50)")
    logs.set_defaults(func=cmd_logs)

    # 'heal' takes no arguments: it watches ALL service replicas.
    sub.add_parser(
        "heal",
        help="watch service replicas and auto-restart crashed ones (Ctrl+C to stop)",
    ).set_defaults(func=cmd_heal)

    # 'check-db' takes no arguments: web-host -> app-db-1, fixed by design.
    sub.add_parser(
        "check-db",
        help=f"test the private-network path web-host -> {DB_CONTAINER}:{DB_PORT}",
    ).set_defaults(func=cmd_check_db)

    # 'storage' optionally narrows to one service's volumes.
    storage = sub.add_parser(
        "storage",
        help=f"volume usage vs the {STORAGE_QUOTA_MB}MB quota "
             f"(alert at {STORAGE_ALERT_PCT}%)",
    )
    storage.add_argument("service", nargs="?",
                         help="service name (default: all mini-cloud volumes)")
    storage.set_defaults(func=cmd_storage)

    # 'run' executes one .py file in the locked sandbox container.
    run_p = sub.add_parser(
        "run",
        help=f"run a .py file in a locked sandbox container "
             f"(no network, {SANDBOX_TIMEOUT_S}s limit)",
    )
    run_p.add_argument("file", help="path to the python script (max 100KB)")
    run_p.set_defaults(func=cmd_run)

    args = parser.parse_args()
    # Call whichever handler the chosen subcommand set.
    args.func(args)


if __name__ == "__main__":
    main()
