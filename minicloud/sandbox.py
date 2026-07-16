import os
import subprocess
import time
import uuid

from .config import (SANDBOX_IMAGE, SANDBOX_TIMEOUT_S, SANDBOX_MEMORY,
                     SANDBOX_CPUS, SANDBOX_PIDS_LIMIT, SANDBOX_MAX_FILE_KB,
                     SANDBOX_MAX_OUTPUT_BYTES)
from .docker_utils import run_docker
from .errors import CloudError, BadInputError, DockerError


# ---------------------------------------------------------------------------
# COMMAND: run
# The python sandbox - Function-as-a-Service in miniature. The user brings
# code; the cloud brings ephemeral, isolated compute (AWS Lambda's model):
# a locked-down container exists exactly as long as the code runs, then
# vanishes without a trace. User code NEVER executes on the host.
# ---------------------------------------------------------------------------
def _clip(text):
    """Cap one output stream at SANDBOX_MAX_OUTPUT_BYTES. Returns
    (text, was_truncated) - a runaway print loop must not flood the
    console or the API response."""
    if text is None:
        return "", False
    if isinstance(text, bytes):        # TimeoutExpired can carry raw bytes
        text = text.decode("utf-8", errors="replace")
    if len(text) > SANDBOX_MAX_OUTPUT_BYTES:
        return (text[:SANDBOX_MAX_OUTPUT_BYTES]
                + "\n... [output truncated at 10KB]"), True
    return text, False


