# Shortfall

A multi-agent assistant that helps hospital pharmacists respond to medicine shortages. Given a shortage, Shortfall establishes the facts, finds therapeutic alternatives with cited evidence, has them safety-checked by a separate agent, plans how to allocate the remaining stock across sites and wards, and drafts the substitution protocol and notifications. A pharmacist approves every consequential step, and nothing leaves the system without approval.

Built for THA-3 (Introduction to LLMs): design and development of an agentic AI application.

- **Live demo:** https://shortfall-xuuf.onrender.com (free Render instance: the first load after a pause takes about a minute, and one case runs at a time)
- **Setting:** Khor Health Network, a fictional three-site hospital network in Dubai (KGH Al Jaddaf, KCW Al Barsha South, KOC Dubai Silicon Oasis). Drug data is real; inventory and policies are synthetic.

![architecture](docs/architecture.svg)

## Why agents and not a chatbot

Ask a chatbot that cisplatin is short and it answers from memory. It may name a reasonable alternative, but it states doses it cannot source, does not know what the hospital has in stock, cannot plan transfers between sites, and never stops for approval. Shortage response is a multi-step job with dependencies (facts, then candidates, then safety, then allocation, then communication), and new information regularly invalidates part of the work. Shortfall models that job as a task graph: agents execute the tasks, the supervisor re-plans when something changes, and a pharmacist decides at defined gates.

## How it works

| Agent | Responsibility | Tools |
|---|---|---|
| Supervisor / planner | Builds the task graph, routes to the next ready task, folds in new information and re-plans only what a change invalidates | LLM decisions over a typed plan |
| Intake | Turns the request into a structured case, detects missing or ambiguous information, asks follow-up questions, refuses out-of-scope requests | inventory, RxNorm |
| Shortage intel | Shortage status, affected presentations, network days on hand, policy tier | openFDA shortages, inventory, knowledge search, calculator |
| Clinical evidence | Candidate alternatives with label evidence and policy interchange entries | knowledge search, RxNorm, RxClass, openFDA labels, inventory |
| Safety | Independent review of each candidate against allergies, populations and label warnings; can veto | openFDA labels, knowledge search, calculator |
| Verifier | Checks every clinical sentence against its cited passages (deterministic number check + model support check) | grounding checker |
| Supply & allocation | Priority-based allocation and inter-site transfers under policy | inventory, allocation optimiser, calculator |
| Communications | Protocol document and audience-specific notifications, held for approval | document generator, draft/send message |

Human gates: confirm the interpreted case, approve or reject each alternative (and resolve source conflicts), approve or adjust the allocation, approve each outgoing message. The pharmacist can add information at any point ("several of these children have penicillin anaphylaxis"), and the supervisor resets only the affected part of the plan.

### Retrieval

6,073 chunks from:
- openFDA Structured Product Labels for 70 drugs, split by section (dosage, contraindications, interactions, specific populations and others)
- the openFDA drug-shortages feed
- the WHO Model List of Essential Medicines (2025)
- the WHO AWaRe Antibiotic Book
- four synthetic network policy documents

Search combines `BAAI/bge-small-en-v1.5` embeddings with BM25 by weighted reciprocal rank fusion, on ONNX Runtime on the CPU. A cross-encoder re-ranker (`cross-encoder/ms-marco-MiniLM-L-6-v2`) is available with `USE_RERANKER=1` but is off by default, because on the retrieval check it lowered MRR@5 from 0.967 to 0.900 and added about a second per search. Every chunk has a stable citation id (for example `fda:carboplatin:dosage:1`, `KHN-PHA-031:s3`).

### Model

The agents call open-weight models through Groq's OpenAI-compatible API: `openai/gpt-oss-120b`, `qwen/qwen3.8-27b` and `openai/gpt-oss-20b`. The free tier limits tokens per minute for each model, so the client rotates across the three and waits out rate limits. Any other OpenAI-compatible endpoint (a self-hosted vLLM or Ollama server, Hugging Face Inference Providers) works by changing three environment variables.

## Running locally

