# MDM Copilot

Chat over vendor-master SOPs and change-request status (hackathon). Design: [ARCHITECTURE.md](ARCHITECTURE.md),
decisions: [docs/DECISIONS.md](docs/DECISIONS.md), corpus: [docs/SOP_CORPUS.md](docs/SOP_CORPUS.md).

```
frontend  Vite React + CopilotKit v2          :5175   role switcher, chat, cards, source drawer
runtime   Node + @copilotkit/runtime v2        :4200   dev identity -> signed scope, AG-UI + REST proxy
backend   FastAPI (AG-UI /agent, REST /api)   :8200   router -> status / SOP / action paths
Qdrant    SOP chunks, BM25 + dense, RRF        :6333   (dashboard http://localhost:6333/dashboard)
Neo4j     SOP graph + knowledge graph          :7474   (browser; bolt :7687, neo4j / mdm-copilot-dev)
Postgres  mock MDG data, actions, cache        :5433
```

## Run (Windows, from the repo root)

One-time setup (Python 3.12 via uv; `--system-certs` because of corporate TLS inspection):

```powershell
docker compose -f docker-compose.dev.yml up -d
cd backend; uv venv --python 3.12 .venv; uv pip install --system-certs -p .venv -e ".[dev]"; cd ..
cd runtime; npm install; cd ..
cd frontend; npm install; cd ..
copy .env.example .env    # then fill in the Azure OpenAI values yourself (never commit .env)
```

Load data (idempotent):

```powershell
cd backend; .venv\Scripts\python -m app.db.seed_mock; .venv\Scripts\python -m app.rag.ingest.run; cd ..
```

Start the three processes (three terminals):

```powershell
cd backend; .venv\Scripts\python -m uvicorn app.main:app --port 8200
```

```powershell
cd runtime; node server.mjs
```

```powershell
cd frontend; npx vite --port 5175
```

Open http://localhost:5175 and pick a persona in "Signed in as" (Ananya Shah = requester, Rahul Iyer = approver,
Kavita Deshmukh = MDM team).

## Azure OpenAI (later)

Put `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_API_VERSION` and the deployment names
(`AZURE_DEPLOYMENT_FAST`, `AZURE_DEPLOYMENT_STRONG`, `AZURE_DEPLOYMENT_EMBED`) in `.env`, restart the backend, then add
dense vectors to Qdrant:

```powershell
cd backend; .venv\Scripts\python -m app.rag.ingest.run --embed-only
```

Until then: status cards, lists, reminders/escalations and the knowledge-graph cards work fully; SOP answers are
composed from KG facts and the top passages (keyword search only), clearly labelled.

## Reranker (optional)

`bge-reranker-v2-m3` runs on the local GPU when available (`uv pip install --system-certs -p .venv torch --index-url
https://download.pytorch.org/whl/cu128` and `transformers`). huggingface.co is blocked on the corporate network, so copy
the model folder from another machine and set `RERANKER_MODEL=C:\path\to\bge-reranker-v2-m3`. Without it, search keeps
Qdrant's fused ranking. `GET /api/health` shows the reranker status.

## Tests

```powershell
cd backend; .venv\Scripts\python -m pytest -q
```

```powershell
cd runtime; node test-scope.mjs
```

Smoke a single turn without the UI: `.venv\Scripts\python -m tests.agui_client ananya.shah@aranya.example "Where is CR-2026-003872?"`.
Reminders confirmed in the demo are written to the local DB; `python -m app.db.seed_mock` resets the mock data.
