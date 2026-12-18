# MDM Copilot

A chat assistant for **vendor master data management (MDM)**. In one chat window it answers questions about vendor
SOPs, with citations, and tracks vendor change requests (CRs) through their approval workflow.

All company names, people, vendors and numbers in this repo are fictional ("Aranya Industries Ltd.", `aranya.example`).

- Design and contracts: [ARCHITECTURE.md](ARCHITECTURE.md)
- Decisions and assumptions: [docs/DECISIONS.md](docs/DECISIONS.md)
- What each SOP contains: [docs/SOP_CORPUS.md](docs/SOP_CORPUS.md)

---

## 1. The problem

In a large company, creating or changing a vendor (new supplier, bank details, GST/MSME status, address and so on)
goes through a batch workflow in the company's MDM tool (Creator → Approver (HOD) → Approver1 → Approver2 →
Validator → Uploader, who posts it to SAP). It is governed by a dozen SOPs and work instructions. Today:

- **Requesters can't find the rules.** "Which documents does a Maharashtra MSME service vendor need?" or "Who approves
  a bank change above ₹50 lakh?" means searching long PDFs/DOCX. The answer is usually in a table row with a footnote,
  or in a cross-reference to another SOP, so requests are often submitted wrong and sent back.
- **Nobody knows where a request is.** "Where is batch 3872?" means opening View Workflow Activities or e-mailing the MDM team.
- **Batches come in incomplete.** A forgotten document or empty mandatory field is found only at the Validator step, and
  the batch is sent back.
  Approvers lose track of what is waiting on them, and requesters don't know when they may send a reminder or escalate.
- **Generic chatbots are not good enough.** They guess when the SOPs are silent, they flatten tables, and they can't
  see workflow status. They also don't respect who may see which request.

## 2. What MDM Copilot does

1. **SOP Q&A, grounded and cited.** Answers come only from the SOP corpus. They cite document, section and table, and
   show the exact source passage in a drawer. Structured questions are answered exactly from a knowledge graph
   built from the SOP tables, shown as an approval-chain card or a document checklist. When the SOPs don't cover a
   question, it says "not covered" instead of guessing.
2. **Request tracking.** It shows a timeline card with each approval step, who holds the request, and how long it
   has been waiting. It also handles "what's pending with me?", "my requests" and the MDM queue, all scoped to the user's
   role.
3. **Safe actions.** **Send reminder** and **Escalate** follow propose → preview → confirm. The eligibility rules come
   from SOP-MDM-011: a 24 h reminder cooldown; escalation only after 5 working days and one reminder; delegates and
   approvers on leave are handled. The confirm step re-checks everything and never involves the LLM.
4. **Guardrails.** It screens messages for prompt injection, spotlights the SOP text, and checks a canary. It masks
   Aadhaar, PAN and account numbers. The role scope is HMAC-signed, and every turn is written to an audit log.
5. **Saved chats.** Every conversation is saved under the signed-in user. The left sidebar lists them by Today,
   Yesterday, Past week and Older, and lets you search, open, rename and delete them. An opened chat comes back with
   its cards, follow-ups and cost, even after the app restarts. Nobody can open another person's chat.
6. **Cost per answer.** The pill above the chat shows what the last answer cost in ₹, its tokens and its time. Hover
   it for the breakdown (model, input / cached / output / embedding tokens, time to first words) and the whole
   chat's total. Status and missing-items answers come from the data and cost ₹0.
7. **Three follow-up questions.** After each answer the app suggests three next questions as chips, built from that
   answer (the batch, its change type, what is missing, who holds it). They are made by rules, so they cost nothing
   and add no delay, and each one is a question the app can answer.

Speed targets: status card < 1.5 s; full SOP answer < 4 s. Warm turns measured 25–220 ms server-side without the LLM.

## 3. Architecture

### 3.1 Who takes part in a batch

A request in the MDM tool is a **batch**. It moves through up to five steps after the creator submits it:

