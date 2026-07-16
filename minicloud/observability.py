import re

from .config import (GATEWAY_NAME, SERVICE_LABEL, NETWORK_NAME, DB_CONTAINER,
                     DB_PORT, WEB_SERVICE, STORAGE_QUOTA_MB, STORAGE_ALERT_PCT)
from .docker_utils import run_docker, container_exists, container_running
from .errors import CloudError, NotFoundError, BadInputError
from .services import get_replica_indices


# ---------------------------------------------------------------------------
# Metrics helpers: turn docker's human-formatted numbers back into numbers.
# ---------------------------------------------------------------------------
def parse_size(text):
    """
    Turn a docker size string like '1.534MiB', '656B' or '2.1GB' into BYTES.

    docker stats mixes TWO unit families in one output:
      binary  (KiB/MiB/GiB = x1024) - used for memory columns
      decimal (kB/MB/GB    = x1000) - used for network I/O
    so every suffix gets its own multiplier instead of assuming one family.
    The regex takes 'digits, optional dot, digits' then letters - no fixed
    width assumed ('0B', '656B' and '1.534MiB' all parse). Unknown text
    yields 0.0: a display command must never crash on a value it cannot read.
    """
    units = {
        "b": 1,
        "kb": 10**3, "mb": 10**6, "gb": 10**9, "tb": 10**12,
        "kib": 2**10, "mib": 2**20, "gib": 2**30, "tib": 2**40,
    }
    match = re.fullmatch(r"([\d.]+)\s*([A-Za-z]+)", text.strip())
    if not match:
        return 0.0
    number, unit = match.groups()
    try:
        return float(number) * units.get(unit.lower(), 0)
    except ValueError:
        return 0.0


def parse_percent(text):
    """Turn docker's '0.00%' into the float 0.0 (unknown text -> 0.0)."""
    try:
        return float(text.strip().rstrip("%"))
    except ValueError:
        return 0.0


def format_size(num_bytes):
    """Format a byte count as a human string (binary units, like docker's mem)."""
    for unit in ("B", "KiB", "MiB"):
        if num_bytes < 1024:
            return f"{num_bytes:.1f}{unit}"
        num_bytes /= 1024
    return f"{num_bytes:.2f}GiB"


# ---------------------------------------------------------------------------
# Metrics data collection: which containers are ours + one stats snapshot.
# ---------------------------------------------------------------------------
def get_cloud_containers():
    """
    Return every mini-cloud container as a dict:
      {name, status, role ('gateway'|'service'), service (label value or '')}

    Membership uses the SAME two rules as 'list': the gateway is matched by
    its fixed name, services by the label provision/scale stamp on them.
    Because those are the only filters, unrelated containers on the machine
    can never appear in metrics output. '-a' includes stopped containers -
    an Exited replica is information the operator wants, not noise.
    """
    containers = []

    # The gateway, by exact name. {{.Status}} is docker's human status
    # string ('Up 2 minutes', 'Exited (0) 3 hours ago') - we keep it whole
    # and shorten it at display time.
    result = run_docker(
        ["ps", "-a", "--filter", f"name=^{GATEWAY_NAME}$",
         "--format", "{{.Names}}\t{{.Status}}"],
        capture=True,
    )
    for line in result.stdout.strip().splitlines():
        name, status = line.split("\t", 1)
        containers.append({"name": name, "status": status,
                           "role": "gateway", "service": ""})

    # The services, by label. We also read the per-service label value so
    # 'metrics service <name>' can pick out one service's replicas.
    result = run_docker(
        ["ps", "-a", "--filter", f"label={SERVICE_LABEL}",
         "--format", "{{.Names}}\t{{.Status}}\t{{.Label \"mini-cloud.service\"}}"],
        capture=True,
    )
    services = []
    for line in result.stdout.strip().splitlines():
        name, status, service = line.split("\t", 2)
        services.append({"name": name, "status": status,
                         "role": "service", "service": service})
    # docker ps lists newest-first; sorting by name makes replicas read 1,2,3.
    containers.extend(sorted(services, key=lambda c: c["name"]))
    return containers


