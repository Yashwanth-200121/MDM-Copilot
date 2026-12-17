"""Prints the Container App definition (JSON, which `az containerapp create --yaml` accepts) for deploy-azure.sh.

Usage: python deploy/app_spec.py path/to/.env   (with LOCATION, ENV_ID, LOGIN_SERVER, ACR_USER, ACR_PASS, VERSION set)
Chat/embedding settings come from the .env file: names with KEY or PASSWORD become secrets, the rest plain values.
The output holds secrets: write it to a temporary file and delete it after use.
"""
import json
import os
import re
import secrets
import sys

FROM_DOTENV = (
    "CHAT_API_KEY CHAT_ENDPOINT CHAT_API_VERSION CHAT_MODEL CHAT_MODEL_STRONG CHAT_REASONING_EFFORT "
    "CHAT_PRICE_INPUT_PER_1M CHAT_PRICE_CACHED_PER_1M CHAT_PRICE_OUTPUT_PER_1M USD_INR AZURE_OPENAI_ENDPOINT "
    "AZURE_OPENAI_API_KEY AZURE_OPENAI_API_VERSION AZURE_DEPLOYMENT_EMBED EMBED_DIMENSIONS OPENAI_API_KEY "
    "OPENAI_EMBED_MODEL EMBED_BUDGET_USD DEMO_PASSWORD RAG_MIN_SCORE REMINDER_COOLDOWN_H ESCALATE_AFTER_DAYS "
    "ACTION_TTL_S LOG_LEVEL"
).split()


def read_dotenv(path):
    out = {}
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            m = re.match(r"^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$", line)
            if m:
                v = m.group(2).strip("\"'")
                if v and "<" not in v:
                    out[m.group(1)] = v
    return out


def probes(port, start_delay, start_period):
    return [
        {"type": "Startup", "tcpSocket": {"port": port}, "initialDelaySeconds": start_delay,
         "periodSeconds": start_period, "failureThreshold": 10},
        {"type": "Readiness", "tcpSocket": {"port": port}, "periodSeconds": 10, "failureThreshold": 3},
        {"type": "Liveness", "tcpSocket": {"port": port}, "periodSeconds": 30, "failureThreshold": 5},
    ]


