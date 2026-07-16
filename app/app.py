"""
login-app - Part 6B demo payload: a tiny signup/login site.

THIS IS THE TENANT'S APP, NOT A CLOUD FEATURE. The mini-cloud stays open
(anyone can provision); this login lives INSIDE a deployed website, using
the provisioned compute (this container) and provisioned storage (app-db)
- exactly like a real cloud, where the platform hands you infrastructure
and your app handles its own users.

The whole request path is private except the gateway:
    browser -> gateway:8080 (/app) -> app-login-1:8000 -> app-db-1:5432

A proof, not a product: one file, no framework beyond Flask, HTML inline.
"""
import hashlib
import hmac
import os
import secrets
import time

import psycopg                      # postgres driver (psycopg 3)
from flask import Flask, request
from markupsafe import escape       # HTML-escape user input before echoing it

app = Flask(__name__)

# ---------------------------------------------------------------------------
# DB connection settings - from the ENVIRONMENT, never hardcoded. app.yaml's
# 'env:' block injects these at provision time (the same mechanism that
# configured the DB itself in Part 6A). 'app-db-1' resolves via Docker's
# embedded DNS because both containers sit on mini-cloud-net.
# ---------------------------------------------------------------------------
DB_SETTINGS = {
    "host":     os.environ.get("DB_HOST", "app-db-1"),
    "port":     int(os.environ.get("DB_PORT", "5432")),
    "dbname":   os.environ.get("DB_NAME", "appdb"),
    "user":     os.environ.get("DB_USER", "appuser"),
    "password": os.environ.get("DB_PASSWORD", ""),   # sandbox demo credential
    "connect_timeout": 3,           # fail fast if the DB is down (nicer demo)
}

# The app's own volume (app.yaml mounts app-login-data here). The app is
# STATELESS - users live in the DB - but it appends a small audit log so the
# volume is genuinely used and 'cloudctl storage' has something to meter.
LOG_FILE = "/data/app.log"


def log_event(text):
    """Append one timestamped line to the app's log volume (best-effort)."""
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass                        # a missing volume must never break signup


# ---------------------------------------------------------------------------
# Password hashing. NO plaintext is ever stored: we keep 'salt$sha256(salt+
# password)'. The random per-user salt means two users with the same password
# get different hashes, and rainbow tables are useless.
# NOTE for the demo: real apps use a SLOW hash designed for passwords
# (bcrypt / argon2) so brute-forcing a stolen table is expensive; sha256 is
# fine to demonstrate the principle in a sandbox.
# ---------------------------------------------------------------------------
def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.sha256((salt + password).encode()).hexdigest()
    return f"{salt}${digest}"


def verify_password(stored, password):
    salt, _, expected = stored.partition("$")
    digest = hashlib.sha256((salt + password).encode()).hexdigest()
    # compare_digest = constant-time comparison (no timing side channel).
    return hmac.compare_digest(digest, expected)


# ---------------------------------------------------------------------------
# Tiny HTML helpers - inline templates keep the whole app in one file.
# ---------------------------------------------------------------------------
STYLE = """
<style>
  body { font-family: sans-serif; max-width: 26em; margin: 3em auto; }
  form { border: 1px solid #999; padding: 1em; margin-bottom: 1em; }
  .ok  { color: #060; }  .err { color: #a00; }
</style>
"""


def page(body):
    return f"<!DOCTYPE html><html><head><title>mini-cloud login demo</title>{STYLE}</head><body>{body}</body></html>"


FORMS = """
<h1>mini-cloud login demo</h1>
<p>a tenant app: served by app-login, users stored in app-db</p>
<form method="post" action="/app/signup">
  <h3>Sign up</h3>
  <input name="username" placeholder="username" required>
  <input name="password" type="password" placeholder="password" required>
  <button>create account</button>
</form>
<form method="post" action="/app/login">
  <h3>Log in</h3>
  <input name="username" placeholder="username" required>
  <input name="password" type="password" placeholder="password" required>
  <button>log in</button>
</form>
"""


def form_error(message, status=400):
    """The forms page again, with a red message on top."""
    return page(f'<p class="err">{message}</p>{FORMS}'), status


# ---------------------------------------------------------------------------
# Routes. Everything lives under /app because the gateway forwards the
# request URI unchanged (location /app -> app-login:8000), so the paths the
# browser sees and the paths Flask serves are the same - no rewriting.
# ---------------------------------------------------------------------------
@app.route("/app")
def index():
    return page(FORMS)


@app.route("/app/signup", methods=["POST"])
def signup():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or not password:
        return form_error("username and password are both required.")

    try:
        with psycopg.connect(**DB_SETTINGS) as conn:
            # %s placeholders = PARAMETERIZED query: the driver sends the
            # values separately from the SQL, so a username like
            # "x'); DROP TABLE users;--" is stored as text, not executed.
            conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (%s, %s)",
                (username, hash_password(password)),
            )
    except psycopg.errors.UniqueViolation:
        return form_error(f"username '{escape(username)}' is already taken.", 409)
    except psycopg.errors.UndefinedTable:
        return form_error("users table missing - apply app/schema.sql first.", 500)
    except psycopg.OperationalError:
        return form_error("database unreachable - is app-db-1 running?", 500)

    log_event(f"signup: {username}")
    # escape() prevents HTML injection when we echo the name back.
    return page(f'<p class="ok">account created - you are logged in.</p>'
                f"<h1>welcome, {escape(username)}</h1>"
                f"<p>your credentials now live in app-db, written over the "
                f"private network.</p><p><a href='/app'>back</a></p>")


@app.route("/app/login", methods=["POST"])
def login():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")

    try:
        with psycopg.connect(**DB_SETTINGS) as conn:
            row = conn.execute(
                "SELECT password_hash FROM users WHERE username = %s",
                (username,),
            ).fetchone()
    except psycopg.errors.UndefinedTable:
        return form_error("users table missing - apply app/schema.sql first.", 500)
    except psycopg.OperationalError:
        return form_error("database unreachable - is app-db-1 running?", 500)

    # Same message for "no such user" and "wrong password": never tell an
    # attacker which half was wrong.
    if row is None or not verify_password(row[0], password):
        return form_error("wrong username or password.", 401)

    return page(f"<h1>welcome back, {escape(username)}</h1>"
                f"<p>password verified against the salted hash in app-db.</p>"
                f"<p><a href='/app'>back</a></p>")


if __name__ == "__main__":
    # 0.0.0.0: listen on the container's network interface so the gateway
    # can reach us (127.0.0.1 would be container-internal only). Flask's dev
    # server is fine for a demo; production would run gunicorn/uwsgi.
    # NOTE: this app keeps NO local state (users live in the DB), so extra
    # replicas behind the gateway would just work - it could scale like the
    # web tier. We run 1 for simplicity.
    app.run(host="0.0.0.0", port=8000)