def get_stats():
    """
    Take ONE snapshot of docker stats for ALL running containers.

    --no-stream is essential: without it 'docker stats' keeps refreshing
    forever (it is a live top-like view) and this command would never
    return. One call for everything also keeps metrics fast - one stats
    call per container would multiply the ~2s sampling cost.

    Returns {container_name: parsed values}. Stopped containers simply do
    not appear in docker stats output, so they are absent from the dict -
    callers show dashes for them instead of crashing.
    """
    result = run_docker(
        ["stats", "--no-stream", "--format",
         "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.NetIO}}"],
        capture=True,
    )
    stats = {}
    for line in result.stdout.strip().splitlines():
        parts = line.split("\t")
        if len(parts) != 5:
            continue  # skip anything unexpected rather than crash
        name, cpu, mem, mem_pct, net = (p.strip() for p in parts)
        # MemUsage looks like '1.534MiB / 128MiB': used, then the limit.
        used_txt, _, limit_txt = mem.partition("/")
        stats[name] = {
            # raw strings for display (docker's formatting is already good) ...
            "cpu_txt": cpu, "mem_txt": mem, "mem_pct_txt": mem_pct, "net_txt": net,
            # ... parsed numbers for the rollup sums:
            "cpu": parse_percent(cpu),
            "mem_used": parse_size(used_txt),
            "mem_limit": parse_size(limit_txt),
        }
    return stats


def build_metrics_rows(containers, stats):
    """
    Join the container list with the stats snapshot (Part 7 extraction: the
    data half of what print_metrics_table always did, shared by both front
    doors).

    A stopped container is still a row: status 'Exited' and dashes for the
    live numbers (docker stats has nothing to report for it). Returns
    (rows, summary): rows as dicts for the API, summary with the count/up/
    cpu/mem rollup both printers need.
    """
    rows = []
    count = up = 0
    cpu_sum = mem_sum = 0.0
    for c in containers:
        count += 1
        # First word of docker's status string is the state: 'Up' / 'Exited'
        # / 'Created'. That is exactly the Up/Exited summary we want.
        state = c["status"].split()[0] if c["status"] else "?"
        s = stats.get(c["name"])
        if s is None:
            rows.append({"name": c["name"], "state": state, "up": False,
                         "cpu": "-", "mem": "-", "mem_pct": "-", "net": "-"})
        else:
            up += 1
            cpu_sum += s["cpu"]
            mem_sum += s["mem_used"]
            rows.append({"name": c["name"], "state": state, "up": True,
                         "cpu": s["cpu_txt"], "mem": s["mem_txt"],
                         "mem_pct": s["mem_pct_txt"], "net": s["net_txt"]})
    summary = {"count": count, "up": up, "cpu_pct": round(cpu_sum, 2),
               "mem_used_bytes": mem_sum,
               "mem_used_human": format_size(mem_sum)}
    return rows, summary


def print_metrics_table(containers, stats):
    """
    Print one aligned table of per-container metric rows (the display half:
    the numbers come from build_metrics_rows above). Returns
    (count, up, cpu_sum, mem_used_sum) so the caller can print its
    footer/subtotal without walking the data twice.
    """
    header = ("NAME", "STATUS", "CPU %", "MEM USAGE / LIMIT", "MEM %", "NET I/O")
    data, summary = build_metrics_rows(containers, stats)
    rows = [(r["name"], r["state"], r["cpu"], r["mem"], r["mem_pct"], r["net"])
            for r in data]
    # Each column is as wide as its longest value - nothing gets truncated.
    widths = [max(len(str(r[i])) for r in [header] + rows)
              for i in range(len(header))]
    for r in [header] + rows:
        print("  ".join(str(v).ljust(w) for v, w in zip(r, widths)))
    return (summary["count"], summary["up"], summary["cpu_pct"],
            summary["mem_used_bytes"])


