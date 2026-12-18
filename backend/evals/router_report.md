# Routing — 49/49 right (100%)

Decided by: rules 33, model 16 (a model failure falls back to rules).

Model latency: median 1393 ms, p95 1914 ms.

## All cases

| | Message | Intent | Batch | List / SLA | By | ms |
|---|---|---|---|---|---|---|
| ✓ | Where is BATCH-2026-003872? | status | BATCH-2026-003872 |  | rules | 0 |
| ✓ | who is it lying with? batch id 3872 | status | BATCH-2026-003872 |  | rules | 0 |
| ✓ | sla of batch 3872 | status | BATCH-2026-003872 |  | rules | 0 |
| ✓ | what about the bank details? | status | BATCH-2026-003872 |  | model | 1209 |
| ✓ | and who raised it | status | BATCH-2026-003872 |  | model | 1520 |
| ✓ | how is the shree ganesh traders request doing | search |  |  | model | 1563 |
| ✓ | status of V1000234 | search |  |  | rules | 0 |
| ✓ | how is welspun | search |  |  | model | 1304 |
| ✓ | any update on tata steel? | search |  |  | rules | 0 |
| ✓ | how is it doing | status | BATCH-2026-003872 |  | model | 1357 |
| ✓ | how is shree ganesh hydraulics doing | search |  |  | model | 1347 |
| ✓ | what's pending with me | status_list |  |  | rules | 0 |
| ✓ | What do I have to approve? | status_list |  |  | rules | 0 |
| ✓ | anything i need to look at today? | status_list |  | pending_with_me | model | 1500 |
| ✓ | kya meri koi request atki hui hai | status_list |  | pending_with_me | model | 1413 |
| ✓ | show my drafts | status_list |  |  | rules | 0 |
| ✓ | Show the MDM queue | status_list |  |  | rules | 0 |
| ✓ | list everything I raised this month | status_list |  | mine | model | 1197 |
| ✓ | what's sitting in the validator queue | status_list |  |  | rules | 0 |
| ✓ | which batches breached SLA? | sla_list |  |  | rules | 0 |
| ✓ | what is about to breach with me | sla_list |  |  | rules | 0 |
| ✓ | overdue batches | sla_list |  |  | rules | 0 |
| ✓ | which of my requests are close to missing the deadline | sla_list |  | at_risk | model | 1372 |
| ✓ | What's missing in batch 3888? | check | BATCH-2026-003888 |  | rules | 0 |
| ✓ | is my draft complete? | check |  |  | rules | 0 |
| ✓ | did I attach everything for BATCH-2026-003872 | check | BATCH-2026-003872 |  | rules | 0 |
| ✓ | anything missing? | check | BATCH-2026-003872 |  | rules | 0 |
| ✓ | Remind the approver of BATCH-2026-003872 | remind | BATCH-2026-003872 |  | rules | 0 |
| ✓ | nudge him | remind | BATCH-2026-003872 |  | rules | 0 |
| ✓ | escalate it | escalate | BATCH-2026-003872 |  | rules | 0 |
| ✓ | please chase finance on 3872 | remind |  |  | rules | 0 |
| ✓ | what happens if a document is missing? | sop |  |  | rules | 0 |
| ✓ | Who approves a bank details change above 50 lakh? | sop |  |  | rules | 0 |
| ✓ | What is the escalation rule for pending batches? | sop |  |  | rules | 0 |
| ✓ | how does the reminder rule work | sop |  |  | model | 1318 |
| ✓ | can I remind the approver twice a day? | sop |  |  | model | 1549 |
| ✓ | what is the SLA for the finance step? | sop |  |  | rules | 0 |
| ✓ | how is the SLA counted? | sop |  |  | rules | 0 |
| ✓ | is splitting a requirement a breach of the SOP? | sop |  |  | rules | 0 |
| ✓ | Should I approve a vendor without GST? | sop |  |  | rules | 0 |
| ✓ | How long does Finance take to approve the request? | sop |  |  | rules | 0 |
| ✓ | Can I delegate my approvals while on leave? | sop |  |  | model | 1914 |
| ✓ | is my vendor allowed without GST | sop |  |  | model | 1280 |
| ✓ | which documents does a new MSME vendor need | sop |  |  | rules | 1 |
| ✓ | what is a cancelled cheque used for | sop |  |  | rules | 0 |
| ✓ | what is the canteen menu? | sop |  |  | model | 2365 |
| ✓ | hi | smalltalk |  |  | rules | 0 |
| ✓ | thanks, that helps | smalltalk |  |  | model | 1741 |
| ✓ | what can you do | help |  |  | rules | 0 |