def core_run(path, say=None):
    """
    Run one .py file inside the sandbox container and return
    {stdout, stderr, exit_code, seconds, timed_out, truncated}.

    Every lock on the container, and the attack it stops:
      --rm             throwaway: the container removes itself when the
                       process exits - a run leaves NO trace to clean up
      --network none   NO network stack at all: the code cannot reach the
                       internet, the DB, other containers, or the host's
                       ports. Deliberately NOT mini-cloud-net.
      --memory 64m     RAM cap: allocating forever gets the process killed
                       by the kernel, not the laptop swapped to death
      --cpus 0.5       at most half a core: a busy-loop cannot starve the
                       machine (or the rest of the cloud)
      --pids-limit 64  max processes/threads: a fork bomb hits the wall at
                       64 and dies instead of exhausting the kernel
      --read-only      the container's own filesystem is immutable: code
                       cannot install anything, drop files, or tamper with
                       the python runtime it runs on
      :ro mount        the user's script is mounted read-only at a fixed
                       path - the code cannot even modify itself
    Plus the timeout below: SANDBOX_TIMEOUT_S seconds of wall clock, then
    the container is killed. Compute is a bounded loan, not a gift.

    Raises BadInputError for bad files; DockerError if docker itself fails.
    """
    say = say or (lambda _text: None)

    # ---- Validate the file BEFORE any docker call ---------------------------
    if not os.path.isfile(path):
        raise BadInputError(f"file not found: {path}")
    if not path.endswith(".py"):
        raise BadInputError(f"'{os.path.basename(path)}' is not a .py file - "
                            f"the sandbox runs python scripts only.")
    size_kb = os.path.getsize(path) / 1024
    if size_kb > SANDBOX_MAX_FILE_KB:
        raise BadInputError(f"script is {size_kb:.0f}KB - the sandbox caps "
                            f"scripts at {SANDBOX_MAX_FILE_KB}KB.")

    # ---- Make sure the image is local so a pull never eats the timeout ------
    # 'docker run' auto-pulls a missing image, but that download would count
    # against the 10s wall clock. Pull explicitly (and visibly) instead.
    if run_docker(["image", "inspect", SANDBOX_IMAGE], capture=True).returncode != 0:
        say(f"[..]  pulling sandbox image '{SANDBOX_IMAGE}' (first run only) ...")
        pulled = run_docker(["pull", SANDBOX_IMAGE], capture=True)
        if pulled.returncode != 0:
            raise DockerError(f"could not pull '{SANDBOX_IMAGE}': "
                              f"{pulled.stderr.strip()}")

    # Unique name so parallel runs never collide, and so the timeout path
    # can 'docker kill' exactly this container. NOTE: deliberately NOT
    # labelled mini-cloud.role=service - list/metrics/heal must never see a
    # sandbox (a "healed" sandbox would resurrect dead user code: a bug).
    # It gets its own label instead, so 'docker ps' can still identify it.
    name = f"sandbox-{uuid.uuid4().hex[:12]}"
    script = os.path.abspath(path)

    say(f"[..]  sandbox '{name}': no network, {SANDBOX_MEMORY} ram, "
        f"{SANDBOX_CPUS} cpu, {SANDBOX_PIDS_LIMIT} pids, read-only fs, "
        f"{SANDBOX_TIMEOUT_S}s limit ...")

    run_args = [
        "run",
        "--rm",                              # throwaway (see docstring)
        "--name", name,                      # so the timeout can kill IT
        "--network", "none",                 # total network isolation
        "--memory", SANDBOX_MEMORY,          # RAM cap
        "--cpus", SANDBOX_CPUS,              # CPU cap
        "--pids-limit", str(SANDBOX_PIDS_LIMIT),  # fork-bomb wall
        "--read-only",                       # immutable container fs
        "--label", "mini-cloud.role=sandbox",     # identifiable, NOT a service
        # The ONLY thing shared with the host: the script, read-only, at a
        # fixed path the command below expects:
        "-v", f"{script}:/sandbox/script.py:ro",
        SANDBOX_IMAGE,
        "python", "/sandbox/script.py",
    ]

    started = time.monotonic()
    try:
        result = run_docker(run_args, capture=True, timeout=SANDBOX_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        # The timeout killed the docker CLI on the laptop, but the CONTAINER
        # is still running inside the VM - kill it by name. '--rm' then
        # removes the corpse automatically. Errors ignored on purpose: the
        # container may have exited in the race window, which is fine.
        run_docker(["kill", name], capture=True)
        seconds = round(time.monotonic() - started, 2)
        stdout, t1 = _clip(e.stdout)   # keep whatever it printed before dying
        stderr, t2 = _clip(e.stderr)
        return {"stdout": stdout, "stderr": stderr, "exit_code": None,
                "seconds": seconds, "timed_out": True,
                "truncated": t1 or t2}

    seconds = round(time.monotonic() - started, 2)
    stdout, t1 = _clip(result.stdout)
    stderr, t2 = _clip(result.stderr)
    return {"stdout": stdout, "stderr": stderr,
            "exit_code": result.returncode, "seconds": seconds,
            "timed_out": False, "truncated": t1 or t2}


def cmd_run(args):
    """CLI front door for the sandbox: run the core, print the two streams
    clearly separated, then the verdict line."""
    print("== cloudctl run ==")
    try:
        result = core_run(args.file, say=print)
    except CloudError as e:
        print(f"[err] {e}")
        return

    print("\n--- stdout " + "-" * 40)
    print(result["stdout"].rstrip() if result["stdout"].strip() else "(no output)")
    print("--- stderr " + "-" * 40)
    print(result["stderr"].rstrip() if result["stderr"].strip() else "(no output)")
    print("-" * 51)

    if result["truncated"]:
        print("[note] output was truncated at 10KB per stream.")
    if result["timed_out"]:
        print(f"[err] timed out after {SANDBOX_TIMEOUT_S}s - container "
              f"killed, nothing kept.")
    elif result["exit_code"] == 0:
        print(f"[ok]  exit code 0 - ran in {result['seconds']}s.")
    else:
        # 137 = killed by the kernel (usually the 64m memory cap)
        hint = " (137 = killed, usually the memory cap)" \
               if result["exit_code"] == 137 else ""
        print(f"[err] exit code {result['exit_code']} - ran in "
              f"{result['seconds']}s{hint}.")