# ---------------------------------------------------------------------------
# COMMAND: metrics
# Read-only observability, in the monitor's three scopes.
# ---------------------------------------------------------------------------
def cmd_metrics(args):
    """
    Show CPU/memory metrics for the cloud, per scope:
      infra   (default) - every cloud container in one table + grand total.
                          The operator's "is everything healthy?" glance.
      group             - subtotals by ROLE: the gateway group vs the
                          services group. The middle zoom level.
      service <name>    - one logical service's replicas + a rollup line.
                          For "how is web-host doing?" specifically.

    Status comes from 'docker ps -a'; live numbers from ONE
    'docker stats --no-stream' snapshot joined by container name.
    Strictly read-only: nothing is started, stopped or restarted here.
    """
    print("== cloudctl metrics ==")

    containers = get_cloud_containers()
    if not containers:
        print("(no mini-cloud containers found - run 'init' and 'provision' first)")
        return
    stats = get_stats()

    # ---- scope: service <name> ----------------------------------------------
    if args.scope == "service":
        if not args.name:
            print("[err] scope 'service' needs a name - try: "
                  "python cloudctl.py metrics service web-host")
            return
        replicas = [c for c in containers if c["service"] == args.name]
        if not replicas:
            known = sorted({c["service"] for c in containers if c["service"]})
            hint = f" Known services: {', '.join(known)}." if known else ""
            print(f"[err] no service named '{args.name}' found.{hint}")
            return
        print(f"\nSERVICE '{args.name}':")
        count, up, cpu, mem = print_metrics_table(replicas, stats)
        print(f"\nrollup: {count} replica(s) ({up} up), "
              f"cpu {cpu:.2f}%, mem {format_size(mem)} used")
        return

    if args.name:
        print(f"[note] name '{args.name}' ignored - only the 'service' scope takes one.")

    # ---- scope: group ---------------------------------------------------------
    if args.scope == "group":
        for title, role in (("GATEWAY", "gateway"), ("SERVICES", "service")):
            members = [c for c in containers if c["role"] == role]
            print(f"\n{title}:")
            if not members:
                print("(none)")
                continue
            count, up, cpu, mem = print_metrics_table(members, stats)
            print(f"subtotal: {count} container(s) ({up} up), "
                  f"cpu {cpu:.2f}%, mem {format_size(mem)} used")
        return

    # ---- scope: infra (the default) -------------------------------------------
    print("\nINFRA (whole cloud):")
    count, up, cpu, mem = print_metrics_table(containers, stats)
    print(f"\ntotal: {count} container(s), {up} up, "
          f"cpu {cpu:.2f}%, mem {format_size(mem)} used across the cloud")


# ---------------------------------------------------------------------------
# Part 7 read cores: the same membership + stats data the CLI tables show,
# returned as plain dicts for the API. All docker interaction goes through
# the SAME helpers the CLI uses (get_cloud_containers, get_stats,
# build_metrics_rows) - nothing is re-implemented, only re-arranged.
# ---------------------------------------------------------------------------
def core_services():
    """
    The 'list' view as data: the gateway plus every service grouped with
    its replicas and an up-count - the shape a dashboard's service cards
    want. Read-only, label-scoped membership like everything else.
    """
    containers = get_cloud_containers()
    gateway = [{"name": c["name"], "status": c["status"],
                "state": c["status"].split()[0] if c["status"] else "?"}
               for c in containers if c["role"] == "gateway"]

    services = {}
    for c in containers:
        if c["role"] != "service":
            continue
        entry = services.setdefault(c["service"], {"name": c["service"],
                                                   "replicas": []})
        entry["replicas"].append({
            "name": c["name"], "status": c["status"],
            "state": c["status"].split()[0] if c["status"] else "?",
        })
    for entry in services.values():
        entry["count"] = len(entry["replicas"])
        entry["up"] = sum(1 for r in entry["replicas"] if r["state"] == "Up")

    return {"gateway": gateway,
            "services": [services[k] for k in sorted(services)]}


def core_metrics(scope="infra", name=None):
    """
    The metrics view as data, same three scopes as the CLI:
      infra          -> one table of everything + a grand total
      group          -> gateway subtotal vs services subtotal
      service <name> -> one service's replicas + rollup
    Raises BadInputError/NotFoundError exactly where the CLI prints [err].
    """
    if scope not in ("infra", "group", "service"):
        raise BadInputError(f"unknown scope '{scope}' - use infra, group or "
                            f"service.")
    containers = get_cloud_containers()
    stats = get_stats()

    if scope == "service":
        if not name:
            raise BadInputError("scope 'service' needs a name - e.g. "
                                "/api/metrics?scope=service&name=web-host")
        subset = [c for c in containers if c["service"] == name]
        if not subset:
            known = sorted({c["service"] for c in containers if c["service"]})
            hint = f" Known services: {', '.join(known)}." if known else ""
            raise NotFoundError(f"no service named '{name}' found.{hint}")
        rows, summary = build_metrics_rows(subset, stats)
        return {"scope": "service", "service": name,
                "rows": rows, "summary": summary}

    if scope == "group":
        groups = {}
        for title, role in (("gateway", "gateway"), ("services", "service")):
            members = [c for c in containers if c["role"] == role]
            rows, summary = build_metrics_rows(members, stats)
            groups[title] = {"rows": rows, "summary": summary}
        return {"scope": "group", "groups": groups}

    rows, summary = build_metrics_rows(containers, stats)
    return {"scope": "infra", "rows": rows, "summary": summary}


