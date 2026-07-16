import sys
import time

from .config import SERVICE_LABEL, POLL_INTERVAL, MAX_RETRIES, HEARTBEAT_POLLS
from .docker_utils import run_docker
from .errors import DockerError


# ---------------------------------------------------------------------------
# Self-healing helpers.
# ---------------------------------------------------------------------------
def heal_timestamp():
    """Short HH:MM:SS timestamp for the heal loop's event lines."""
    return time.strftime("%H:%M:%S")


def get_service_states():
    """
    ONE label-filtered 'docker ps -a' snapshot of every service replica.

    Returns {container_name: state_word} where state_word is the first word
    of docker's status string ('Up', 'Exited', 'Created', ...). One call per
    poll - NOT one per container - so the watch loop stays light even at
    max replicas. '-a' is essential: an Exited container only shows up with
    it, and Exited containers are exactly what heal exists to find.
    """
    result = run_docker(
        ["ps", "-a", "--filter", f"label={SERVICE_LABEL}",
         "--format", "{{.Names}}\t{{.Status}}"],
        capture=True,
    )
    if result.returncode != 0:
        return None  # docker itself failed; caller reports and keeps looping
    states = {}
    for line in result.stdout.strip().splitlines():
        if "\t" not in line:
            continue  # skip anything unexpected rather than crash
        name, status = line.split("\t", 1)
        states[name] = status.split()[0] if status.strip() else "?"
    return states