```mermaid
flowchart LR
    C["👤 Creator<br/>requester, e.g. Ananya Shah<br/>fills the form, attaches documents"]
    subgraph BIZ["Business approvers"]
        direction LR
        H["1 · Approver<br/>HOD of the creator's department"]
        P["2 · Approver1<br/>Procurement Head<br/>of the plant's region"]
        F["3 · Approver2<br/>Finance<br/>Executive or Controller"]
    end
    subgraph MDM["MDM team"]
        direction LR
        V["4 · Validator<br/>checks data and documents"]
        U["5 · Uploader<br/>creates / updates in SAP"]
    end
    D(["✅ Batch closed"])
    C -->|submits batch| H --> P --> F --> V --> U --> D
    BIZ & MDM -.->|"send back (fix and resubmit) or reject"| C
```

| Slot in the MDM tool | Who (demo users) | Role in the dropdown | What they do |
|---|---|---|---|
| **Creator** | Ananya Shah, Saurabh Kulkarni, Nisha Patel, … (18 buyers, engineers, admin staff) | Requester | Raises the batch, fills the form, attaches documents; can track, remind and escalate |
| **1 · Approver** | HODs: Prakash Nair (Maintenance), Sunita Rao (Stores & Purchase), Kiran Mehta (Purchase), … (7) | Approver | Approves for the creator's department |
| **2 · Approver1** | Procurement Heads by region: Harpreet Gill (North), Lakshmi Narayanan (South), Subhashis Ghosh (East), Rahul Iyer (West), Arvind Raghavan (Corporate), Nikhil Patil (West deputy) | Approver | Approves for the plant's procurement region |
| **3 · Approver2** | Finance: Divya Nair, Gaurav Sethi, Farhan Qureshi (Finance Executive); Neha Bhatia, Sanjay Menon (Finance Controller, for ≥ ₹50 lakh and bank changes) | Approver | Financial approval; level depends on the SOP rule |
| **4 · Validator** | Kavita Deshmukh (lead), Rohit Malhotra, Ishita Banerjee, Vikram Joshi | MDM team | Checks data and documents; can send back |
| **5 · Uploader** | Swati Kamble, Imtiaz Ansari | MDM team | Creates / updates the vendor in SAP and closes the batch |
| *(escalation only)* | Plant Heads (Mahesh Kulkarni, Ramesh Srinivasan, Alok Verma), COO Ajay Bhandari, Head – MDM Meera Kulkarni | Approver / MDM team | Not a workflow step: they receive escalations as the approver's manager (L1) or Head – MDM (L2) |

Not every batch uses all five slots: SOP-MDM-005 Table 4-1 decides per change type, vendor type and amount (for
example a contact-details change goes straight to the Validator, and a legal name change skips Finance). Some
approvers are on leave with a delegate, so a step can be "with Nikhil Patil (delegate)".

The **dropdown** groups people by what the app lets them do, not by workflow slot:
- **Requester**: sees only their own batches; can check what is missing, remind and escalate.
- **Approver**: sees batches they act on or acted on; "What's pending with me?" lists their queue.
- **MDM team**: sees every batch; "What's pending with me?" / "my queue" lists the batches they hold, "Show the MDM
  queue" lists every batch at the Validator or Uploader step.

### 3.2 How the app answers a question

```mermaid
flowchart TD
    Q["User types a question"] --> G{"Input guard<br/>prompt-injection screen"}
    G -->|blocked| R0["Polite refusal"]
    G --> RT{"Router<br/>rules first, < 5 ms"}
    RT -->|"Where is batch 3872?"| S["Status path<br/>Postgres, role-scoped"]
    RT -->|"What's missing in my draft?"| K["Missing-items check<br/>batch vs SOP rules"]
    RT -->|"Who approves a bank change?"| SOP["SOP path"]
    RT -->|"Remind / escalate"| A["Action path"]
    S --> SC["Timeline card<br/>+ missing items if any"]
    K --> KC["Missing-items card<br/>documents · fields · SOP row"]
    SOP --> RET["Hybrid search in Qdrant<br/>+ knowledge graph in Neo4j"]
    RET --> LLM["Chat model writes the answer<br/>with [S1] citations"]
    LLM --> OG["Output guard<br/>masks PAN / Aadhaar / account"]
    RET -.->|model unavailable| FB["Answer built from the SOP tables<br/>(no model)"]
    A --> PV["Preview card"] --> CF["User clicks Confirm<br/>rules re-checked, then sent"]
```