# ---------------------------------------------------------------------------
# COMMAND: logs
# One-shot, read-only view of recent logs for a service's replicas.
# ---------------------------------------------------------------------------
def cmd_logs(args):
    """
    Show recent 'docker logs' output for every replica of a service (or a
    single one with --replica N), each block headed with the replica name
    so the mixed output stays readable.

    Deliberately one-shot: we never pass -f/--follow, so the command always
    returns instead of streaming forever. --lines maps straight onto
    'docker logs --tail N'. Read-only - container state is never touched.
    """
    print("== cloudctl logs ==")

    if args.lines < 1:
        print(f"[err] --lines must be a positive number (got {args.lines}).")
        return

    # Which replicas exist (running or stopped - stopped logs still readable)?
    indices = get_replica_indices(args.service)
    if not indices:
        print(f"[err] no service named '{args.service}' found - "
              f"try 'python cloudctl.py list' to see what exists.")
        return

    if args.replica is not None:
        if args.replica not in indices:
            existing = ", ".join(f"{args.service}-{i}" for i in indices)
            print(f"[err] replica '{args.service}-{args.replica}' does not "
                  f"exist. Existing replicas: {existing}")
            return
        indices = [args.replica]

    for i in indices:
        name = f"{args.service}-{i}"
        print(f"\n=== {name} (last {args.lines} lines) ===")
        result = run_docker(["logs", "--tail", str(args.lines), name], capture=True)
        if result.returncode != 0:
            print(f"[err] could not read logs: {result.stderr.strip()}")
            continue
        # nginx writes its access log to stdout and its error log to stderr,
        # and docker keeps the streams separate - show both, access first.
        output = (result.stdout.strip() + "\n" + result.stderr.strip()).strip()
        print(output if output else "(no log output)")


# ---------------------------------------------------------------------------
# COMMAND: check-db
# Prove web-tier -> database connectivity over the private network.
# ---------------------------------------------------------------------------
def cmd_check_db(args):
    """
    From INSIDE a running web-host replica, open a TCP connection to the
    database container on its internal port. This is Part 6's version of
    Part 2's curl proof: it demonstrates container-to-container networking
    BY NAME on the private network.

    Mechanism: 'docker exec <web-replica> nc -z -w 3 app-db-1 5432'.
      * nc is busybox netcat, already inside the nginx:alpine image.
      * -z = "zero-I/O" scan mode: connect, then close - no data is sent,
        so this cannot touch the database's contents. Read-only by design.
      * -w 3 = a 3-second timeout so a dead DB answers fast, not never.
      * 'app-db-1' resolves via Docker's embedded DNS (127.0.0.11) because
        BOTH containers sit on mini-cloud-net; exit code 0 = TCP connected.
    Reaching app-db-1:5432 from web-host-N without any published port is
    the whole point: the two services talk privately, laptop excluded.
    """
    print("== cloudctl check-db ==")

    # Find a RUNNING web replica to test from (any one will do - they are
    # identical). We scan by label, same membership rule as everywhere else.
    indices = get_replica_indices(WEB_SERVICE)
    source = None
    for i in indices:
        name = f"{WEB_SERVICE}-{i}"
        if container_running(name):
            source = name
            break
    if source is None:
        print(f"[err] no running '{WEB_SERVICE}' replica to test from - "
              f"run 'python cloudctl.py provision service.yaml' first.")
        return

    # The DB must at least exist; a clear message beats nc's timeout.
    if not container_running(DB_CONTAINER):
        state = "exists but is not running" if container_exists(DB_CONTAINER) \
                else "does not exist - run 'python cloudctl.py provision db.yaml'"
        print(f"[err] database '{DB_CONTAINER}' {state}.")
        return

    print(f"[..]  testing TCP connection {source} -> {DB_CONTAINER}:{DB_PORT} "
          f"(inside '{NETWORK_NAME}') ...")
    result = run_docker(
        ["exec", source, "nc", "-z", "-w", "3", DB_CONTAINER, str(DB_PORT)],
        capture=True,
    )
    if result.returncode == 0:
        print(f"[ok]  reachable: {source} connected to {DB_CONTAINER}:{DB_PORT} "
              f"by name over the private network.")
        print(f"      (no host port involved - this path exists ONLY inside "
              f"'{NETWORK_NAME}'.)")
    else:
        detail = result.stderr.strip() or "connection failed or timed out"
        print(f"[err] NOT reachable: {source} could not connect to "
              f"{DB_CONTAINER}:{DB_PORT} ({detail}). "
              f"Check 'python cloudctl.py logs app-db'.")


