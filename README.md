# Mini Private Cloud

A Docker-based private-cloud simulation running on one machine. It provides YAML self-service provisioning, isolated container networking, persistent volumes, an Nginx gateway, horizontal scaling, load balancing, metrics, logs, storage metering, basic self-healing, a PostgreSQL database, a Flask signup/login application, and isolated Python execution.

## Architecture

```text
Browser -> gateway :8080 -> web-host replicas
                        -> app-login -> app-db (PostgreSQL)

Operator -> cloudctl.py -> Docker Engine -> mini-cloud-net
```

Only the gateway publishes a host port. The application and database communicate privately through `mini-cloud-net`.

## Requirements

- Windows 11 or another Docker-supported operating system
- Docker Desktop / Docker Engine
- Python 3
- PyYAML

```powershell
python -m pip install pyyaml
docker info
```

## First-time setup

Run from the project directory:

```powershell
docker build -t mini-cloud/login-app app
python cloudctl.py init
python cloudctl.py provision service.yaml
python cloudctl.py provision db.yaml
python cloudctl.py provision app.yaml
```

Initialize the database schema once after creating a new database volume.

Command Prompt:

```cmd
docker exec -i app-db-1 psql -U appuser -d appdb < app\schema.sql
```

PowerShell:

```powershell
Get-Content app\schema.sql | docker exec -i app-db-1 psql -U appuser -d appdb
```

## Use the services

- Gateway: <http://localhost:8080/>
- Hosted portal: <http://localhost:8080/portal>
- Signup/login application: <http://localhost:8080/app>

```powershell
curl.exe -i http://localhost:8080/portal
python cloudctl.py check-db
python cloudctl.py list
```

Register a user through `/app`, then verify the record in PostgreSQL:

```powershell
docker exec app-db-1 psql -U appuser -d appdb -c "SELECT username, created_at FROM users;"
```

## Scaling and load balancing

```powershell
python cloudctl.py scale web-host 3
python cloudctl.py list
```

Show which replica answers each request:

```powershell
1..15 | ForEach-Object {
    curl.exe -s -D - http://localhost:8080/portal -o NUL |
        Select-String "X-Served-By"
}
```

Scale back down:

```powershell
python cloudctl.py scale web-host 1
```

The PostgreSQL service is intentionally single-instance and refuses unsafe horizontal scaling.

## Monitoring, logs, and storage

```powershell
python cloudctl.py metrics
python cloudctl.py metrics service web-host
python cloudctl.py logs web-host --lines 20
python cloudctl.py logs web-host --replica 1 --lines 20
python cloudctl.py storage
python cloudctl.py storage web-host
```

Each volume is measured against a 650 MB demonstration quota, with an alert at 75%.

## Failure recovery

Scale the web tier to three and start the healing controller:

```powershell
python cloudctl.py scale web-host 3
python cloudctl.py heal
```

In another terminal, simulate failure:

```powershell
docker stop web-host-2
```

The remaining replicas continue serving traffic, while the healing loop detects and restarts the failed replica. Stop the healing process with `Ctrl+C`.

## Persistent-storage test

```powershell
docker exec web-host-1 sh -c "echo persistent-cloud-data > /usr/share/nginx/html/persistence.txt"
curl.exe http://localhost:8080/portal/persistence.txt
docker rm -f web-host-1
python cloudctl.py provision service.yaml
curl.exe http://localhost:8080/portal/persistence.txt
```

The file remains because it is stored in a named volume rather than the container layer.

## Isolated Python execution

Create `demo.py`:

```python
print("Hello from mini-cloud")
print(sum(range(101)))
```

Run it in a temporary restricted container:

```powershell
python cloudctl.py run demo.py
```

The sandbox has no network, 64 MB RAM, 0.5 CPU, a read-only filesystem, and a 10-second timeout.

## Troubleshooting stale containers

If a stopped container reports `network ... not found`, it references an old deleted network. Remove only the stale containers, retain the volumes, and provision again:

```powershell
docker rm web-host-1 app-login-1 app-db-1
python cloudctl.py provision service.yaml
python cloudctl.py provision db.yaml
python cloudctl.py provision app.yaml
```

If the gateway exists but is stopped:

```powershell
docker start gateway
```

## Cleanup

```powershell
python cloudctl.py destroy
```

Named volumes may remain intentionally to preserve data.

## Limitations

This is an educational, single-host cloud simulation. It does not provide multi-node scheduling, geographic redundancy, production secrets management, TLS, database replication, real billing, or production-grade sandbox isolation. Database credentials in the YAML files are local demonstration credentials.