### 3.3 When vendor details change: where the batch goes

A change to an existing vendor is raised as a batch in the MDM tool, like a new vendor. The **change type** decides
which approvers it passes through (SOP-MDM-005 Table 4-1); the Validator and Uploader always come last.

```mermaid
flowchart TD
    C["Creator raises a change batch<br/>with documents"] --> T{"What changed?"}
    T -->|"Bank account"| B1["HOD"] --> B2["Procurement Head"] --> B3{"Spend"}
    B3 -->|"below ₹50 lakh"| FE["Finance Executive"]
    B3 -->|"₹50 lakh or more,<br/>or import vendor"| FC["Finance Controller"]
    FE --> V
    FC --> V
    T -->|"Legal name · GSTIN · address to another state<br/>· payment terms · block / unblock"| N1["HOD"] --> N2["Procurement Head"] --> V
    T -->|"Address in the same state<br/>· MSME details · extend to a plant"| L1["HOD"] --> V
    T -->|"Contact details only"| V
    V["Validator (MDM)<br/>checks documents; bank changes:<br/>call-back + penny-drop"] --> U["Uploader (MDM)<br/>updates SAP and closes the batch"]
```

- Any approver can **send back** (the batch returns to the Creator and resumes at that step; a bank or vendor-type
  change restarts from the first step) or **reject** (the batch ends).
- Bank changes are not allowed for one-time vendors.
- Ask the chat "Who approves a bank details change above ₹50 lakh?" or "Where is batch 3872?" to see the route for
  a rule or for a real batch.

### 3.4 Saved chats, cost and follow-ups

```mermaid
flowchart LR
    UI["Chat page<br/>sidebar · cost pill · follow-up chips"] -->|"question + thread id"| RT["Runtime :4200"]
    RT --> BE["Backend :8200<br/>answers the turn"]
    BE -->|"answer, cards, then state:<br/>3 follow-ups + cost"| RT --> UI
    BE -->|"transcript + tokens and ₹"| PG[("Postgres<br/>thread · chat_turn")]
    UI -->|"list / open / rename / delete"| API["/api/threads<br/>owner only"] --> PG
    RT -.->|"reopened chat it has not seen"| API
```

### 3.5 Services

```mermaid
flowchart LR
    B["🌐 Browser<br/>frontend :5175<br/>React + CopilotKit"] --> RU["Runtime :4200<br/>Node<br/>signs the user's role"]
    RU --> BE["Backend :8200<br/>FastAPI<br/>router + paths"]
    BE --> PG[("Postgres :5433<br/>users, vendors, batches,<br/>steps, documents, fields")]
    BE --> QD[("Qdrant :6333<br/>SOP text chunks<br/>dense + BM25")]
    BE --> NJ[("Neo4j :7687<br/>SOP graph + rules<br/>approvals, documents, fields")]
    BE --> AI["OpenAI<br/>chat model + embeddings"]
    ING["Ingest CLI<br/>SOP PDFs / DOCX"] -->|parse, verify, chunk| QD
    ING -->|tables to rules| NJ
```

Ports and components at a glance:

```
Browser ──> frontend   Vite + React + CopilotKit v2                     :5175  role switcher, chat, cards, source drawer
        ──> runtime    Node + @copilotkit/runtime v2                    :4200  dev identity -> HMAC-signed scope, proxy
              ──> backend  FastAPI, AG-UI endpoint POST /agent          :8200  router -> status | SOP | action paths
                     ├─> Qdrant    SOP chunks: dense (1024-d) + BM25 sparse, fused with RRF       :6333
                     ├─> Neo4j     SOP structure graph + knowledge graph (approval rules, docs)    :7687 / :7474
                     ├─> Postgres  mock MDM-tool data (users, vendors, batches, steps, documents, fields), actions, caches     :5433
                     ├─> Azure OpenAI  chat (fast + strong deployments) and embeddings  (optional)
                     └─> reranker  bge-reranker-v2-m3 on local GPU/CPU                  (optional)

ingest CLI:  data/sop_sources/*.pdf|docx ─ parse ─ verify against data/sop_truth ─ chunk ─> Qdrant
                                                                      structure, cross-refs, KG ─> Neo4j
```

