import os

from .config import MAX_REPLICAS
from .docker_utils import run_docker
from .errors import (CloudError, SpecError, NotFoundError, ConflictError,
                     BadInputError, DockerError)
from .services import (load_spec_or_raise, create_replica,
                       get_replica_indices, find_spec_file)


# ---------------------------------------------------------------------------
# COMMAND: scale
# Grow or shrink a service to N identical replicas (1..MAX_REPLICAS).
# ---------------------------------------------------------------------------
def core_scale(service, replicas, file="service.yaml", say=None):
    """
    The scale CORE (Part 7). Same logic as always:
      1. load + validate the YAML, confirm the requested name matches it
      2. validate the count (1..MAX_REPLICAS)
      3. compare the desired set {1..N} against the replicas that exist
      4. scale UP  -> create the missing indices (2, then 3) with
                      create_replica, the same helper provision uses,
                      so new replicas are identical to replica 1
      5. scale DOWN-> remove the highest-numbered replicas first
    Idempotent: scaling to the current count changes nothing.

    The gateway is deliberately NOT touched here. All replicas share the
    network alias '<name>', and the gateway resolves that alias at request
    time - so it discovers the new replica set by itself within the
    resolver's 5s TTL. That is DNS-based service discovery.

    Returns {"service", "changed", "before", "created", "removed", "after"}
    and raises CloudError subclasses; the CLI passes say=print for its old
    progress lines, the API reads the dict and maps exceptions to HTTP.
    """
    say = say or (lambda _text: None)

    # ---- Step 1: find + load the service description ------------------------
    # The service NAME is what the user thinks in; the YAML file is just
    # where it lives. Look the file up by name so 'scale app-db 2' works
    # without --file db.yaml.
    spec_file = find_spec_file(service, file)
    if spec_file is None:
        raise NotFoundError(f"no YAML file here defines a service named "
                            f"'{service}' - try 'python cloudctl.py list'.")

    spec = load_spec_or_raise(spec_file)

    service_name = spec["name"]

    # NEW in Part 6: a stateful service can declare 'scalable: false'.
    # The DB does, and the refusal is architectural, not arbitrary: all
    # replicas of a service share ONE volume, and two postgres processes
    # writing the same data directory would corrupt it. The web tier is
    # stateless (its replicas only READ the shared volume), which is
    # exactly why IT can scale. Stateless scales; stateful does not.
    if spec.get("scalable", True) is False:
        raise ConflictError(f"'{service_name}' is a single-instance service "
                            f"(scalable: false in {os.path.basename(spec_file)}) - a "
                            f"database cannot run twice on one data volume. Scaling is "
                            f"for the stateless web tier.")

    # ---- Step 2: validate the requested count ------------------------------
    n = replicas
    if n < 1 or n > MAX_REPLICAS:
        raise BadInputError(f"replicas must be between 1 and {MAX_REPLICAS} (got {n}). "
                            f"The last replica is never removed (minimum is 1), and the "
                            f"spec caps a service at {MAX_REPLICAS}.")

    # ---- Step 3: desired vs current -----------------------------------------
    current = get_replica_indices(service_name)
    if not current:
        raise NotFoundError(f"no replicas of '{service_name}' found - run "
                            f"'python cloudctl.py provision {os.path.basename(spec_file)}' first.")

    before = ", ".join(f"{service_name}-{i}" for i in current)
    say(f"[..]  current replicas: {before}")

    # Set arithmetic gives us exactly what to do in both directions:
    # missing indices get created (lowest first, so 2 fills before 3),
    # extra indices get removed (highest first, so -3 goes before -2).
    desired = set(range(1, n + 1))
    to_create = sorted(desired - set(current))
    to_remove = sorted(set(current) - desired, reverse=True)

    if not to_create and not to_remove:
        say(f"[skip] '{service_name}' is already at {n} replica(s) - "
            f"nothing to change.")
        return {"service": service_name, "changed": False,
                "before": before.split(", "), "created": [], "removed": [],
                "after": before.split(", ")}

    # ---- Step 4: scale up ----------------------------------------------------
    created = []
    for i in to_create:
        if not create_replica(spec, i):
            # quiet=True: create_replica already printed the error detail.
            raise DockerError(f"could not create replica '{service_name}-{i}'",
                              quiet=True)
        created.append(f"{service_name}-{i}")

    # ---- Step 5: scale down ---------------------------------------------------
    removed = []
    for i in to_remove:
        name = f"{service_name}-{i}"
        say(f"[..]  removing replica '{name}' ...")
        # 'rm -f' stops the container if running, then removes it.
        result = run_docker(["rm", "-f", name], capture=True)
        if result.returncode != 0:
            raise DockerError(f"could not remove '{name}': {result.stderr.strip()}")
        say(f"[ok]  removed '{name}'.")
        removed.append(name)

    after = [f"{service_name}-{i}" for i in get_replica_indices(service_name)]
    return {"service": service_name, "changed": True,
            "before": before.split(", "), "created": created,
            "removed": removed, "after": after}


def cmd_scale(args):
    """CLI front door for scale: print header, run the core (say=print keeps
    the old progress lines), then print the old summary block on changes."""
    print("== cloudctl scale ==")
    try:
        result = core_scale(args.service, args.replicas, file=args.file,
                            say=print)
    except SpecError as e:
        print(e)                        # full display line, prefix included
        return
    except CloudError as e:
        if not e.quiet:                 # quiet = a helper already printed it
            print(f"[err] {e}")
        return

    if not result["changed"]:
        return                          # the [skip] line already said it all

    # ---- Summary: before/after ------------------------------------------------
    print(f"\nscale summary for '{result['service']}':")
    print(f"  before : {', '.join(result['before'])}")
    if result["created"]:
        print(f"  created: {', '.join(result['created'])}")
    if result["removed"]:
        print(f"  removed: {', '.join(result['removed'])}")
    print(f"  after  : {', '.join(result['after'])}")
    print(f"  gateway: untouched - it discovers the new set via Docker DNS "
          f"(alias '{result['service']}') within ~5s.")
