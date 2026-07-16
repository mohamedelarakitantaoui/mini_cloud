import os
import time

from .config import SERVICE_LABEL, SERVED_BY_CONF, SCRIPT_DIR
from .docker_utils import (run_docker, network_exists, container_exists,
                           container_running, volume_exists)
from .errors import CloudError, SpecError, NotFoundError, DockerError
from .gateway import wire_gateway


# ---------------------------------------------------------------------------
# YAML loading for 'provision'.
# ---------------------------------------------------------------------------
def load_spec_or_raise(path):
    """
    Read and validate a service.yaml file. The Part-7 CORE version:
    returns the spec dict, or raises SpecError whose str() is the exact
    display line the CLI used to print (prefix included), so the printing
    wrapper below stays byte-identical and the API gets a clean message.
    """
    # Import PyYAML here (not at the top of the file) so init/list/destroy
    # still work even if the user has not installed the library yet.
    try:
        import yaml
    except ImportError:
        raise SpecError("ERROR: PyYAML is not installed. Run:  pip install pyyaml")

    # ---- Read the file -----------------------------------------------------
    if not os.path.isfile(path):
        raise SpecError(f"[err] service file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            # safe_load parses plain data only (no arbitrary Python objects),
            # which is the recommended, safe way to read config files.
            spec = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise SpecError(f"[err] could not parse YAML in {path}: {e}")

    # ---- Validate the shape ------------------------------------------------
    # Checking fields up front gives ONE clear error instead of a crash later.
    if not isinstance(spec, dict):
        raise SpecError(f"[err] {path} does not contain a YAML mapping (key: value pairs).")

    # 'expose' left this list in Part 6: a database has no public URL, so a
    # spec without 'expose' is now a valid INTERNAL-ONLY service (provision
    # skips the page-write and gateway-wiring steps for it).
    required_top = ["name", "image", "network", "volume", "resources"]
    for key in required_top:
        if key not in spec:
            raise SpecError(f"[err] service file is missing required field: '{key}'")

    # Nested fields we rely on:
    if "name" not in spec["volume"] or "mount_path" not in spec["volume"]:
        raise SpecError("[err] 'volume' must contain 'name' and 'mount_path'.")
    if "expose" in spec and (
            "path" not in spec["expose"] or "port" not in spec["expose"]):
        raise SpecError("[err] 'expose' must contain 'path' and 'port'.")
    if "memory" not in spec["resources"]:
        raise SpecError("[err] 'resources' must contain 'memory'.")

    # NEW in Part 6: an optional 'env' block (a DB is configured through
    # environment variables). Validate the shape here so create_replica can
    # trust it: a mapping of KEY: value pairs, nothing nested.
    if "env" in spec:
        if not isinstance(spec["env"], dict):
            raise SpecError("[err] 'env' must be a mapping of KEY: value pairs.")
        for key, value in spec["env"].items():
            if isinstance(value, (dict, list)):
                raise SpecError(f"[err] env value for '{key}' must be a plain "
                                f"value, not a nested structure.")

    return spec


def load_service_spec(path):
    """
    The original print-and-return-None interface, now a thin wrapper over
    load_spec_or_raise. Every CLI caller keeps its exact old behavior.
    """
    try:
        return load_spec_or_raise(path)
    except SpecError as e:
        print(e)        # the message IS the display line, prefix and all
        return None


# ---------------------------------------------------------------------------
# Replica creation - shared by 'provision' (replica 1) and 'scale' (2..N),
# so every replica is built with EXACTLY the same settings.
# ---------------------------------------------------------------------------
def create_replica(spec, index):
    """
    Ensure replica '<name>-<index>' of the service exists and is running.

    Beyond the base settings (network, shared volume, memory limit, labels),
    each replica gets a runtime identity:
      --network-alias <name>  : ALL replicas answer to one shared DNS name.
                                Docker's embedded DNS returns every replica's
                                IP for that name, which is what lets the
                                gateway load-balance across them.
      --hostname <name>-<i>   : readable per-container hostname. The mounted
                                served-by.conf makes the replica's nginx stamp
                                it on every response (X-Served-By header), so
                                we can SEE which replica answered.

    Idempotent - three possible states:
      running        -> nothing to do, skip
      exists,stopped -> just start it again (keeps the same volume/config)
      absent         -> create it fresh with 'docker run'
    Returns True if the replica is running afterwards.
    """
    service_name = spec["name"]
    container_name = f"{service_name}-{index}"
    network = spec["network"]
    volume_name = spec["volume"]["name"]
    mount_path = spec["volume"]["mount_path"]
    memory = spec["resources"]["memory"]
    image = spec["image"]

    if container_running(container_name):
        print(f"[skip] container '{container_name}' is already running.")
        return True

    if container_exists(container_name):
        print(f"[..]  container '{container_name}' exists but is stopped - starting it ...")
        result = run_docker(["start", container_name], capture=True)
        if result.returncode == 0:
            print(f"[ok]  container '{container_name}' started.")
            return True
        print(f"[err] could not start container: {result.stderr.strip()}")
        return False

    # Build the docker run command as a list we can extend, because Part 6
    # made two pieces CONDITIONAL on what kind of service the spec describes.
    run_args = [
        "run",
        "-d",                                # detached (run in background)
        "--name", container_name,            # stable, predictable name
        "--network", network,                # join the private cloud network
        # Shared DNS name: every replica registers under the SERVICE name,
        # so 'web-host' resolves to all replica IPs at once:
        "--network-alias", service_name,
        # Per-container hostname (the value X-Served-By will carry):
        "--hostname", container_name,
        # Mount the NAMED volume (volume_name:path). Unlike the gateway's
        # bind mount, this is managed by Docker and persists data. ALL
        # replicas share this ONE volume, so they serve identical content:
        "-v", f"{volume_name}:{mount_path}",
        "--memory", memory,                  # enforce the RAM limit
        # Tag it as one of ours so 'list' can find services by label:
        "--label", SERVICE_LABEL,
        "--label", f"mini-cloud.service={service_name}",
        # NOTE: deliberately NO '-p' flag. Services are internal-only;
        # the gateway is the single door into the cloud.
    ]

    # The X-Served-By snippet is an NGINX config file, so it only makes
    # sense for web services (the ones with an 'expose' block). Mounting it
    # into a database container would just drop a stray file in there.
    if "expose" in spec:
        # Same safety check as the gateway's config in init: the file must
        # exist before we mount it, or Docker creates a directory instead.
        if not os.path.isfile(SERVED_BY_CONF):
            print(f"[err] replica config not found at: {SERVED_BY_CONF}")
            return False
        run_args += ["-v", f"{SERVED_BY_CONF}:/etc/nginx/conf.d/served-by.conf:ro"]

    # NEW in Part 6: pass the spec's env block as -e KEY=VALUE flags. This
    # is how a DB gets its configuration (user/password/database name) -
    # the image reads them at first start. A spec with no env block adds
    # nothing here, so the web-host path is byte-for-byte what it was.
    for key, value in spec.get("env", {}).items():
        run_args += ["-e", f"{key}={value}"]

    run_args.append(image)                   # the image to run, always last

    print(f"[..]  starting container '{container_name}' ...")
    result = run_docker(run_args, capture=True)
    if result.returncode == 0:
        print(f"[ok]  container '{container_name}' running on '{network}' "
              f"(volume '{volume_name}' -> {mount_path}, mem {memory}, "
              f"alias '{service_name}').")
        print(f"      no host port published - reachable only inside the network.")
        return True
    print(f"[err] could not start container: {result.stderr.strip()}")
    return False


def get_replica_indices(service_name):
    """
    Return the sorted list of replica indices that currently EXIST for this
    service (running or stopped - a stopped replica still owns its name, so
    scale must count it). Found via the label provision/scale stamp on them.
    """
    result = run_docker(
        ["ps", "-a", "--filter", f"label=mini-cloud.service={service_name}",
         "--format", "{{.Names}}"],
        capture=True,
    )
    prefix = f"{service_name}-"
    indices = []
    for name in result.stdout.split():
        if name.startswith(prefix) and name[len(prefix):].isdigit():
            indices.append(int(name[len(prefix):]))
    return sorted(indices)


# ---------------------------------------------------------------------------
# Provision step 5: put identifiable content into the service's volume.
# ---------------------------------------------------------------------------
def write_service_page(container_name, service_name, mount_path):
    """
    Write a small index.html INTO the volume (through the running container),
    replacing nginx's stock welcome page so we can PROVE the content is ours.

    Subtlety: we cannot just check 'does index.html exist' - when an EMPTY
    named volume is first mounted, Docker copies the image's files into it,
    so a stock index.html is already there. Instead we grep for our own
    'mini-cloud' marker: if it is present the page is ours and we keep it
    (preserving the original timestamp makes the persistence demo honest);
    if not, we (over)write. Either way, running twice never errors.

    Returns True on success.
    """
    index_path = f"{mount_path}/index.html"

    # Is OUR page already in the volume? grep -q exits 0 only on a match.
    result = run_docker(
        ["exec", container_name, "grep", "-q", "mini-cloud", index_path],
        capture=True,
    )
    if result.returncode == 0:
        print(f"[skip] our page is already in the volume (kept as-is, "
              f"so its original timestamp survives re-provisioning).")
        return True

    # Bake a timestamp into the page: after 'docker rm -f' + re-provision,
    # seeing the OLD timestamp proves the file came from the volume.
    created = time.strftime("%Y-%m-%d %H:%M:%S")
    html = (
        "<!DOCTYPE html>\n"
        "<html>\n"
        f"<head><title>{service_name} - mini-cloud</title></head>\n"
        "<body>\n"
        f"  <h1>{service_name}</h1>\n"
        f"  <p>served by {service_name} - a mini-cloud service</p>\n"
        f"  <p>page written into the volume on: {created}</p>\n"
        "</body>\n"
        "</html>\n"
    )

    print(f"[..]  writing index.html into the volume at {index_path} ...")
    # 'exec -i' + piping the HTML through stdin avoids all shell-quoting
    # problems (the container's sh reads stdin, 'cat' writes it to the file,
    # and the file lands in the volume because index_path is inside the mount).
    result = run_docker(
        ["exec", "-i", container_name, "sh", "-c", f"cat > {index_path}"],
        capture=True,
        input_text=html,
    )
    if result.returncode == 0:
        print(f"[ok]  page written (created {created}).")
        return True
    print(f"[err] could not write page: {result.stderr.strip()}")
    return False


# ---------------------------------------------------------------------------
# COMMAND: provision
# Read a service.yaml and make Docker match it: volume + one container.
# ---------------------------------------------------------------------------
def core_provision(file, say=None):
    """
    The provision CORE (Part 7): same steps as always -
      1. parse + validate the YAML file
      2. check the cloud network exists (user must 'init' first)
      3. create the named volume if it does not exist
      4. start one container '<name>-1' on the network, with the volume
         mounted and the memory limit applied - and NO published host port
      5. write our identifiable index.html into the volume
      6. reload the gateway so expose.path routes to the service, and
         verify the route answers.
    Safe to run twice: every step checks state before acting.

    Returns a result dict and RAISES CloudError subclasses on failure, so
    both front doors can use it: the CLI passes say=print and gets its old
    progress lines; the API passes nothing and gets structured data.
    (Helpers like create_replica still print their own detail lines - in
    API mode those land in the uvicorn console, which is fine: a server
    log showing real work is a feature in a demo.)
    """
    say = say or (lambda _text: None)

    # ---- Step 1: load the service description ------------------------------
    spec = load_spec_or_raise(file)     # raises SpecError with the old text

    service_name = spec["name"]
    image = spec["image"]
    network = spec["network"]
    volume_name = spec["volume"]["name"]
    mount_path = spec["volume"]["mount_path"]
    # Optional since Part 6: a service without 'expose' (the database) is
    # internal-only - no page to write, no gateway route to wire.
    expose_path = spec["expose"]["path"] if "expose" in spec else None

    # Provision always creates replica 1; more replicas are 'scale's job.
    # Naming it '<name>-1' means replicas '-2', '-3'... fit in naturally.
    container_name = f"{service_name}-1"
    replicas = spec.get("replicas", 1)
    if replicas != 1:
        # (plain ASCII in prints: the Windows console chokes on fancy dashes)
        say(f"[note] replicas={replicas} in the YAML - provision creates "
            f"replica 1; run 'python cloudctl.py scale {service_name} "
            f"{replicas}' for the rest.")

    say(f"[..]  provisioning service '{service_name}' from image '{image}'")

    # ---- Step 2: the network must already exist ----------------------------
    # provision does NOT create the network: that is init's job. Failing
    # early with advice beats a confusing 'network not found' from Docker.
    if not network_exists(network):
        raise NotFoundError(f"network '{network}' not found. "
                            f"Run 'python cloudctl.py init' first.")

    # ---- Step 3: the named volume ------------------------------------------
    # A named volume survives container removal, so the service's data
    # persists even if we destroy and re-provision the container.
    if volume_exists(volume_name):
        say(f"[skip] volume '{volume_name}' already exists.")
    else:
        say(f"[..]  creating volume '{volume_name}' ...")
        result = run_docker(["volume", "create", volume_name], capture=True)
        if result.returncode == 0:
            say(f"[ok]  volume '{volume_name}' created.")
        else:
            raise DockerError(f"could not create volume: {result.stderr.strip()}")

    # ---- Step 4: the service container -------------------------------------
    # create_replica handles all three container states (running / stopped /
    # absent) idempotently, and is the SAME helper 'scale' uses for replicas
    # 2..N - so every replica of a service is configured identically.
    # On success we fall through to steps 5 and 6, so a re-run still ends
    # with the page written and the gateway route verified.
    # quiet=True: create_replica already printed the docker error detail.
    if not create_replica(spec, 1):
        raise DockerError(f"could not start replica '{container_name}'",
                          quiet=True)

    # ---- Steps 5+6 are WEB-service steps ------------------------------------
    # An internal-only service (no 'expose' block, e.g. the database) has no
    # web page to write and no gateway route to wire: the image manages its
    # own volume content (postgres initializes its data directory), and by
    # design nothing routes browser traffic to it.
    if expose_path is None:
        say(f"[ok]  '{service_name}' is internal-only (no 'expose' block) - "
            f"no gateway route, reachable by name inside '{network}' only.")
        return {"service": service_name, "container": container_name,
                "internal_only": True, "route": None}

    # ---- Step 5: identifiable content in the volume ------------------------
    if not write_service_page(container_name, service_name, mount_path):
        raise DockerError("could not write the service page into the volume",
                          quiet=True)

    # ---- Step 6: gateway routing for expose.path ----------------------------
    wire_gateway(expose_path)
    return {"service": service_name, "container": container_name,
            "internal_only": False, "route": expose_path}


def cmd_provision(args):
    """CLI front door for provision: print header, run the core, print errors
    exactly as before (the core's 'say' lines are the old progress output)."""
    print("== cloudctl provision ==")
    try:
        core_provision(args.file, say=print)
    except SpecError as e:
        print(e)                        # full display line, prefix included
    except CloudError as e:
        if not e.quiet:                 # quiet = a helper already printed it
            print(f"[err] {e}")


def find_spec_file(service_name, preferred):
    """
    Find the YAML file that defines 'service_name'.

    Try the caller's file first (usually the service.yaml default); if its
    'name' does not match, quietly scan the *.yaml/*.yml files next to this
    script for one that does. This is what lets 'scale app-db 2' find
    db.yaml without the user typing --file db.yaml - the service NAME is
    the identifier, the file is an implementation detail.

    Returns a path, or None if no spec file defines that service.
    """
    try:
        import yaml
    except ImportError:
        return preferred  # let load_service_spec print the install hint

    candidates = [preferred]
    for fname in sorted(os.listdir(SCRIPT_DIR)):
        if fname.endswith((".yaml", ".yml")):
            candidates.append(os.path.join(SCRIPT_DIR, fname))

    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                spec = yaml.safe_load(f)
        except Exception:
            continue  # unreadable/broken YAML is simply not a match
        if isinstance(spec, dict) and spec.get("name") == service_name:
            return path
    return None