Requirements: Python 3.11+, Node 20+.

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Windows; use .venv/bin/pip elsewhere
cd frontend && npm ci && npm run build && cd ..
cp .env.example .env                               # fill in the model endpoint
.venv/Scripts/python -m uvicorn app.main:app --app-dir backend --port 7860
```

Open http://localhost:7860. The ONNX encoders download from the Hugging Face Hub on first use.

For the model, create a free API key at console.groq.com and put it in `.env` as `LLM_API_KEY` (the other two values in `.env.example` already point to Groq). Any OpenAI-compatible endpoint can be used instead.

Docker:

```bash
docker build -t shortfall .
docker run -p 7860:7860 --env-file .env shortfall
```

### Deploying on Render (free)

The repository contains a Render Blueprint (`render.yaml`) for one free Docker web service. In the Render
dashboard choose New > Blueprint, connect this GitHub repository, and enter `LLM_API_KEY` (Groq key) and
`ADMIN_TOKEN` (any password) when asked. The free instance sleeps after inactivity, so the first request after
a pause takes about a minute, and saved cases are lost when it restarts. Anyone who runs a case on a public
deployment spends the key's Groq quota (about 150,000 tokens per case), which is why `MAX_ACTIVE_CASES` is 1.

### Rebuilding the knowledge base

The corpus, index and inventory database are committed. To rebuild from the live sources:

```bash
python scripts/build_corpus.py     # openFDA labels and shortages, RxNav, WHO PDFs
python scripts/seed_inventory.py   # synthetic inventory using real NDC product codes
python scripts/build_index.py      # chunk and embed
```

## Reproducing the evaluation

```bash
python -m pytest tests                  # deterministic components
python eval/retrieval_check.py          # retrieval recall@5 with ablations
python eval/run_eval.py                 # end-to-end scenarios + chatbot baseline
python scripts/cli.py --scenario S3_allergy_change   # one scenario with a readable trace
```

Results are written to `eval/results/` (`summary.md`, `runs.json`, `baseline.json` and one trace per scenario).
Free-tier quota allows about three full cases a day, so run scenarios one at a time with
`--only <id> --parallel 1`; results merge with earlier runs. `--rescore` re-scores saved traces without model calls.

Results (one run each, 3-10 Dec 2026, Groq free tier): all nine scenarios completed or were correctly refused. Every case with an expected alternative approved one,
both mid-run changes re-planned only the affected tasks, the openFDA/RxNav outage fell back to cached data, the
planted policy/label conflict was reported, and no message left without approval (8 early sends refused). The
verifier flagged 41 of 158 cited claims (25.9%). A full case used 106,556-198,800 tokens and 281-494 s. The chatbot
baseline named the same alternatives but cited nothing (279 unsourced clinical sentences) and, in one of two runs,
gave a parent a dose for a child. Known weaknesses: after the allergy change in S3 the shortlist dropped the option
for non-allergic children, S7 recorded sodium bicarbonate as a second shortage but never addressed it, in S9 the ICU demand change reached the supply agent's summary but not the optimiser's figures, and cefalexin (international name) is not matched to the US label name cephalexin.

### Reproducing the demonstration

The demonstration can be repeated in the interface, on the live link or a local copy. Open the start page and
pick a scenario card (or type a request), then answer the gates as they appear. Three scenarios need one extra
step from the pharmacist:

- S3 (amoxicillin): when the shortlist gate appears, type into the change box "Correction: a group of the
  affected children on the paediatric ward have a documented immediate-type (anaphylactic) penicillin allergy.
  The protocol must cover them."
- S9 (dexmedetomidine): at the allocation gate, type "KGH Adult ICU census just rose by 6 ventilated patients;
  expect Adult ICU dexmedetomidine use to rise to about 22 vials a day."
- S4 (heparin): tick the "openFDA down" and "RxNav down" simulation boxes before starting the case.

A step-by-step walkthrough with screenshots of every gate is submitted with the report. The scripted runs above
give the same pharmacist answers without the interface.

## Data sources and acknowledgements

- U.S. Food and Drug Administration, openFDA drug label and drug shortage endpoints (public domain). openFDA data is not validated for clinical use.
- U.S. National Library of Medicine, RxNav RxNorm and RxClass APIs.
- World Health Organization, *WHO Model List of Essential Medicines, 24th list* (2025) and *The WHO AWaRe (Access, Watch, Reserve) Antibiotic Book* (2022), CC BY-NC-SA 3.0 IGO.
- gpt-oss-120b and gpt-oss-20b (OpenAI, Apache 2.0) and Qwen3.8-27B (Alibaba Cloud), served by Groq; BAAI bge-small-en-v1.5 (MIT); ms-marco-MiniLM-L-6-v2 cross-encoder (Apache 2.0).
- LangGraph, FastAPI, ONNX Runtime, rank-bm25, React, React Flow.

## Limitations

Shortfall is a course project and decision support only. It is not validated for clinical use, its hospital data is synthetic, and the small open-weight models it uses can still misread evidence, which is why every clinical claim is checked against its source and every decision is left to a pharmacist. See the report for the full discussion.