# ---------------------------------------------------------------------------
# COMMAND: heal
# Failure detection + self-healing: the loop that makes monitoring ACT.
# ---------------------------------------------------------------------------
def cmd_heal(args):
    """
    Watch the service replicas and restart any that crash.

    Runs in the foreground on the laptop as a control-plane process (like a
    tiny kubelet/autohealer), deliberately WITHOUT Docker's --restart
    policy: the healing must be OUR visible, demoable code, the same way a
    real cloud's health-checker is a separate control loop, not a flag.

    THE CORE RULE - crashed vs intentionally removed:
      * A replica that EXISTS but is Exited crashed (or was stopped by a
        failure): scale-down uses 'docker rm', so a stopped-but-present
        container was never removed on purpose. -> HEAL it.
      * A replica that is ABSENT (no container with that name) was removed
        by the operator via scale-down. -> LEAVE it alone.
    This is why heal needs NO desired-state file: the set of PRESENT
    service containers IS the record of what should be running. Healing
    only ever does 'docker start' on an existing container - it can never
    scale up, never recreate, never undo an intentional scale-down.

    'docker start' (not a fresh 'docker run') matters: restarting the SAME
    container keeps its name, hostname, volume mount and - critically - its
    '--network-alias' registration, so the replica rejoins the gateway's
    DNS load-balancing set with its identity (X-Served-By) intact.

    BACKOFF / ANTI-STORM: restart attempts are counted per replica. A
    replica that keeps coming back Exited is crash-looping (bad state no
    restart will fix); after MAX_RETRIES attempts we stop hammering it,
    announce it needs manual attention, and keep watching the others. A
    replica seen healthy (Up) again resets its own counter, so one old
    crash never counts against a future, unrelated one.

    Quiet by default: healing events print loudly with [HEAL] + timestamp;
    when nothing is wrong we only emit a low-noise heartbeat every
    HEARTBEAT_POLLS polls so a live demo can tell the loop is alive.
    Ctrl+C exits cleanly (no traceback).
    """
    print("== cloudctl heal ==")
    print(f"[..]  self-healing loop started - scanning every {POLL_INTERVAL}s, "
          f"max {MAX_RETRIES} restarts per replica (Ctrl+C to stop)")

    attempts = {}   # replica name -> restart attempts since it was last Up
    given_up = set()  # replicas we stopped retrying (manual attention needed)
    polls = 0

    try:
        while True:
            states = get_service_states()
            if states is None:
                print(f"[HEAL {heal_timestamp()}] could not scan containers "
                      f"(docker error) - retrying next poll")
            else:
                # A name we were tracking that no longer appears was REMOVED
                # (scale-down). Forget its counters: absent = intentional.
                for name in list(attempts):
                    if name not in states:
                        attempts.pop(name)
                        given_up.discard(name)

                for name in sorted(states):
                    state = states[name]

                    if state == "Up":
                        # Healthy. If it had a history, it recovered - reset
                        # its counter so future crashes start fresh, and give
                        # a given-up replica (fixed by hand) a clean slate.
                        if name in given_up:
                            print(f"[HEAL {heal_timestamp()}] {name} is back "
                                  f"up (manual fix?) - watching it again")
                            given_up.discard(name)
                        attempts[name] = 0
                        continue

                    if state != "Exited":
                        continue  # 'Created' etc: never started, not a crash

                    # Present but Exited -> it crashed. (Removed-on-purpose
                    # replicas can't reach here: they aren't in the scan.)
                    if name in given_up:
                        continue  # already declared hopeless; skip quietly

                    attempts[name] = attempts.get(name, 0) + 1
                    if attempts[name] > MAX_RETRIES:
                        # It came back Exited even after MAX_RETRIES starts:
                        # it is crash-looping. Stop the restart storm.
                        print(f"[HEAL {heal_timestamp()}] {name} failed "
                              f"{MAX_RETRIES}x - giving up, manual attention "
                              f"needed")
                        given_up.add(name)
                        continue

                    print(f"[HEAL {heal_timestamp()}] {name} down (Exited) - "
                          f"restarting (attempt {attempts[name]}/{MAX_RETRIES}) ...")
                    result = run_docker(["start", name], capture=True)
                    if result.returncode == 0:
                        print(f"[HEAL {heal_timestamp()}] {name} restarted - "
                              f"back in the load-balancer set")
                    else:
                        print(f"[HEAL {heal_timestamp()}] {name} restart "
                              f"FAILED: {result.stderr.strip()}")

                # Low-noise heartbeat so a demo shows the loop is alive.
                polls += 1
                if polls % HEARTBEAT_POLLS == 0:
                    up = sum(1 for s in states.values() if s == "Up")
                    extra = f", {len(given_up)} given up" if given_up else ""
                    print(f"[..]  heartbeat: {up}/{len(states)} replica(s) "
                          f"up{extra} - watching")

            time.sleep(POLL_INTERVAL)
    except KeyboardInterrupt:
        # Clean shutdown: no traceback, exit code 0.
        print(f"\n[HEAL] stopping self-healing loop")
        sys.exit(0)


# ---------------------------------------------------------------------------
# Part 7: heal STATUS as data (for the API / dashboard).
# ---------------------------------------------------------------------------
def core_heal_status():
    """
    Report replica health - the heal loop's raw material - as data.

    Honest limitation, stated plainly: the heal LOOP itself runs as a
    separate foreground CLI process ('python cloudctl.py heal'), so its
    in-memory retry counters and give-up list are not visible from here.
    This core reports what any control-plane process can see: the same
    per-replica states the loop polls. 'unhealthy' (present-but-Exited)
    replicas are exactly the ones the loop would restart on its next tick.
    Starting/stopping the loop over HTTP is deliberately NOT offered in
    Part 7 - heal stays a visible foreground process for the demo.
    """
    states = get_service_states()
    if states is None:
        raise DockerError("could not scan containers (docker error)")
    replicas = [{"name": name, "state": state, "healthy": state == "Up"}
                for name, state in sorted(states.items())]
    return {
        "loop": "runs as a separate CLI process - start it with "
                "'python cloudctl.py heal' (its retry counters live there)",
        "poll_interval_s": POLL_INTERVAL,
        "max_retries": MAX_RETRIES,
        "replicas": replicas,
        "unhealthy": [r["name"] for r in replicas if not r["healthy"]],
    }