**One chat turn:**

1. The input guard screens the message.
2. A rules-first router (regex and keywords, < 5 ms) picks one path:
   - **Status path:** role-scoped SQL produces the timeline card immediately, followed by a one-line summary.
   - **SOP path:** hybrid search (Qdrant) and knowledge-graph lookup (Neo4j) run in parallel, then optional rerank,
     then cross-reference expansion. The answer is streamed with `[S1]` citations and checked for citations and numbers.
   - **Action path:** an eligibility check produces a preview card; the user confirms over REST.
3. The output guard releases text sentence by sentence.

The backend streams AG-UI events: tool call → card → text. The frontend renders each card from its `ui` block.

**Tech stack:** Python 3.12, FastAPI, qdrant-client, neo4j driver, psycopg 3; Node 20, CopilotKit runtime v2, AG-UI;
React 18 and Vite; Docker for Postgres 16, Qdrant 1.13 and Neo4j 5.26. Details are in [ARCHITECTURE.md](ARCHITECTURE.md).

**Works without an LLM key.** Without Azure OpenAI, status cards, lists, reminders/escalations and the knowledge-graph
cards work fully. SOP answers are then built from the KG facts and the top keyword-search passages, and are labelled
as such. Add Azure settings later to get dense search and written answers.

### Repository layout

```
backend/      FastAPI app (app/), Postgres migrations (db/), tests (tests/)
runtime/      CopilotKit Node runtime (server.mjs)
frontend/     React UI (src/)
data/         sop_sources/ (13 SOP PDFs/DOCX), sop_truth/ (YAML ground truth), mock/ (users, vendors, CRs)
tools/gen/    generators for the SOP corpus and mock data
docs/         decisions and SOP corpus description
```

---

## 4. Run it locally

### 4.1 Prerequisites

