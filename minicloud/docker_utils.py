import subprocess
import sys


# ---------------------------------------------------------------------------
# Small helper: run a docker command and return the CompletedProcess.
# We centralize subprocess handling here so every command gets the same
# error treatment (friendly messages, no scary raw tracebacks).
# ---------------------------------------------------------------------------
def run_docker(args, capture=False, check=False, input_text=None, timeout=None):
    """
    Run 'docker <args>'.

    args       : list of arguments AFTER the word 'docker', e.g. ["ps"].
    capture    : if True, capture stdout/stderr and return them as text.
    check      : if True, raise CalledProcessError on non-zero exit.
    input_text : if given, this string is piped to the command's stdin
                 (used with 'docker exec -i' to send file content into
                 a container without any quoting headaches).
    timeout    : seconds; if the command runs longer, subprocess raises
                 TimeoutExpired to the CALLER (used by the sandbox's hard
                 limit - note this kills the docker CLI process only, so
                 the caller must 'docker kill' the container itself).
                 Default None = wait forever, exactly as before.

    Returns the subprocess.CompletedProcess object.
    """
    cmd = ["docker"] + args
    try:
        return subprocess.run(
            cmd,
            capture_output=capture,   # grab stdout/stderr only when we need it
            text=True,                # decode bytes -> str for us
            check=check,              # optionally turn failures into exceptions
            input=input_text,         # feed stdin if the caller provided text
            timeout=timeout,          # optional hard limit (sandbox runs)
        )
    except FileNotFoundError:
        # 'docker' executable not found on PATH -> Docker Desktop not installed
        # or not running. Fail with a clear, non-technical message.
        print("ERROR: 'docker' command not found. Is Docker Desktop installed and running?")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Existence checks. These let init/destroy be idempotent (safe to re-run).
# ---------------------------------------------------------------------------
def network_exists(name):
    """Return True if a Docker network with this exact name already exists."""
    # 'docker network inspect' exits 0 if the network exists, non-zero if not.
    # We hide its output because we only care about the success/fail code.
    result = run_docker(["network", "inspect", name], capture=True)
    return result.returncode == 0


def container_exists(name):
    """Return True if a container with this name exists (running OR stopped)."""
    # --filter name=^gateway$  -> exact name match (^ and $ anchor it)
    # --format {{.Names}}      -> print just the name, nothing else
    # -a                       -> include stopped containers too
    result = run_docker(
        ["ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}"],
        capture=True,
    )
    # If the name appears in the output, the container exists.
    return name in result.stdout.split()


def container_running(name):
    """Return True if a container with this name exists AND is running."""
    # Same trick as container_exists, but WITHOUT -a: 'docker ps' alone only
    # lists running containers, so a stopped one will not appear.
    result = run_docker(
        ["ps", "--filter", f"name=^{name}$", "--format", "{{.Names}}"],
        capture=True,
    )
    return name in result.stdout.split()


def volume_exists(name):
    """Return True if a named Docker volume with this exact name exists."""
    # Like network_exists: 'inspect' exits 0 only if the volume is there.
    result = run_docker(["volume", "inspect", name], capture=True)
    return result.returncode == 0