# ---------------------------------------------------------------------------
# COMMAND: storage
# Measured service: per-volume disk usage vs the quota, with an alert.
# ---------------------------------------------------------------------------
def get_service_volumes():
    """
    Map each mini-cloud named volume to how it is used:
      {volume_name: {"mount": path, "service": name, "containers": [names],
                     "running": [names]}}

    Discovered from the service containers themselves (label-scoped, so
    only OUR volumes are ever listed): one 'docker ps -a' for the names and
    one 'docker inspect' for ALL of them at once - inspect accepts many
    names per call, so this stays at two docker calls total. Bind mounts
    (nginx snippets etc.) are skipped: quotas apply to data volumes only.
    """
    result = run_docker(
        ["ps", "-a", "--filter", f"label={SERVICE_LABEL}",
         "--format", "{{.Names}}\t{{.State}}\t{{.Label \"mini-cloud.service\"}}"],
        capture=True,
    )
    names, state_of, service_of = [], {}, {}
    for line in result.stdout.strip().splitlines():
        if line.count("\t") != 2:
            continue
        name, state, service = line.split("\t")
        names.append(name)
        state_of[name] = state          # 'running' / 'exited' / ...
        service_of[name] = service
    if not names:
        return {}

    # One inspect for every container: print 'container<TAB>volume:mount'
    # per volume mount (Type "volume" filters out the bind mounts).
    result = run_docker(
        ["inspect", "--format",
         '{{$n := .Name}}{{range .Mounts}}{{if eq .Type "volume"}}'
         '{{$n}}\t{{.Name}}\t{{.Destination}}\n{{end}}{{end}}'] + names,
        capture=True,
    )
    volumes = {}
    for line in result.stdout.strip().splitlines():
        if line.count("\t") != 2:
            continue
        cname, vol, dest = line.split("\t")
        cname = cname.lstrip("/")       # inspect prefixes names with '/'
        info = volumes.setdefault(vol, {"mount": dest, "containers": [],
                                        "running": [],
                                        "service": service_of.get(cname, "?")})
        info["containers"].append(cname)
        if state_of.get(cname) == "running":
            info["running"].append(cname)
    return volumes


def core_storage(service=None):
    """
    The storage CORE (Part 7): disk usage of the mini-cloud volumes against
    the quota, as data.

    Measurement: 'du -sm <mount_path>' EXEC'D INSIDE a running container
    that mounts the volume. Chosen over 'docker system df -v' because df
    scans every image/volume on the machine (slow) and its size column is
    lossily rounded ('1.2MB'), while du measures the exact directory, in
    MB, right inside the WSL2 VM where the volume actually lives - and we
    already know a container that mounts it.

    Quota math: used_mb out of STORAGE_QUOTA_MB, percentage = used/quota
    x100. At or above STORAGE_ALERT_PCT (75%) the entry's status becomes
    'alert'. READ-ONLY on purpose: like a real cloud's usage warning, it
    measures and warns; it never deletes data or stops a service.
    (Enforcement that acts would be a policy decision, not monitoring.)

    Returns {"quota_mb", "alert_pct", "volumes": [entries]} where each
    entry's status is 'ok' / 'alert' / 'unmeasured' / 'error'.
    """
    volumes = get_service_volumes()
    if service:
        volumes = {v: info for v, info in volumes.items()
                   if info["service"] == service}
        if not volumes:
            raise NotFoundError(f"no volumes found for a service named "
                                f"'{service}' - try 'python cloudctl.py list'.")

    report = {"quota_mb": STORAGE_QUOTA_MB, "alert_pct": STORAGE_ALERT_PCT,
              "volumes": []}
    for vol in sorted(volumes):
        info = volumes[vol]
        entry = {"volume": vol, "service": info["service"],
                 "mount": info["mount"]}
        if not info["running"]:
            # du needs a live container to exec into; measuring a stopped
            # service's volume would mean starting things - and a report
            # command must never change state.
            entry.update(status="unmeasured",
                         detail="no running container mounts it - cannot "
                                "measure now")
            report["volumes"].append(entry)
            continue

        container = info["running"][0]
        # du -s = one summary line, -m = in MB. Busybox du (alpine) and GNU
        # du (postgres image) both support these flags.
        result = run_docker(
            ["exec", container, "du", "-sm", info["mount"]],
            capture=True,
        )
        fields = result.stdout.split()
        if result.returncode != 0 or not fields or not fields[0].isdigit():
            entry.update(status="error",
                         detail=result.stderr.strip() or "unexpected du output")
            report["volumes"].append(entry)
            continue

        used_mb = int(fields[0])
        pct = round(used_mb * 100.0 / STORAGE_QUOTA_MB, 1)
        entry.update(used_mb=used_mb, pct=pct,
                     status="alert" if pct >= STORAGE_ALERT_PCT else "ok",
                     alert=pct >= STORAGE_ALERT_PCT)
        report["volumes"].append(entry)
    return report


