import os

from .config import (NETWORK_NAME, GATEWAY_NAME, GATEWAY_IMAGE, HOST_PORT,
                     CONTAINER_PORT, NGINX_CONF)
from .docker_utils import (run_docker, network_exists, container_exists,
                           container_running)


# ---------------------------------------------------------------------------
# COMMAND: init
# Create the network and start the gateway container.
# ---------------------------------------------------------------------------
def cmd_init(args):
    """
    Bring the cloud online:
      1. create the private network (skip if it exists)
      2. start the nginx gateway (skip if it exists)
    """
    print("== cloudctl init ==")

    # ---- Step 1: the private network --------------------------------------
    if network_exists(NETWORK_NAME):
        print(f"[skip] network '{NETWORK_NAME}' already exists.")
    else:
        print(f"[..]  creating network '{NETWORK_NAME}' ...")
        result = run_docker(["network", "create", NETWORK_NAME], capture=True)
        if result.returncode == 0:
            print(f"[ok]  network '{NETWORK_NAME}' created.")
        else:
            print(f"[err] could not create network: {result.stderr.strip()}")
            return

    # ---- Step 2: the gateway container ------------------------------------
    if container_exists(GATEWAY_NAME):
        print(f"[skip] container '{GATEWAY_NAME}' already exists "
              f"(run 'destroy' first if you want a fresh one).")
        return

    # Safety check: the config file must exist before we try to mount it,
    # otherwise Docker would create a directory in its place or fail oddly.
    if not os.path.isfile(NGINX_CONF):
        print(f"[err] gateway config not found at: {NGINX_CONF}")
        return

    print(f"[..]  starting gateway container '{GATEWAY_NAME}' ...")
    # Build the docker run command piece by piece so it is easy to read:
    result = run_docker(
        [
            "run",
            "-d",                                   # detached (run in background)
            "--name", GATEWAY_NAME,                 # give it a stable name
            "--network", NETWORK_NAME,              # join our private network
            "-p", f"{HOST_PORT}:{CONTAINER_PORT}",  # host 8080 -> container 80
            # Mount our nginx.conf over the default one, read-only (:ro):
            "-v", f"{NGINX_CONF}:/etc/nginx/nginx.conf:ro",
            GATEWAY_IMAGE,                          # the image to run
        ],
        capture=True,
    )
    if result.returncode == 0:
        print(f"[ok]  gateway running. Open http://localhost:{HOST_PORT}")
    else:
        print(f"[err] could not start gateway: {result.stderr.strip()}")


# ---------------------------------------------------------------------------
# Provision step 6: make the gateway route expose.path to the service.
# ---------------------------------------------------------------------------
def wire_gateway(expose_path):
    """
    Ensure the gateway is running with the CURRENT nginx.conf, then verify
    the route actually answers.

    The routing itself lives in gateway/nginx.conf (the 'location /portal'
    block). That file is bind-mounted into the gateway container, so edits
    on the host are already visible inside it - nginx only needs to re-read
    the file. 'nginx -s reload' does that gracefully: workers finish their
    in-flight requests, then new workers start with the new config. No
    rebuild and no container restart required.
    """
    if not container_exists(GATEWAY_NAME):
        print(f"[err] gateway not found - run 'python cloudctl.py init' first.")
        return

    if container_running(GATEWAY_NAME):
        print(f"[..]  reloading gateway config ...")
        result = run_docker(["exec", GATEWAY_NAME, "nginx", "-s", "reload"], capture=True)
        if result.returncode != 0:
            print(f"[err] gateway reload failed: {result.stderr.strip()}")
            return
        print(f"[ok]  gateway config reloaded.")
    else:
        # e.g. after a reboot the gateway sits stopped; just start it - it
        # will read the current config file as it boots.
        print(f"[..]  gateway exists but is stopped - starting it ...")
        result = run_docker(["start", GATEWAY_NAME], capture=True)
        if result.returncode != 0:
            print(f"[err] could not start gateway: {result.stderr.strip()}")
            return
        print(f"[ok]  gateway started.")

    # End-to-end check FROM INSIDE the gateway: busybox wget fetches the
    # exposed path through nginx itself. This catches a bad config (a failed
    # reload silently keeps the old one) and a dead service in one test.
    # We use 127.0.0.1 (not 'localhost'): inside the container 'localhost'
    # resolves to IPv6 ::1 first, but nginx's 'listen 80' binds IPv4 only.
    result = run_docker(
        ["exec", GATEWAY_NAME, "wget", "-q", "-O", "/dev/null",
         f"http://127.0.0.1{expose_path}"],
        capture=True,
    )
    if result.returncode == 0:
        print(f"[ok]  route check passed - service is reachable at "
              f"http://localhost:{HOST_PORT}{expose_path}")
    else:
        print(f"[err] route check failed - the gateway did not get a 200 "
              f"from {expose_path}. Check 'docker logs {GATEWAY_NAME}'.")


# ---------------------------------------------------------------------------
# COMMAND: destroy
# Tear the cloud down: remove the gateway, then the network.
# ---------------------------------------------------------------------------
def cmd_destroy(args):
    """
    Clean everything up:
      1. force-remove the gateway container (stops + removes in one step)
      2. remove the private network
    Each step is skipped gracefully if the thing is already gone.
    """
    print("== cloudctl destroy ==")

    # ---- Step 1: the gateway container ------------------------------------
    if container_exists(GATEWAY_NAME):
        print(f"[..]  removing container '{GATEWAY_NAME}' ...")
        # 'rm -f' stops the container if running, then removes it.
        result = run_docker(["rm", "-f", GATEWAY_NAME], capture=True)
        if result.returncode == 0:
            print(f"[ok]  removed container '{GATEWAY_NAME}'.")
        else:
            print(f"[err] could not remove container: {result.stderr.strip()}")
    else:
        print(f"[skip] container '{GATEWAY_NAME}' not present.")

    # ---- Step 2: the private network --------------------------------------
    # Note: a network can only be removed once no containers are attached,
    # which is why we remove the gateway first.
    if network_exists(NETWORK_NAME):
        print(f"[..]  removing network '{NETWORK_NAME}' ...")
        result = run_docker(["network", "rm", NETWORK_NAME], capture=True)
        if result.returncode == 0:
            print(f"[ok]  removed network '{NETWORK_NAME}'.")
        else:
            print(f"[err] could not remove network: {result.stderr.strip()}")
    else:
        print(f"[skip] network '{NETWORK_NAME}' not present.")

    print("cleanup complete.")
