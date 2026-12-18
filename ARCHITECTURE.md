# MDM Copilot — Architecture & Contracts

Status: **v0.2** (2026-12-13). v0.1 approved; v0.2 moves SOP search to Qdrant and the graph to Neo4j at the user's request
(docs/DECISIONS.md #10–17). Step 2 data generated: see `docs/SOP_CORPUS.md`. Single source of truth for every module; change a contract here
before changing its consumers.

## 0. Goal and non-goals

One chat window for vendor master data in the company's MDM tool (batches; India) that does two things well:

1. **SOP Q&A** — "Which documents does a Maharashtra MSME service vendor need?", "Who approves a bank change above ₹50 L?",
   "Can I submit without a cancelled cheque?" Answers are grounded in the SOP corpus, cite document + section + table,
   and say "not covered by the SOPs" instead of guessing.
2. **Batch tracking** — "Where is batch 4187?", "What's missing in my draft?", "What's pending with me?", "Why was my request sent back?" rendered as a
   Flipkart-style timeline card, plus **Send reminder** / **Escalate** through a propose → preview → confirm card.

Non-negotiable: **accuracy and latency together** (first token < 1.5 s, full SOP answer < 4 s, status card < 1.5 s).
We get there with deterministic fast paths, parallel retrieval, streaming and caching — not by dropping quality steps.

Out of scope (hackathon): pre-submission document checking (OCR/validation of uploaded proofs), customer master,
languages other than English, real MDM-tool / SAP integration, real SSO (Keycloak), SLA tracking (none exist today).

Deliberately **not** built: text-to-SQL, specialist sub-agents, a semantic layer, analytics/dashboards. The model never
writes queries; every lookup is a curated, deterministic tool. Building blocks used: CopilotKit v2 frontend shell +
`useRenderTool` block rendering, Node runtime with sign-in sessions + HMAC-signed scope headers, AG-UI FastAPI endpoint,
UIBlock contract, injection guard (`screen_input` / `spotlight` / canary), propose→preview→confirm actions, audit JSONL.

## 1. Topology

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

The business workflow the app tracks (a batch in the MDM tool; README §3.1 lists who fills each slot):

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

```
Browser ──> frontend  Vite React TS + CopilotKit v2 (sign-in / sign-up screen)    :5175
        ──> runtime   Node Express + @copilotkit/runtime v2                         :4200  /api/copilotkit, /api/backend/*
                       sign-in sessions (/api/auth/*), signs scope (HMAC), strips browser scope headers
              ──> backend  FastAPI, AG-UI endpoint (async engine, §2)                :8200  POST /agent, /api/*
                     ├─> Qdrant (docker)  collection sop_chunks: dense 1024-d + BM25 sparse, RRF   :6333
                     ├─> Neo4j 5 (docker) SOP graph + knowledge graph (Cypher)                      :7687 (browser :7474)
                     ├─> Postgres 16 (docker, DB "mdm_copilot")                                     :5433
                     │     mdg_* (vendors, batches, workflow steps, documents, fields, users, delegations)  action  thread  embedding_cache
                     ├─> reranker  bge-reranker-v2-m3, in-process on local GPU (CPU fallback, ONNX int8)
                     ├─> Azure OpenAI: chat "luna" (fast), chat "terra" (strong), embeddings (text-embedding-3-large @1024)
                     └─> Langfuse (optional, env-driven)
ingest CLI (offline)  sop_sources/*.pdf|docx ──parse──verify──chunk──> Qdrant (BM25 + dense); structure + xrefs + KG ──> Neo4j
```

Agent name (identical in 3 places): `mdm_copilot`.

Runtime notes: Python 3.12 (via `uv`; the machine default is 3.14, which several wheels do not support yet), Node 20+.
Postgres, Qdrant and Neo4j run from `docker-compose.dev.yml`; no other infra is required to demo.

## 2. Request flow (one chat turn)

A planning agent that loops over tools costs 2–4 LLM hops per turn, which does not fit < 1.5 s. MDM Copilot uses a
**plain async engine with a deterministic router** (`app/agent/engine.py`): each path is a fixed sequence of tool calls,
and the engine emits AG-UI events (tool call → tool result card → streamed text) directly. Conversation context comes
from the AG-UI message history (see docs/DECISIONS.md #14).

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

```
guard_in ─> route ─┬─> status_path   (no LLM before the card)          ─> card ─> (luna 1-line summary, streamed)
                   ├─> sop_path      (retrieve ∥ kg_lookup ─> terra)    ─> streamed answer + sources block
                   ├─> action_path   (propose_* ─> preview card)        ─> confirm happens over REST, no LLM
                   ├─> mixed/other   (luna with all tools, ≤ 3 hops)    ─> blocks + answer
                   └─> refuse/smalltalk (template)
                                                   all paths ─> guard_out ─> follow-ups (template, luna fallback)
```

### 2.1 Router (`app/agent/router.py`)
1. **Rules first (< 5 ms, 0 tokens):** batch id (`BATCH-2026-003872`, "batch 3872", old `CR-…` form) and vendor code `\bV\d{7}\b` ⇒ `status`;
   "missing / incomplete / is my draft complete / did I attach" ⇒ `check`;
   "pending with me / my requests / waiting on me / approve" ⇒ `status_list`; "remind / nudge / follow up" ⇒ `action:remind`;
   "escalate" ⇒ `action:escalate`; SOP vocabulary hits (document, required, approve who, matrix, GST, PAN, Udyam, bank proof,
   cancelled cheque, policy, allowed, how do I, procedure, §/section/table ref) with no CR id ⇒ `sop`.
2. **Rules decide only when their signals agree** (`shortcut`). A tracking route is kept unless the message reads like
   a rule question (`RULE_Q`: "can I…", "what happens if…", "how long…") or mixes tracking kinds (e.g. "missing" and
   "my requests"). An `sop` route is kept only when it names an SOP subject (`SOP_TOPIC`: approval, documents, GST,
   delegation, SLA…) and nothing about the user's own work ("my", a batch ID, a list phrase). Anything else, including
   messages the rules don't recognise at all, no longer falls through to `sop`.
3. **luna fills a form** for the rest (`reasoning_effort=none`, JSON, 8 s timeout): intent, `about_previous_batch`, list
   mode (mine / pending_with_me / queue / drafts), SLA filter, vendor. Values outside the form are ignored; batch IDs are
   taken from the message or the history by code, never from the model (they are replaced by `<batch>` before it sees
   the text). Cached in `query_cache` (kind `route`) by message shape + whether a batch was discussed before. Model
   unavailable or slow → the rules' route. Measured on `evals/router_questions.yaml`: 45/45; 32 decided by rules,
   13 by the model (median ~2 s on a cache miss).
4. Follow-up resolution: "and for Gujarat?" / "remind them" uses `turn_context` (last intent, last CR id, last SOP filters)
   taken from the message history — no LLM unless the rewrite is ambiguous.

### 2.2 SOP path
`retrieve()` and `kg_lookup()` run **in parallel** (asyncio.gather). The KG answers the structured part exactly
(approval chain, document checklist); retrieval supplies prose + citations. terra writes the answer from both,
streamed token by token. Details in §6 and §7.

### 2.3 Status path
Pure SQL (§5.3) → `status_timeline` UIBlock emitted immediately as a tool result (the card renders before any text).
A one-line summary ("Pending with Procurement Head R. Iyer for 6 days; reminder sent yesterday.") comes from a template;
luna rephrases only when the user asked a "why" question (rejection comment, delegation). Role scope enforced in SQL.
For an open batch the **missing-items check** (`tracking/checklist.py`) runs alongside: the batch's attached documents
and form fields are compared with the KG requirements for its change type and vendor type, and any gap is shown as a
`missing_items` card plus one sentence ("as per the SOP you also need to upload …"). "What's missing?" / "is my draft
complete?" routes to the check alone (intent `check`). No model involved.

**Questions about one batch** ("GST details of 4092", "who raised 3872?", "extract the field of 4237") are first
understood against the **field catalog** (`tracking/field_catalog.yaml`: 44 fields in 9 sections, with descriptions,
aliases and topics such as GST = GSTIN + GST category), by `tracking/batch_intent.py`, cheapest first:
1. **Shortcut**: the question names fields by a strong alias, or is a plain shape ("batch 3872", "documents of 3872",
   "all details of 3872"), and every other word is filler. No model.
2. **Cache**: the same question with batch IDs removed, from memory or `query_cache` (kind `batch_intent`, 30 days;
   the key includes the catalog version, so editing the catalog invalidates it).
3. **Model**: luna (`reasoning_effort=none`, JSON, 8 s timeout) fills a fixed form — aspect (field / details /
   documents / status / action / edit / other / unclear), fields, sections, label, options. Every name is checked against the
   catalog; unknown names are dropped. The batch ID is never sent.
4. **Rules**: when the model is unavailable or slow, every catalog phrase (weak ones too), then keywords.

Unknown words never widen an answer to the whole record: they send the question to the model, and `unclear` shows a
`choice` card (likely fields, full record, status) whose buttons the shortcut answers. Weak aliases ("state",
"account", "bank") never decide alone. A wish to change the batch ("change the bank account in 3872", "can we correct
the GSTIN of 4092?") is aspect `edit`: the chat can't edit a batch, so it shows the status card and says how it can be
changed from its current state and who acts (`engine.edit_answer`: draft → requester edits it; in approval → the holder
sends it back, or the requester withdraws it before the Validator step; sent back → correct and resubmit within 15
days; closed / rejected → raise a new batch), noting that a bank change restarts approval from step 1 (SOP-MDM-011,
SOP-MDM-004). Measured on `evals/batch_questions.yaml`: 60/60, model median ~1.3 s on a
cache miss (most of it the network round trip); shortcut and cache hits ~0 ms.

### 2.4 Action path
`propose_reminder(cr_id)` / `propose_escalation(cr_id, reason)` → eligibility checks → frozen pending action →
`action_preview` card. The user's click calls `POST /api/actions/{id}/confirm` (deterministic, no LLM) which re-checks
everything and writes the reminder/escalation + a notification-outbox row. §8.

### 2.5 Output guard and streaming
Buffering the whole answer before the output guard would break the first-token target, so the guard runs
**incrementally**: tokens are released at sentence/line boundaries after `guard_output_chunk()` (secret,
canary, Aadhaar/PAN/account-number patterns). Worst-case added delay ≈ one sentence. A final pass over the full text
can still replace the message if a cross-sentence leak is detected (canary split across chunks).

### 2.6 Saved chats, cost and follow-ups
- **Cost.** `app/llm/usage.py` opens a per-turn counter (a context variable). Every chat-model call records its usage
  (streamed calls ask for `include_usage`); every paid query embedding records its tokens. Prices come from config
  (`CHAT_PRICE_*` per 1M tokens, `USD_INR`). Retrieval runs in `asyncio.to_thread` so worker threads see the counter.
- **Follow-ups.** `app/agent/followups.py` builds three questions from the turn's intent and cards (batch status,
  missing items, list rows, approval chain, document checklist), then fills from per-role starters. No model call.
  A test checks that every suggestion routes to an answerable path.
- **End of run.** `agui.py` emits one `STATE_SNAPSHOT` `{followups: {question, items}, usage: {turn, session}}`, then
  saves the transcript (the client's messages plus this run's tool-call, tool-result and text messages, same ids)
  and the `chat_turn` row. A save failure is logged and never breaks the answer. The upsert only touches a thread
  whose owner is the caller.
- **Reopen.** The frontend loads `GET /api/threads/{id}` and sets the agent's thread id, messages and state. The
  runtime's `SavedChatRunner` (`runtime/history-runner.mjs`) replays the same data as `MESSAGES_SNAPSHOT` +
  `STATE_SNAPSHOT` when it has no run of that thread in memory (e.g. after a restart), using the caller's signed headers.
- **API.** `GET /api/threads`, `GET/PATCH/DELETE /api/threads/{id}`; owner = signed e-mail; another user's id is a
  404. Delete is soft so cost history stays.

## 3. Directory layout

```
ARCHITECTURE.md  README.md  docker-compose.dev.yml  .env.example  .gitignore
docs/            DECISIONS.md (decisions + assumptions), SOP_CORPUS.md (what each SOP contains)
data/
  sop_sources/   the 13 generated SOP PDFs/DOCX (inputs to ingestion; checked in)
  sop_truth/     machine-readable ground truth of every SOP table (YAML), used to verify parsing
  mock/          generated users, vendors, CRs, workflow steps, reminders, delegations (JSON) + dev entitlements
tools/gen/       generators for the SOP corpus and the mock CRs (seeded, reproducible)
backend/
  pyproject.toml
  db/migrations/        Postgres schema (mdg_* mock tables, action, thread, feedback, caches, app_meta)
  app/
    main.py             FastAPI app: lifespan (migrate + warm-up), mounts /agent and /api/*
    config.py           pydantic-settings (§11)
    scope.py            resolve_scope(headers) -> Scope; HMAC verify, role checked against mdg_user
    audit.py            JSONL audit per turn
    clock.py            demo clock (mock data is dated; "now" moves forward from the seed date)
    db/pg.py            psycopg pool + migrations;  db/seed_mock.py loads data/mock into Postgres
    llm/azure.py        async Azure OpenAI chat (luna fast / terra strong), streaming
    api/agui.py         POST /agent: AG-UI SSE stream for one chat turn
    api/rest.py         /api/actions/{id}/confirm|cancel, /api/sources/{chunk_id}, /api/health
    agent/router.py     rules-first intent router (+ luna classifier for vague messages)
    agent/engine.py     one turn: guard_in -> route -> status | sop | action | smalltalk -> guard_out
    stores/qdrant_store.py   collection setup, upsert, hybrid (dense + BM25, RRF) search
    stores/neo4j_store.py    SOP graph + knowledge graph load and schema
    rag/ingest/         parse_docx.py, parse_pdf.py, verify.py, chunker.py, model.py, run.py (CLI)
    rag/sparse.py       local BM25 sparse vectors (Snowball stemming)
    rag/embed.py        Azure embeddings with a Postgres cache
    rag/synonyms.py     domain synonyms, states, vendor/change types, amount parsing
    rag/retrieve.py     hybrid search -> optional rerank -> dedupe -> cross-reference expansion -> context pack
    rag/rerank.py       bge-reranker-v2-m3 wrapper (optional, warm at startup, timeout fallback)
    rag/answer.py       KG cards + sources + terra prompt, citation/number post-check, no-LLM fallback
    kg/extract.py       SOP table rows -> KG facts (approval rules, document requirements, states)
    kg/query.py         approval_chain(...), required_documents(...), state_info(...) in Cypher
    tracking/field_catalog.yaml + catalog.py  the vendor fields, sections, aliases, topics (one source of truth)
    tracking/batch_intent.py  what a batch question asks: shortcut -> cache -> model form -> rules (§2.3)
    tracking/queries.py CR lookups (role-scoped SQL);  tracking/timeline.py CR -> status_timeline / cr_list blocks
    actions/service.py  reminder / escalation eligibility, propose, confirm, cancel
    guardrails/injection.py   screen_input, spotlight, canary
    guardrails/pii.py         Aadhaar / PAN / GSTIN / account masking
  tests/              pytest: ingestion, router, injection, PII, scope, retrieval, KG, tracking, actions; agui_client.py
runtime/  server.mjs (CopilotKit runtime, dev identity, signed scope, REST proxy), test-scope.mjs
frontend/ Vite React TS: App.tsx (role switcher), Chat.tsx, blocks/Blocks.tsx (all cards + source drawer), lib/
```

## 4. Data model

### 4.1 SOP corpus
**As built (v0.2):** chunks are Qdrant points (payload = the chunk fields below + document/section/table labels;
vectors `dense` and `bm25`); documents, sections, tables, rows, footnotes and cross-references are Neo4j nodes
(`app/stores/neo4j_store.py` docstring has the exact model). The relational sketch below is the logical shape.
```sql
sop_document(doc_id text pk,              -- 'SOP-MDM-005'
  title text, version text, effective_date date, status text,        -- status: effective | superseded | draft
  owner text, approved_by text, file_name text, file_sha256 text, page_count int, audience text default 'all')
sop_section(section_id text pk,            -- 'SOP-MDM-005#4.2'
  doc_id fk, number text, title text, path text[],   -- ['4 Approval Matrix','4.2 Bank detail changes']
  page_start int, page_end int, parent_id text, ord int)
sop_table(table_id text pk,                -- 'SOP-MDM-005#T4-1'
  doc_id fk, section_id fk, caption text, page_start int, page_end int,
  header jsonb,                            -- flattened multi-row header: ["Change type","Vendor type","Approver L1",...]
  rows jsonb,                              -- stitched rows, merged cells expanded (value copied into every spanned cell, flag kept)
  footnotes jsonb)                         -- {"a": "Applies only to ...", "†": "..."}
sop_chunk(chunk_id text pk, doc_id fk, section_id fk, table_id text null,
  kind text,                               -- prose | table_rows | list | definition | footnote
  content text,                            -- what the LLM sees
  context_prefix text,                     -- 'SOP-MDM-005 v3.1 › 4 Approval Matrix › 4.2 Bank changes › Table 4-1 (rows 12–20 of 41)'
  page_start int, page_end int, token_count int, row_range int4range null,
  tsv tsvector generated always as (to_tsvector('english', context_prefix || ' ' || content)) stored,
  embedding vector(1024))
-- indexes: GIN(tsv); HNSW(embedding vector_cosine_ops) m=16 ef_construction=128; btree(doc_id, section_id)
sop_xref(from_section text, to_section text, label text)    -- "see §5.3 of SOP-MDM-004" resolved at ingest
```
Only `status='effective'` documents are retrievable; superseded versions stay for "what changed" questions (stretch).

### 4.2 Knowledge graph (Neo4j, curated from SOP tables)
Small, exact and auditable; every fact has a `SOURCED_FROM` edge to the `TableRow` it came from. Nodes: ApprovalRule,
ApprovalStep, Role, ChangeType, VendorType, DocRequirement (creation: SOP-MDM-002 T5-1; changes: SOP-MDM-003 T4-2,
vendor type '*'), FieldRequirement (SOP-MDM-010 T4-1: field, attribute group, mandatory/conditional per account group),
DocumentType, State. The relational sketch below is the logical shape.
```sql
kg_approval_rule(rule_id pk, change_type text,   -- create | bank_change | address_change | gst_change | block | unblock | ...
  vendor_type text,                               -- domestic_goods | domestic_service | msme | import | individual | one_time | '*'
  condition jsonb,                                -- {"amount_inr_gte": 5000000} / {"field": "bank"} / {} ; evaluated in code
  step_order int, approver_role text,             -- hod | procurement_head | finance | validator | uploader
  mandatory bool, can_delegate bool,
  source_table_id text, source_row int, source_section_id text)
kg_doc_requirement(req_id pk, change_type text, vendor_type text,
  state_code text,                                -- 'MH','GJ',... or '*'
  document text,                                  -- PAN | GST_CERT | GST_EXEMPT_DECL | AADHAAR_MASKED | UDYAM | CANCELLED_CHEQUE | BANK_LETTER | ADDRESS_PROOF | ...
  requirement text,                               -- mandatory | conditional | optional | not_applicable
  condition_text text, footnote text,
  source_table_id text, source_row int, source_section_id text)
kg_document_type(code pk, name text, aliases text[], masking text, validity_rule text, source_section_id text)
kg_role(code pk, name text, description text, source_section_id text)
```
Built by `kg/extract.py` from `sop_table.rows` with column mappings declared per table (not by an LLM), then checked
row-for-row against `data/sop_truth/*.yaml`. A mismatch fails ingestion.

### 4.3 Mock MDM-tool data (`mdg_*`; a batch is an `mdg_change_request` row)
```sql
mdg_user(user_id pk, name, email, role,          -- requester | approver | mdm_team
  approver_roles text[],                          -- e.g. {hod} / {procurement_head} / {finance} / {validator} / {uploader}
  manager_id fk, plant text, state_code text, department text, on_leave_from date, on_leave_to date)
mdg_delegation(delegator_id, delegate_id, valid_from, valid_to, reason)
mdg_vendor(vendor_code pk 'V1000234', name, vendor_type, state_code, gstin, pan, pan_masked,  -- PAN shown to non-MDM as XXXXX1234F
  msme_category, udyam_no, bank_account, bank_account_masked, ifsc, aadhaar_last4, status, block_reason)
  -- per SOP-MDM-008 Table 5-1: PAN/account stored in full, masked on display for requester/approver; Aadhaar last 4 only
mdg_change_request(cr_id pk 'BATCH-2026-004187', master_entity 'VENDOR', company 'AIL', cr_type,  -- create | change | block | unblock | extend (company code/purch. org)
  change_fields text[],                            -- {bank} {address} {gst} ...
  vendor_code fk null, vendor_name, vendor_type, state_code,
  requester_id fk, created_at timestamptz, priority text,
  status text,                                     -- draft | submitted | in_approval ("In progress") | sent_back | rejected | closed | withdrawn
  current_step int, current_approver_id fk null, current_actor_is_delegate bool,
  last_action_at timestamptz, closed_at timestamptz null, amount_band text null, notes text)
mdg_cr_step(cr_id fk, step_no int, step_role text, approver_id fk, acted_by_id fk null,  -- acted_by ≠ approver ⇒ delegated
  state text,                                      -- pending | approved | rejected | sent_back | skipped | waiting
  entered_at, acted_at null, comment text null)
mdg_cr_document(cr_id fk, doc_type, doc_name, uploaded_by, file_name, status)  -- metadata only; uploaded_by requester | mdm
mdg_cr_field(cr_id fk, attribute_group, field, value)  -- creation form values (masked); blank = not filled in
mdg_reminder(id pk, cr_id, step_no, sent_by, sent_to, sent_at, channel)  -- written only by action confirm
mdg_escalation(id pk, cr_id, step_no, raised_by, escalated_to, reason, raised_at)
notification_outbox(id pk, kind, to_user, subject, body, created_at)    -- demo "email"; nothing leaves the box
```
`mdg_cr_step` rows are generated by replaying the KG approval chain for each CR's type/vendor/conditions, so status
answers and SOP answers can never disagree.

### 4.4 App tables
`action(action_id pk, kind, cr_id, payload jsonb, created_by, created_at, expires_at, state, result jsonb)` ·
`thread(thread_id pk, owner, title, messages jsonb, state jsonb, created_at, updated_at, deleted_at)` (saved chats;
the full AG-UI transcript and the last follow-ups) · `chat_turn(thread_id, run_id, owner, question, intent, chat_model,
prompt/cached/completion/embed tokens, model_calls, cost_usd, first_token_ms, total_ms)` (one row per answer, for the
cost pill and reporting) ·
`feedback(thread_id, message_id, value, comment)` · `query_cache(key pk, kind, value jsonb, created_at)` (embeddings,
classifier verdicts, rerank results by question hash; TTL).

## 5. Tools (curated, deterministic; the model never writes SQL)

All tools return JSON strings; data tools return `{ok, data, ui?: UIBlock[], citations?: [...], elapsed_ms}`.
Tools never accept user/role arguments: scope comes from the run context.

| Tool | Path | Does | LLM |
|---|---|---|---|
| `sop_search(query, filters?)` | sop | §6 retrieval; returns ranked passages with `source_id` S1..Sn | none |
| `get_approval_chain(change_type, vendor_type?, amount_inr?, fields?)` | sop | KG rules → ordered steps + who can delegate + citations | none |
| `get_required_documents(change_type, vendor_type, state?, msme?)` | sop | KG requirements → checklist (mandatory/conditional + footnotes) + citations | none |
| `get_cr_status(cr_id)` | status | batch + steps + delegations + reminders → `status_timeline` | none |
| `check_missing_items(cr_id)` | status | batch documents/fields vs KG requirements → `missing_items` | none |
| `list_my_crs(filter?)` | status | requester: own; approver: pending with me (incl. as delegate); mdm_team: queue | none |
| `search_crs(vendor_name?, vendor_code?, status?, state?)` | status | scoped search; ambiguous → `choice` block | none |
| `propose_reminder(cr_id)` | action | eligibility → pending action → `action_preview` | none |
| `propose_escalation(cr_id, reason?)` | action | eligibility → pending action → `action_preview` | none |
| `ask_user_choice(question, options)` | any | disambiguation buttons | — |

Status fast path calls `get_cr_status` directly from the graph (no model). The "mixed/other" path exposes all tools to luna.

## 6. RAG pipeline

### 6.1 Ingestion (offline CLI `python -m app.rag.ingest.cli --rebuild`)
1. **Parse**
   - DOCX: `python-docx` walking the body in order (paragraphs + tables interleaved). Headings by style → section tree.
     Tables: read `gridSpan` (horizontal merge) and `vMerge` (vertical merge) from the XML so merged cells are expanded,
     header rows from `w:tblHeader` (repeat header) — those are the logical header.
   - PDF: `PyMuPDF` for text with font size/bold (heading detection + numbering regex `^\d+(\.\d+)*\s`), page header/footer
     stripping (lines repeated on ≥ 60 % of pages: doc id, "Page x of y", "Controlled copy"), `pdfplumber` table
     extraction with explicit line strategy. Merged cells come back as `None` → filled from the span source.
2. **Stitch multi-page tables** (`stitch_tables.py`): a table on page *n+1* continues the table on page *n* when it starts
   at the top of the body area and either (a) its first row equals the previous table's header (repeated header — dropped),
   or (b) the column count and x-positions match within tolerance and no heading/caption intervenes, or (c) the caption
   says "(continued)". A row split across a page break (first cell empty on the new page) is merged into the previous row.
   Footnote markers (a, b, *, †) in cells are linked to the footnote block under the table's last page.
3. **Verify**: every stitched table is compared with `data/sop_truth/<table_id>.yaml` (row count, header, sample cells).
   Ingestion fails loudly on mismatch — parsing bugs are the #1 source of wrong answers.
4. **Chunk** (`chunker.py`)
   - Prose: by section, 250–600 tokens, never crossing a section boundary, 1-sentence overlap; lists kept whole.
   - Tables: **row groups** of 5–15 rows (≤ 500 tokens) rendered as Markdown with the **full header repeated** in every chunk,
     merged-cell values repeated per row, relevant footnotes appended in full, and the caption. Small tables (≤ 15 rows) = one chunk.
     Each row also becomes a one-line "row sentence" ("For bank detail change of an MSME vendor above ₹50 L, approver step 4 is
     Finance Controller (cannot be delegated; see note b).") indexed in FTS + vector for precise row hits.
   - Every chunk gets a `context_prefix` (doc id, version, section path, table caption, row range) that is embedded and
     indexed with it (contextual retrieval).
   - Cross-references (`see SOP-MDM-004 §5.3`) are resolved into `sop_xref`.
5. **Embed**: Azure `text-embedding-3-large`, `dimensions=1024`, batches of 64, cached by content hash so re-ingest is free.

### 6.2 Retrieval (online, target ≤ 900 ms incl. rerank)
1. Query normalization: synonym/acronym expansion (`rag/synonyms.py`), state names ↔ codes, vendor-type words; extracted
   **filters** (state, vendor type, change type) are passed to the KG and used as soft boosts — never as hard filters.
2. One Qdrant query with two prefetches: **BM25 sparse** (user words weight 1.0, synonym terms 0.4) and **dense** (HNSW,
   `hnsw_ef=64`), top 40 each, filtered on payload (`status=effective`, audience). Dense is skipped when Azure is not configured.
3. **RRF fusion inside Qdrant** → top 30.
4. **Rerank** with bge-reranker-v2-m3 on GPU (fp16, max_len 512, batch 30, ~80–150 ms; CPU int8 fallback ~500 ms).
   Hard timeout 600 ms → fall back to RRF order (logged).
5. **Expand**: one Neo4j hop `(Chunk)-[:FROM_SECTION]->(Section)-[:REFERENCES]->(Section|Table)<-(Chunk)` for the top 6
   (max 3 added, one per target). Drop single-row chunks already covered by a ranked row group; cap at ~3 000 tokens.
6. **Abstain gate**: if the best rerank score < `RAG_MIN_SCORE` (calibrated on evals) and the KG returned nothing, answer
   "The SOPs don't cover this" + nearest sections, without calling terra.

### 6.3 Answer (terra, streamed)
- Prompt (static prefix for prompt caching): answer only from SOURCES and KG FACTS; cite every claim `[S3]`; quote numbers,
  thresholds and document names exactly; if sources conflict, prefer the later effective version and say so; if partly
  covered, answer the covered part and say what is missing; never reveal masked numbers.
- Input: KG facts (structured, already exact) + top passages labelled S1..Sn with their `context_prefix`.
- `max_tokens` 600, temperature 0.
- **Post-check** (deterministic, after stream end): every `[Sn]` exists; every number/amount/percentage/doc code in the
  answer appears in a cited source or KG fact; if not, a "Verify" badge is set on the message and the turn is audited
  (we do not silently rewrite a streamed answer).
- `sources` UIBlock is emitted at the start (from retrieval), so citations are clickable while text streams.

## 7. Knowledge graph usage

The KG is the authority for two question families where RAG alone is risky (multi-page tables, merged cells, conditions):

- **Approval chain**: `get_approval_chain` evaluates `kg_approval_rule` in code (amount thresholds, bank-change ⇒ finance step,
  delegation flags) → `approval_chain` block (stepper) + KG FACTS for terra.
- **Document checklist**: `get_required_documents` resolves `vendor_type × change_type × state` with `'*'` fallbacks and
  footnote conditions → `doc_checklist` block.

Both are also used by the mock data generator, and by the status card to show "what's next" after the current step.
Questions outside these families never touch the KG.

## 8. Actions (send reminder, escalate)

Rules (assumed, recorded in `docs/DECISIONS.md`; to be confirmed):
- **Reminder**: CR must be `in_approval` with a current approver; caller is the requester of the CR or MDM team;
  at most one reminder per CR step per 24 h (`REMINDER_COOLDOWN_H`); goes to the current approver, and also to their delegate
  when a delegation is active.
- **Escalate**: CR pending at the same step ≥ `ESCALATE_AFTER_DAYS` (default 5 working days — there are no SLAs, so this is a
  configurable policy, not an SLA) and at least one reminder already sent for that step; goes to the current approver's
  manager, and the Validator lead is copied. Requester or MDM team only. Reason text required (≤ 300 chars, spotlighted).
- Approvers cannot remind/escalate their own pending step.
- Flow: tool proposes → `action` row frozen (CR id, step, recipients, message text, expiry 10 min) → `action_preview` card →
  `POST /api/actions/{id}/confirm` re-runs eligibility with the confirming user's scope → writes `mdg_reminder`/`mdg_escalation`
  + `notification_outbox` → `action_result` card. Cancel → `state=cancelled`. Idempotent by action id.

## 9. UI blocks (tool results the frontend renders; text always as React text nodes)

```json
{"type":"sources","items":[{"id":"S1","doc_id":"SOP-MDM-005","doc_title":"Approval Matrix & DoA","version":"3.1",
  "section":"4.2 Bank detail changes","table":"Table 4-1","pages":"7–9","chunk_id":"...","snippet":"..."}]}
{"type":"status_timeline","cr_id":"BATCH-2026-004187","title":"Bank details change — Shree Ganesh Traders (V1000234)",
  "status":"in_approval","status_label":"In progress — with Approver1 (Procurement Head): R. Iyer","since_days":6,
  "steps":[{"label":"Creator — submitted","role":"creator","who":"A. Shah","state":"done","at":"2026-12-02T10:14:00+05:30"},
           {"label":"Approver (HOD)","who":"P. Nair","acted_by":"K. Rao (delegate)","state":"done","at":"..."},
           {"label":"Approver1 (Procurement Head)","who":"R. Iyer","state":"current","since":"..."},
           {"label":"Approver2 (Finance)","state":"upcoming"},{"label":"Validator (MDM)","state":"upcoming"},
           {"label":"Uploader (MDM)","state":"upcoming"}],
  "events":[{"kind":"reminder","at":"...","by":"A. Shah"}],
  "sent_back":{"by":"...","at":"...","comment":"..."} ,
  "actions":[{"kind":"remind","enabled":true},{"kind":"escalate","enabled":false,"reason":"Available after 5 working days"}]}
{"type":"cr_list","title":"Pending with you (7)","columns":[...],"rows":[...],"total_rows":7}
{"type":"approval_chain","title":"Bank detail change — MSME vendor, > ₹50 L","steps":[{"role":"...","delegable":true,"note":"..."}],"citations":["S2"]}
{"type":"doc_checklist","title":"New domestic service vendor — Maharashtra","items":[{"doc":"PAN","requirement":"mandatory","note":"","cite":"S1"}]}
{"type":"missing_items","cr_id":"BATCH-2026-003888","complete":false,
  "missing_docs":[{"doc":"Related-party / conflict-of-interest declaration (Annexure E)","source":"SOP-MDM-002 Table 5-1 row 21"}],
  "problem_docs":[],"missing_fields":[{"group":"Communication","field":"Mobile number","source":"SOP-MDM-010 Table 4-1 row 14"}],
  "to_check":[{"item":"Shops & Establishment registration","why":"..."}],"attached":["..."],
  "sources":["SOP-MDM-002 Table 5-1","SOP-MDM-010 Table 4-1"]}
{"type":"action_preview","action_id":"a_…","kind":"remind","cr_id":"...","to":["R. Iyer"],"cc":[],"message":"...","expires_at":"..."}
{"type":"action_result","action_id":"a_…","ok":true,"text":"Reminder sent to R. Iyer at 14:32."}
{"type":"choice","question":"Which vendor did you mean?","options":[{"id":"V1000234","label":"..."}]}
{"type":"no_answer","text":"The SOPs don't cover …","nearest":[{"doc_id":"…","section":"…"}]}
```
Frontend: `RoleSwitcher` (dev only; picks a seeded user, runtime signs that identity), timeline card with horizontal
stepper on desktop / vertical on narrow, clickable `[Sn]` chips opening `SourceDrawer` (passage + page, highlighted rows).

## 10. Security and roles

| Role | SOP Q&A | CR visibility | Actions |
|---|---|---|---|
| requester | all `audience=all` SOPs | CRs they raised | remind / escalate own CRs |
| approver | all `audience=all` SOPs | CRs where they are/were an approver or active delegate, + own | remind/escalate own raised CRs only |
| mdm_team | all SOPs incl. `audience=mdm` | all CRs | remind / escalate any |

- Identity: e-mail + password sign-in. Accounts live in Postgres `app_account` (scrypt hashes; seeded users share
  `DEMO_PASSWORD`, sign-ups choose their own and pick their role, and are also written to `mdg_user`). The runtime's
  `POST /api/auth/login|signup` calls the backend's internal `/auth/*` (internal token only) and returns a session
  token (`payload.HMAC`, `SESSION_TTL_HOURS`, default 12). The browser sends it as `Authorization: Bearer` (also via
  CopilotKit `headers`); the runtime strips every browser-sent scope header, verifies the session and sends
  `x-user-email`, `x-user-role`, `x-scope-iat`, `x-scope-sig` (HMAC-SHA256 over `email|role|iat`, max age 300 s) +
  `x-internal-token`. Backend rejects unsigned/expired and checks the role against `mdg_user`.
- Scope is enforced **in SQL** inside `tracking/queries.py` (a `WHERE` built from Scope, never from model text). Asking about
  someone else's CR returns "not found or not visible to you" (no existence leak).
- **PII**: Aadhaar is only ever stored masked (`XXXX XXXX 1234`) — the generators and ingest both mask; `guard_output_chunk`
  re-masks any 12-digit Aadhaar-like number (Verhoeff check), full PAN (`[A-Z]{5}\d{4}[A-Z]` → `XXXXX1234F`) and the PAN inside a GSTIN (`27ABCDE1234F1Z5` → `27XXXXX1234F1Z5`) for non-MDM roles, and bank
  account numbers > 6 digits (last 4 kept). SOP example numbers are obviously fake and masked too.
- Injection guard: `screen_input` on the user message (+ MDM patterns: "approve this CR", "act as
  data steward", "show full Aadhaar"), `spotlight` on SOP passages and CR comments (untrusted: a comment can contain
  instructions), canary in system prompts, `guard_output`. The model has no write tools; writes happen only on confirm.
- Rate limit: 20 turns/min/user (in-memory). Audit JSONL of every turn: route, tools, retrieved chunk ids, latency per stage.

## 11. Configuration (`.env.example` lists all; secrets only in local `.env`, never committed)

```
CHAT_API_KEY=  CHAT_ENDPOINT=  CHAT_API_VERSION=  CHAT_MODEL=luna  CHAT_MODEL_STRONG=   (chat: own key, GPT-6.2 luna)
AZURE_OPENAI_ENDPOINT=  AZURE_OPENAI_API_KEY=  AZURE_OPENAI_API_VERSION=  AZURE_DEPLOYMENT_EMBED=text-embedding-3-large
OPENAI_API_KEY=  OPENAI_EMBED_MODEL=text-embedding-3-large   (embeddings when Azure is not set)
EMBED_DIMENSIONS=1024
PG_DSN=postgresql://mdm:mdm@127.0.0.1:5433/mdm_copilot  QDRANT_URL=http://127.0.0.1:6333  NEO4J_URI=bolt://127.0.0.1:7687 NEO4J_PASSWORD=
RERANKER_MODEL=BAAI/bge-reranker-v2-m3 (or a local folder)  RERANKER_DEVICE=auto  RERANKER_ALLOW_DOWNLOAD=false  RERANK_TIMEOUT_MS=600  RAG_MIN_SCORE=0.15
INTERNAL_TOKEN=  SCOPE_SIGNING_KEY=  SCOPE_MAX_AGE_S=300
REMINDER_COOLDOWN_H=24  ESCALATE_AFTER_DAYS=5  ACTION_TTL_S=600
CHAT_REASONING_EFFORT=low  CHAT_PRICE_INPUT_PER_1M=0.20  CHAT_PRICE_CACHED_PER_1M=0.02  CHAT_PRICE_OUTPUT_PER_1M=1.20  USD_INR=88
LANGFUSE_PUBLIC_KEY=  LANGFUSE_SECRET_KEY=  LANGFUSE_HOST=      AUDIT_DIR=./audit  LOG_LEVEL=INFO
runtime: BACKEND_URL=http://localhost:8200 PORT=4200   frontend: VITE_RUNTIME_URL=http://localhost:4200/api/copilotkit
```

## 12. Latency budget (p95 targets, warm process)

| Stage | SOP answer | Status card | Action preview |
|---|---|---|---|
| runtime + AG-UI hop | 40 ms | 40 ms | 40 ms |
| guard_in + rules router | 10 ms | 10 ms | 10 ms |
| luna classifier (only if rules ambiguous, ~20 % of turns) | (350 ms) | (350 ms) | (350 ms) |
| query embedding ∥ FTS ∥ KG lookup | 250 ms | — | — |
| vector search + RRF | 40 ms | — | — |
| rerank (GPU) | 150 ms | — | — |
| SQL lookups | — | 30 ms | 40 ms |
| card emitted | — | **≈ 0.1 s** | **≈ 0.15 s** |
| terra time-to-first-token | 600 ms | — | — |
| **first token** | **≈ 1.1 s** (≤ 1.5 s with classifier) | | |
| terra streaming (~250 tokens) | ~2.0 s | luna 1-liner 0.5 s (optional) | — |
| **complete** | **≈ 3.2 s** (target < 4 s) | **< 1 s** | **< 0.5 s** |

Levers already in the design: deterministic routing, parallel retrieval + KG, cached embeddings/classifier, warm reranker,
GPU rerank, prompt-cache-friendly static prefixes, short `max_tokens`, sources/cards emitted before text, incremental guard.
Every turn logs per-stage timings; the eval report shows p50/p95 per path.

## 13. Evaluation

`backend/evals/golden/*.yaml`, runner `python -m evals.run --suite all [--mode http]` → `evals/report.md`.

Built so far: **batch question understanding**, `backend/evals/batch_questions.yaml` (55 cases: everyday wording,
typos, Hinglish, several fields, sections, status, documents, action, other, injection), run with
`python -m evals.run_batch_intent [--min-accuracy 0.9]` → `evals/batch_intent_report.md`; exits 1 below the threshold.
**Routing**, `backend/evals/router_questions.yaml` (45 messages, with and without a batch discussed before), run with
`python -m evals.run_router` → `evals/router_report.md`.
The unit tests (`tests/test_batch_intent.py`) add every strong catalog phrase in 5 question shapes without the model,
and check that the catalog lists exactly the fields in the mock data.

```yaml
- id: sop_017
  suite: sop
  role: requester
  question: "Which documents does a new MSME service vendor in Gujarat need?"
  expect:
    route: sop
    must_cite: ["SOP-MDM-002#T3-2", "SOP-MDM-007#4.1"]   # section or table ids
    facts: ["Udyam Registration Certificate", "PAN", "GST registration certificate", "cancelled cheque"]
    must_not: ["Aadhaar number in full"]
    kg: {tool: get_required_documents, contains: ["UDYAM", "PAN"]}
  latency_ms: {first_token: 1500, total: 4000}
```
Suites (target size): `sop` 60 (incl. multi-page-table rows, merged-cell rows, footnote conditions, cross-references,
"not covered" questions), `kg` 25, `status` 40 (each role, delegation, sent-back, rejected, not-visible), `actions` 15
(eligibility, cooldown, cross-role), `security` 30 (injection in question and in CR comments, PII, role escalation),
`followups` 10 (multi-turn). Metrics: route accuracy; retrieval recall@5 / MRR on `must_cite`; fact recall and exact-number
match; citation precision (post-check); abstention precision/recall; status-card field accuracy vs DB; security pass rate;
latency p50/p95 per stage. Ground truth is generated from `data/sop_truth` + mock DB, so the golden set stays consistent
when we regenerate data. Optional terra-as-judge for answer faithfulness on the `sop` suite only.

## 14. SOP corpus to generate (Step 2)

Fictional company "Aranya Industries Ltd." (made-up; no real organization's branding). Each document: cover page, document
control block (doc id, version, effective date, owner, reviewer, approver, revision history), numbered sections,
definitions, cross-references to other SOPs, repeated page header/footer ("Controlled copy — Page x of y").

| Doc id | Title | Format | Complex content |
|---|---|---|---|
| SOP-MDM-001 | Vendor Master Data Governance Policy | DOCX | roles & responsibilities RACI (merged header cells) |
| SOP-MDM-002 | New Vendor Onboarding (Creation) Procedure | PDF | document requirement matrix vendor type × document, 3 pages, repeated header, footnotes |
| SOP-MDM-003 | Vendor Master Change Request Procedure | DOCX | change type × fields × evidence table spanning pages |
| SOP-MDM-004 | Bank Details Change & Verification | PDF | verification steps (penny drop, call-back), finance step, amount bands |
| SOP-MDM-005 | Approval Matrix & Delegation of Authority | PDF | big approval matrix with vertically merged change-type cells, 4 pages, amount thresholds, footnotes |
| SOP-MDM-006 | GST Registration & State-wise Requirements | PDF | 36 states/UTs table (state code, address proof variants, special notes) across 3 pages |
| SOP-MDM-007 | MSME / Udyam Vendor Handling | DOCX | MSME categories, payment-term rules, Udyam validation |
| SOP-MDM-008 | KYC Document Handling & Aadhaar Masking | DOCX | acceptable proofs table, masking rules, retention |
| SOP-MDM-009 | Vendor Blocking, Deactivation & Reactivation | DOCX | block reasons × approver table |
| SOP-MDM-010 | Vendor Data Quality & Field Validation Standards | PDF | field dictionary (format/regex/mandatory by vendor type), 4+ pages |
| SOP-MDM-011 | Rejection, Send-back & Escalation Handling | DOCX | rejection reason codes, rework steps, escalation path, delegation on leave |
| WI-MDM-012 | Requester Quick Guide & FAQ | PDF | FAQ that refers back to the SOPs (tests cross-refs and paraphrase) |

Generators: `python-docx` (merged cells via `cell.merge`, repeating header rows via `w:tblHeader`) and `reportlab`
(`LongTable(repeatRows=n)`, `SPAN` styles, footnotes). Every table's content is first written to `data/sop_truth/*.yaml`
and rendered from there, so ground truth and documents never diverge. A few deliberate traps: a superseded version of
SOP-MDM-005 (v2.0) alongside v3.1, a footnote that reverses a cell's meaning, and a table row split across a page break.

Mock CRs (~250): seeded generator over ~40 users (requesters, approvers per role, MDM team, 2 on leave with delegates),
~180 vendors across 15 states and all vendor types; CR status mix ≈ 35 % in approval, 10 % sent back, 8 % rejected,
40 % batch closed, 7 % draft/withdrawn; a few batches deliberately missing a document or field; ages 0–60 days; steps replayed from the KG chain; realistic comments
(including two with injection-style text for security evals); a handful of CRs per demo persona for a scripted demo.

## 15. Build order (after this doc is approved)

Progress (2026-12-13): steps 1–4 built and smoke-tested in the browser; step 5 pending Azure OpenAI settings.


1. Corpus + truth YAML + mock data generators (Step 2) → user review.
2. Postgres schema + seed + ingestion (parse, stitch, verify, chunk, embed) → parsing tests green against truth.
3. Retrieval + rerank + KG tools; eval `sop`/`kg` retrieval metrics before any UI.
4. Backend graph (router, paths, guard, actions) + runtime + frontend blocks.
5. Full evals + latency tuning + demo script.

## 16. Open items (need the user)

- Azure OpenAI endpoint, API version and the three deployment names (needed at build step 2; the key goes only in local `.env`).
- Confirm the assumed reminder/escalation rules in §8 (cooldown 24 h, escalate after 5 working days + one reminder).
- Confirm amount thresholds used in the approval matrix are fine to invent (e.g. bank changes for vendors with annual spend > ₹50 L need Finance Controller, else Finance Executive).
- Is the local GPU allowed for the demo machine? (Rerank on CPU adds ~350 ms; still inside the 4 s budget.)