def cmd_storage(args):
    """CLI front door for storage: run the core, print each entry exactly
    as before ([note]/[err]/[ok]/[ALERT] per the entry's status)."""
    print("== cloudctl storage ==")

    try:
        report = core_storage(args.service)
    except CloudError as e:
        print(f"[err] {e}")
        return

    if not report["volumes"]:
        print("(no service volumes found - provision a service first)")
        return

    print(f"quota: {STORAGE_QUOTA_MB}MB per volume, alert at "
          f"{STORAGE_ALERT_PCT}%\n")

    for entry in report["volumes"]:
        vol = entry["volume"]
        if entry["status"] == "unmeasured":
            print(f"[note] volume '{vol}' (service '{entry['service']}'): "
                  f"{entry['detail']}.")
            continue
        if entry["status"] == "error":
            print(f"[err] could not measure '{vol}': {entry['detail']}")
            continue

        line = (f"volume '{vol}' (service '{entry['service']}', "
                f"{entry['mount']}): {entry['used_mb']}MB / "
                f"{STORAGE_QUOTA_MB}MB ({entry['pct']:.1f}%)")
        if entry["status"] == "alert":
            print(f"[ALERT] {line} - over {STORAGE_ALERT_PCT}% of quota! "
                  f"Free up space or raise the quota.")
        else:
            print(f"[ok]  {line}")


# ---------------------------------------------------------------------------
# COMMAND: list
# Show the containers that belong to this cloud.
# ---------------------------------------------------------------------------
def cmd_list(args):
    """
    Show the cloud's containers in two sections:
      GATEWAY  - the single entry point (matched by its fixed name)
      SERVICES - everything provisioned from a service.yaml (matched by the
                 label we stamp on them in cmd_provision)
    We use -a for both so stopped containers show up too - 'Exited' in the
    STATUS column is useful information, not something to hide.
    """
    print("== cloudctl list ==")
    table_format = "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"

    # ---- Section 1: the gateway --------------------------------------------
    print("\nGATEWAY:")
    result = run_docker(
        [
            "ps", "-a",                                  # include stopped
            "--filter", f"name=^{GATEWAY_NAME}$",        # exact name match
            "--format", table_format,
        ],
        capture=True,
    )
    output = result.stdout.strip()
    # docker always prints the header row; a header-only result means no rows.
    if not output or len(output.splitlines()) <= 1:
        print("(no gateway - have you run 'init'?)")
    else:
        print(output)

    # ---- Section 2: provisioned services -----------------------------------
    # We find services by the label provision stamped on them. This is more
    # precise than filtering by network: it still works for a stopped
    # container and can never accidentally match unrelated containers.
    print("\nSERVICES:")
    result = run_docker(
        [
            "ps", "-a",
            "--filter", f"label={SERVICE_LABEL}",        # only our services
            "--format", table_format,
        ],
        capture=True,
    )
    output = result.stdout.strip()
    if not output or len(output.splitlines()) <= 1:
        print("(no services provisioned - try 'provision service.yaml')")
    else:
        print(output)