def main():
    env = os.environ
    dotenv = read_dotenv(sys.argv[1])
    if not dotenv.get("CHAT_API_KEY"):
        print("warning: CHAT_API_KEY is empty in .env: the app will answer without the chat model", file=sys.stderr)
    if not (dotenv.get("AZURE_OPENAI_API_KEY") or dotenv.get("OPENAI_API_KEY")):
        print("warning: no embedding key in .env: SOP search will use keyword matching only", file=sys.stderr)

    pg_pass, neo_pass = secrets.token_hex(24), secrets.token_hex(24)
    sec = {
        "acr-password": env["ACR_PASS"],
        "pg-password": pg_pass,
        "pg-dsn": f"postgresql://mdm:{pg_pass}@127.0.0.1:5432/mdm_copilot",
        "neo4j-auth": f"neo4j/{neo_pass}",
        "neo4j-password": neo_pass,
        "internal-token": secrets.token_hex(24),
        "scope-signing-key": secrets.token_hex(24),
        "session-signing-key": secrets.token_hex(24),
    }
    backend_env = [
        {"name": "PG_DSN", "secretRef": "pg-dsn"},
        {"name": "QDRANT_URL", "value": "http://127.0.0.1:6333"},
        {"name": "NEO4J_URI", "value": "bolt://127.0.0.1:7687"},
        {"name": "NEO4J_USER", "value": "neo4j"},
        {"name": "NEO4J_PASSWORD", "secretRef": "neo4j-password"},
        {"name": "INTERNAL_TOKEN", "secretRef": "internal-token"},
        {"name": "SCOPE_SIGNING_KEY", "secretRef": "scope-signing-key"},
        {"name": "RERANKER_ALLOW_DOWNLOAD", "value": "false"},
    ]
    for k in FROM_DOTENV:
        if not dotenv.get(k):
            continue
        if "KEY" in k or "PASSWORD" in k:
            name = k.lower().replace("_", "-")
            sec[name] = dotenv[k]
            backend_env.append({"name": k, "secretRef": name})
        else:
            backend_env.append({"name": k, "value": dotenv[k]})

    server, version = env["LOGIN_SERVER"], env["VERSION"]
    app = {
        "location": env["LOCATION"],
        "properties": {
            "managedEnvironmentId": env["ENV_ID"],
            "configuration": {
                "activeRevisionsMode": "Single",
                "ingress": {"external": True, "targetPort": 4200, "transport": "auto", "allowInsecure": False},
                "registries": [{"server": server, "username": env["ACR_USER"], "passwordSecretRef": "acr-password"}],
                "secrets": [{"name": n, "value": v} for n, v in sec.items()],
            },
            "template": {
                "containers": [
                    {"name": "web", "image": f"{server}/mdm-web:{version}",
                     "resources": {"cpu": 0.25, "memory": "0.5Gi"},
                     "env": [{"name": "BACKEND_URL", "value": "http://127.0.0.1:8200"},
                             {"name": "INTERNAL_TOKEN", "secretRef": "internal-token"},
                             {"name": "SCOPE_SIGNING_KEY", "secretRef": "scope-signing-key"},
                             {"name": "SESSION_SIGNING_KEY", "secretRef": "session-signing-key"},
                             {"name": "SESSION_TTL_HOURS", "value": "12"}],
                     "probes": probes(4200, 5, 5)},
                    # waits for the databases, then seeds and indexes: allowed up to 6 minutes
                    {"name": "backend", "image": f"{server}/mdm-backend:{version}",
                     "resources": {"cpu": 1.0, "memory": "2Gi"}, "env": backend_env,
                     "probes": probes(8200, 60, 30)},
                    {"name": "postgres", "image": f"{server}/pgvector:pg16",
                     "resources": {"cpu": 0.5, "memory": "1Gi"},
                     "env": [{"name": "POSTGRES_USER", "value": "mdm"},
                             {"name": "POSTGRES_PASSWORD", "secretRef": "pg-password"},
                             {"name": "POSTGRES_DB", "value": "mdm_copilot"},
                             {"name": "PGDATA", "value": "/var/lib/postgresql/data/pgdata"}],
                     "volumeMounts": [{"volumeName": "pgdata", "mountPath": "/var/lib/postgresql/data"}],
                     "probes": probes(5432, 5, 5)},
                    {"name": "qdrant", "image": f"{server}/qdrant:v1.13.4",
                     "resources": {"cpu": 0.5, "memory": "1Gi"},
                     "volumeMounts": [{"volumeName": "qdrant", "mountPath": "/qdrant/storage"}],
                     "probes": probes(6333, 5, 5)},
                    {"name": "neo4j", "image": f"{server}/neo4j:5.26-community",
                     "resources": {"cpu": 1.0, "memory": "2Gi"},
                     "env": [{"name": "NEO4J_AUTH", "secretRef": "neo4j-auth"},
                             {"name": "NEO4J_server_memory_heap_initial__size", "value": "512m"},
                             {"name": "NEO4J_server_memory_heap_max__size", "value": "768m"},
                             {"name": "NEO4J_server_memory_pagecache_size", "value": "256m"}],
                     "volumeMounts": [{"volumeName": "neo4j", "mountPath": "/data"}],
                     "probes": probes(7687, 20, 10)},
                ],
                # one replica: the databases live inside it
                "scale": {"minReplicas": 1, "maxReplicas": 1},
                "volumes": [{"name": n, "storageType": "EmptyDir"} for n in ("pgdata", "qdrant", "neo4j")],
            },
        },
    }
    print(json.dumps(app, indent=2))


if __name__ == "__main__":
    main()
