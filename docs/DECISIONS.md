# Decisions and assumptions

| # | Date | Decision / assumption | Source |
|---|---|---|---|
| 1 | 2026-12-13 | Architecture v0.1 approved; build fresh on CopilotKit + FastAPI (AG-UI) + Azure OpenAI, no text-to-SQL layer | user |
| 2 | 2026-12-13 | Fictional company "Aranya Industries Ltd."; all names, vendors and numbers invented | assumption |
| 3 | 2026-12-13 | Spend thresholds invented: ₹50 lakh (FC / non-delegable PH), ₹2 lakh one-time limit; v2.0 used ₹25 lakh / ₹1 lakh | assumption (user had not objected; confirm) |
| 4 | 2026-12-13 | Reminder ≤ 1 per step per 24 h; escalation L1 after ≥ 5 working days + ≥ 1 reminder → approver's manager, cc steward lead; L2 MDM-only after +5 days → Head – MDM. Written into SOP-MDM-011 Table 6-1 | assumption (confirm) |
| 5 | 2026-12-13 | Contact details change is approved by the MDM Data Steward only (call-back), so the chain can vary by change type | assumption |
| 6 | 2026-12-13 | Send-back resumes at the step that sent it back, except when bank details or vendor type changed (restart from step 1) | assumption |
| 7 | 2026-12-13 | PAN and bank account stored in full (as in MDG), masked on display for requesters/approvers (PAN `XXXXX1234F`, account last 4); GSTIN shown in full (public registry); Aadhaar only last 4 digits | SOP-MDM-008 Table 5-1 |
| 8 | 2026-12-13 | Mock timestamps are relative to `as_of` 2026-12-14 10:30 IST; the DB loader shifts them by whole weeks to the current week | design |
| 9 | 2026-12-13 | Tools venv `.venv-tools` on Python 3.12 via uv with `--system-certs` (corporate TLS inspection) | environment |
| 10 | 2026-12-13 | SOP search moved from Postgres (FTS + pgvector) to **Qdrant**: one collection, named dense vector (Azure, 1024-d cosine, HNSW) + BM25 sparse vector (local Snowball tokenizer, IDF in Qdrant), RRF fusion inside Qdrant; payload filters for status/audience/doc | user ("use separate vector DB") |
| 11 | 2026-12-13 | SOP graph + knowledge graph moved to **Neo4j 5 Community** (documents, sections, tables, rows, footnotes, chunks, cross-references, approval rules/steps/roles, document requirements, states; every fact `SOURCED_FROM` its table row). Postgres keeps only MDG mock data, actions, audit-adjacent tables and the embedding cache | user |
| 12 | 2026-12-13 | Qdrant chosen over Chroma: native sparse+dense hybrid with server-side fusion and payload filtering | design (agreed with user) |
| 13 | 2026-12-13 | BM25 sparse vectors are computed locally (no fastembed model download) so ingestion works behind the corporate proxy | environment |
| 14 | 2026-12-13 | Agent turn is a plain async engine (rules router → status / SOP / action paths) that emits AG-UI events directly, instead of a LangGraph `StateGraph`. Same flow as §2, fewer moving parts and no framework hop in the latency path; conversation context comes from the AG-UI message history | design |
| 15 | 2026-12-13 | Demo clock = seeded `as_of` + real time since seeding, so pending ages match the generator (e.g. 8 working days) regardless of when the demo runs | design |
| 16 | 2026-12-13 | Reranker (bge-reranker-v2-m3) is optional: huggingface.co is blocked (HTTP 403) on this network, so search uses Qdrant's RRF order until the model folder is copied in and `RERANKER_MODEL` points at it. The app never downloads models at request time | environment |
| 17 | 2026-12-13 | Without Azure OpenAI the SOP path still answers: knowledge-graph facts and top passages with citations, labelled as composed without the language model | design |