| Tool | Version | Check |
|---|---|---|
| Git | any | `git --version` |
| Docker Desktop (or Docker Engine + Compose v2) | recent | `docker compose version` |
| Python | **3.12** (3.13+ is not supported by some wheels) | `python --version` or `uv python list` |
| [uv](https://docs.astral.sh/uv/) (recommended) or pip | any | `uv --version` |
| Node.js | **20+** | `node --version` |

Free ports: 5175, 4200, 8200 (app); 5433, 6333, 6334, 7474, 7687 (databases). About 3 GB RAM for the containers.

### 4.2 Get the code

```powershell
git clone https://github.com/Yashwanth-200121/MDM-Copilot.git
```

```powershell
cd MDM-Copilot
```

```powershell
git checkout yashwanth/13122026/initalversion
```

### 4.3 Start the databases

```powershell
docker compose -f docker-compose.dev.yml up -d
```

```powershell
docker compose -f docker-compose.dev.yml ps
```

Wait until Postgres and Neo4j show `healthy` (Neo4j takes 20–40 s on first start).

### 4.4 Configure

Windows (PowerShell):

```powershell
Copy-Item .env.example .env
```

macOS / Linux:

```bash
cp .env.example .env
```

The defaults in `.env` already match `docker-compose.dev.yml`. Leave the Azure values empty for now (see §5).
**Never commit `.env`**; it is in `.gitignore`.

### 4.5 Install the backend

With uv (recommended):

```powershell
cd backend
```

```powershell
uv venv --python 3.12 .venv
```

```powershell
uv pip install -p .venv -e ".[dev]"
```

Without uv, use a Python 3.12 interpreter:

```powershell
py -3.12 -m venv .venv; .venv\Scripts\python -m pip install -e ".[dev]"
```

```bash
python3.12 -m venv .venv && .venv/bin/python -m pip install -e ".[dev]"
```

> Behind a corporate proxy that inspects TLS, add `--system-certs` to `uv pip install` (or `--native-tls` on older uv).

### 4.6 Load the data (from `backend/`; safe to re-run)

The first command creates the Postgres tables and loads the mock MDM-tool data. The second parses the 13 SOPs, checks
every table cell against the YAML ground truth, then loads Qdrant and Neo4j. It takes about 1–2 minutes.

Windows:

```powershell
.venv\Scripts\python -m app.db.seed_mock
```

```powershell
.venv\Scripts\python -m app.rag.ingest.run
```

macOS / Linux:

```bash
.venv/bin/python -m app.db.seed_mock && .venv/bin/python -m app.rag.ingest.run
```

The ingest should end with a summary: ~490 chunks in Qdrant, 24 approval rules / 147 document requirements / 36
states in Neo4j.

**Adding SOPs later (no restart).** The MDM team uses the **SOP library** tab: drop a PDF, DOCX, TXT, Markdown or
HTML file, optionally give its document ID / version / audience, and it is indexed in the background by a separate
low-priority worker process. The running app reloads its SOP caches within `INDEX_WATCH_S` seconds. A newer version of
an SOP supersedes the older one; removing it brings the older one back. Files with an answer key in
`data/sop_truth` must match it exactly; other files are searchable and citable but never feed the approval / document
rules. Other sources (SharePoint, Confluence, Azure Blob, any shared folder) plug in as connectors declared in
`SOURCE_CONNECTORS`; see `backend/app/sources/connectors.py`. The CLI above still works, and loading a single file
with it is now safe:

```powershell
.venv\Scripts\python -m app.rag.ingest.run ..\data\sop_sources\SOP-MDM-004_v3.0.pdf
```

### 4.7 Install the runtime and frontend

```powershell
cd ..\runtime; npm install; cd ..\frontend; npm install; cd ..
```

(macOS / Linux: `cd ../runtime && npm install && cd ../frontend && npm install && cd ..`)

### 4.8 Start the app (three terminals, from the repo root)

Terminal 1, backend (Windows; on macOS / Linux use `.venv/bin/python`):

```powershell
cd backend; .venv\Scripts\python -m uvicorn app.main:app --port 8200
```

Terminal 2, runtime:

```powershell
cd runtime; npm start
```

Terminal 3, frontend:

```powershell
cd frontend; npx vite --port 5175
```

Open **http://localhost:5175**.

### 4.9 Check it works

- http://localhost:8200/api/health shows `status: ok`, Qdrant chunk count, Neo4j rule count, LLM and reranker status.
- http://localhost:4200/healthz returns `status: ok` and the backend URL.
- Optional database UIs: Qdrant http://localhost:6333/dashboard; Neo4j http://localhost:7474, user `neo4j`, password
  `mdm-copilot-dev`.

### 4.10 Try the demo

The app opens on a **sign-in page**. Click one of the demo accounts to sign in at once, or type the e-mail of any seeded
user (`data/mock/users.json`) with the shared demo password **`Aranya@2026`** (set `DEMO_PASSWORD` in `.env` to change
it). **Create account** registers a new user: name, e-mail (any address), role (requester, approver or MDM team),
department, job title and a password of 8+ characters. New users are stored in Postgres (`app_account` + `mdg_user`)
and survive a re-seed. Sign out from the menu at the top right.

The demo personas:

| Persona | Role | Try |
|---|---|---|
| Ananya Shah | requester | "Where is batch 3872?" → timeline + missing Code of Conduct → **Send reminder** → Confirm; "Escalate it"; "What's missing in my draft?" (BATCH-2026-003888: 2 documents, 3 fields) |
| Rahul Iyer | approver | "What's pending with me?", "Can I delegate my approvals while on leave?" |
| Kavita Deshmukh | MDM team | "Show the MDM queue", "How must an unmasked Aadhaar copy be handled?" |

SOP questions to try:
- "Who approves a bank details change for an MSME vendor above ₹50 lakh?" (approval-chain card)
- "Which documents does a new MSME vendor need?" (checklist with footnote conditions)
- "Can I submit a new vendor without a GST certificate?"
- "What is the canteen menu?" (should answer *not covered*)

Click a citation chip to open the exact source passage. Reminders and escalations you confirm are written to the local
mock DB. Reset everything with `python -m app.db.seed_mock`.

---

## 5. OpenAI embeddings and chat (optional, recommended)

**Embeddings only, with an OpenAI key (platform.openai.com).** This turns on meaning-based (dense) search. Add to `.env`:

```
OPENAI_API_KEY=<your key>
OPENAI_EMBED_MODEL=text-embedding-3-large
EMBED_DIMENSIONS=1024
EMBED_BUDGET_USD=1.0
```

**Or Azure OpenAI** for embeddings (used instead of the key above when set):

```
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com/
AZURE_OPENAI_API_KEY=<your key>
AZURE_OPENAI_API_VERSION=2025-04-01-preview
AZURE_DEPLOYMENT_EMBED=<embedding deployment, e.g. text-embedding-3-large>
EMBED_DIMENSIONS=1024
```

**Chat (written answers, routing) uses GPT-6.2 luna on its own key**, separate from the embedding key, so the
vectors already stored keep coming from the same embedding provider:

```
CHAT_API_KEY=<chat key>
CHAT_ENDPOINT=https://<your-resource>.openai.azure.com/   # blank = api.openai.com
CHAT_API_VERSION=2025-04-01-preview                       # Azure only
CHAT_MODEL=luna                                           # deployment / model name
CHAT_MODEL_STRONG=                                        # blank = CHAT_MODEL for SOP answers too
```

Without `CHAT_API_KEY` the app still answers, from the knowledge graph and top passages, without the model.

Then add dense vectors to the already-loaded chunks (from `backend/`), and restart the backend:

```powershell
.venv\Scripts\python -m app.rag.ingest.run --embed-only
```

Cost: the 13 SOPs are 490 chunks, about 75,000 tokens, so roughly **$0.01** once with text-embedding-3-large.
Each question then embeds about 20–30 tokens. Vectors are cached in Postgres, so re-runs only pay for changed text.
`EMBED_BUDGET_USD` is a hard stop: a batch that could take spend over the cap is not sent, and the command prints
`STOPPED` with the spend so far. Only Qdrant stores vectors; the Neo4j graph is built from the parsed SOP tables and
needs no embeddings.

## 6. Reranker (optional)

`bge-reranker-v2-m3` improves passage ordering. Install the extras, then let the model download once, or point to a
local copy:

```powershell
uv pip install -p .venv -e ".[rerank]"
```

Then set `RERANKER_ALLOW_DOWNLOAD=true` in `.env`, or set `RERANKER_MODEL=C:\path\to\bge-reranker-v2-m3`, and restart
the backend. It uses the GPU when one is available (for CUDA builds of torch see https://pytorch.org). Without the
reranker, search keeps Qdrant's fused ranking.

## 7. Tests

From `backend/`:

```powershell
.venv\Scripts\python -m pytest -q
```

From `runtime/`:

```powershell
npm test
```

From `frontend/`:

```powershell
npm run typecheck
```

The backend tests need the databases running and the data loaded (§4.6). To run one chat turn without the UI
(backend running, from `backend/`):

```powershell
.venv\Scripts\python -m tests.agui_client ananya.shah@aranya.example "Where is batch 3872?"
```

## 8. Troubleshooting

| Symptom | Fix |
|---|---|
| `uv`/`pip` SSL errors | Corporate TLS inspection: `uv pip install --system-certs ...`, or set `PIP_CERT` / `SSL_CERT_FILE` to your CA bundle |
| Slow DB calls or timeouts on Windows | Keep `127.0.0.1` (not `localhost`) in `.env`; IPv6 fallback adds seconds |
| Unicode errors in the console | Set `PYTHONIOENCODING=utf-8` before running Python |
| Neo4j auth error | The password is set on first container start; to reset, run `docker compose -f docker-compose.dev.yml down -v` (deletes all DB data), then repeat §4.3 and §4.6 |
| Port already in use | Stop the other process, or change the port in `docker-compose.dev.yml` and `.env` |
| SOP answers say "composed without the language model" | Expected without Azure chat settings (§5); an OpenAI key alone adds dense search, not written answers |
| Reranker shows `unavailable` in `/api/health` | Optional; see §6 |
| Python 3.13/3.14 install errors | Use Python 3.12 (`uv venv --python 3.12` downloads it) |
