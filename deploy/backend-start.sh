#!/bin/sh
# Waits for Postgres, Qdrant and Neo4j (they run beside this container), loads the mock data and the SOP index,
# then starts the API. The databases keep no data across a restart of the app, so this runs on every start.
set -e

python - <<'EOF'
import os, socket, time
from urllib.parse import urlparse

targets = []
for var, default in (("PG_DSN", "postgresql://127.0.0.1:5432"), ("QDRANT_URL", "http://127.0.0.1:6333"),
                     ("NEO4J_URI", "bolt://127.0.0.1:7687")):
    u = urlparse(os.environ.get(var, default))
    targets.append((var, u.hostname, u.port))
deadline = time.time() + 300
for var, host, port in targets:
    while True:
        try:
            socket.create_connection((host, port), timeout=3).close()
            print(f"[start] {var} {host}:{port} is up", flush=True)
            break
        except OSError:
            if time.time() > deadline:
                raise SystemExit(f"[start] gave up waiting for {var} {host}:{port}")
            time.sleep(3)
EOF

# Neo4j accepts TCP a little before it accepts logins; the loaders retry once after a pause.
echo "[start] loading mock data"
python -m app.db.seed_mock || { sleep 15; python -m app.db.seed_mock; }
echo "[start] loading SOP index"
python -m app.rag.ingest.run || { sleep 15; python -m app.rag.ingest.run; } || echo "[start] SOP ingest reported errors; starting anyway"

echo "[start] starting API on :8200"
exec python -m uvicorn app.main:app --host 127.0.0.1 --port 8200
