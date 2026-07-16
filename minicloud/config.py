import os

# ---------------------------------------------------------------------------
# Constants: the fixed names our cloud uses. Keeping them here means there is
# ONE place to change a name, and every command stays consistent.
# ---------------------------------------------------------------------------
NETWORK_NAME = "mini-cloud-net"     # the private Docker network
GATEWAY_NAME = "gateway"            # the nginx gateway container name
GATEWAY_IMAGE = "nginx:alpine"      # image the gateway runs
HOST_PORT = 8080                    # port on the laptop (your browser)
CONTAINER_PORT = 80                 # port nginx listens on inside the container

# Label we stamp on every provisioned service container. Labels are Docker
# metadata (key=value tags) that let us find "our" containers later with a
# filter, without guessing from names.
SERVICE_LABEL = "mini-cloud.role=service"

# Hard cap from the spec: a service scales between 1 and 3 replicas.
MAX_REPLICAS = 3

# Self-healing ('heal' command) tuning knobs.
# POLL_INTERVAL: how often the watch loop scans the replicas. 3s is fast
# enough to look instant in a demo but far too slow to load the machine.
POLL_INTERVAL = 3
# MAX_RETRIES: how many times we restart the SAME replica before giving up
# on it. This is the anti-"restart storm" valve: a container that crashes
# the moment it starts (bad config, corrupt file) would otherwise be
# restarted forever, burning CPU and flooding the log with noise.
MAX_RETRIES = 3
# Print a quiet "still alive" heartbeat every N polls (N*POLL_INTERVAL
# seconds) when nothing is wrong, so a demo audience can tell the loop is
# watching without it spamming a line every 3 seconds.
HEARTBEAT_POLLS = 10

# Part 6: the database service and the storage quota.
# check-db proves service-to-service networking by connecting from a
# web-host replica to the DB container on its internal port.
DB_CONTAINER = "app-db-1"           # the single DB instance's container name
DB_PORT = 5432                      # postgres' port INSIDE the network
WEB_SERVICE = "web-host"            # the service we test the connection FROM

# Storage quota (from the locked architecture): each volume gets 650MB, and we
# alert once usage crosses 75% of it. The quota is a *measured-service*
# warning - cloudctl reports and alerts, it never deletes data.
STORAGE_QUOTA_MB = 650              # per-volume quota in MB
STORAGE_ALERT_PCT = 75              # alert threshold, percent of quota

# The python sandbox - "serverless" one-shot compute ('run' command).
# A user's .py file executes in a THROWAWAY, locked-down container; these
# knobs are the locks. Each one is defended where it is used (sandbox.py).
SANDBOX_IMAGE = "python:3.12-alpine"   # official, small - and already local
                                       # (the login-app image builds FROM it)
SANDBOX_TIMEOUT_S = 10                 # hard wall-clock limit for a run
SANDBOX_MEMORY = "64m"                 # RAM cap per run
SANDBOX_CPUS = "0.5"                   # at most half a CPU core
SANDBOX_PIDS_LIMIT = 64                # max processes (kills fork bombs)
SANDBOX_MAX_FILE_KB = 100              # reject scripts bigger than this
SANDBOX_MAX_OUTPUT_BYTES = 10 * 1024   # truncate each output stream at 10KB

# Absolute path to gateway/nginx.conf, computed relative to the PROJECT ROOT.
# (This file lives in minicloud/, one level below the root, hence the double
# dirname - the ONLY mechanical change made when the code moved into the
# package.) Using an absolute path (not "gateway/nginx.conf") means the tool
# works no matter which directory you run it from, and Docker on Windows
# requires an absolute host path for bind mounts.
SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NGINX_CONF = os.path.join(SCRIPT_DIR, "gateway", "nginx.conf")

# Shared nginx snippet mounted into every service replica: it makes the
# replica stamp its own hostname on responses (X-Served-By), which is how
# we can SEE the load balancer spreading requests across replicas.
SERVED_BY_CONF = os.path.join(SCRIPT_DIR, "service", "served-by.conf")
