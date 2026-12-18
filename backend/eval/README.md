# Evaluation

**One report with every measure:** `python -m eval.scorecard` (add `--live` to also run the golden set and both edge-case
suites against the backend on :8200, `--tests` for the unit tests). It writes `eval/results/scorecard-<time>.md`:
SOP parsing accuracy, knowledge-graph integrity, routing and batch-question accuracy, golden-set answer quality and
retrieval (hit@1/@3/@5, MRR), the confidence badge against pass rate, edge-case robustness, the input guard and masking
on a labelled set (`eval/safety_set.yaml`), access control (every user against every batch), and speed and cost per route.

# Golden set: 100 SOP questions

`golden_sop.yaml` holds 100 questions written from the SOP source files in `data/sop_truth/`. Each question has:
- a ground-truth answer
- must-have facts (regexes)
- wrong values that must not appear
- the SOP section(s) the answer comes from

| Category | Items | What it tests |
|---|---|---|
| lookup | 26 | a single fact from a paragraph |
| table | 21 | a fact from a table row or footnote |
| numeric | 15 | ₹ thresholds, SLA hours, day limits |
| procedure | 12 | who approves, what happens next |
| multi_hop | 11 | needs two sections or two SOPs |
| version | 5 | current vs superseded SOP-MDM-005 v2.0 values |
| negative | 6 | the SOPs say it is not allowed |
| out_of_scope | 4 | not covered at all: the Copilot must say so, not invent |

## Run it

The backend must be running on :8200.

```powershell
cd D:\MDM-Copilot\backend
.venv\Scripts\python -m eval.run_golden                  # all 100
.venv\Scripts\python -m eval.run_golden --ids G001,G078  # a few
.venv\Scripts\python eval\validate_golden.py             # after editing the YAML
```

The report also has a **Confidence vs correct** table: how often answers with each confidence badge (High / Medium / Not in the SOPs) passed (decision #35).

The run writes `eval/results/golden-<time>.md` (summary and every failure, with the reason) and a `.json` file with every answer.

## Turning on the OpenAI model

Put the key in the repository's `.env` file, in **CHAT_API_KEY**. Do not use `OPENAI_API_KEY`: that one is for embeddings, and setting it changes how search works.

```
CHAT_API_KEY=sk-...            # your OpenAI key
CHAT_ENDPOINT=                 # blank = api.openai.com
CHAT_MODEL=gpt-...             # a model your key can use, for routing and the grader
CHAT_MODEL_STRONG=             # optional: a stronger model for SOP answers
```

Restart the backend, then run the golden set again. With a key, two things change:
- **Answers:** the Copilot writes the answers with the model instead of quoting SOP sentences.
- **Grader:** the same model grades each answer against the expected answer as correct, partial or incorrect, and flags invented claims.

The grader is the same model that writes the answers, so treat its verdicts as a second opinion. The must-have fact checks stay the main score.

## Reading the score

- **Retrieval top 1 / top 3 / anywhere:** did the search find the right SOP section? If not, fix search (synonyms, chunking).
- **Facts present:** did the answer actually state the fact? If retrieval found the section but the fact is missing, the answer step is the problem.
- **A question passes** when the facts are present, no wrong value appears, and the grader (if on) did not say incorrect.
