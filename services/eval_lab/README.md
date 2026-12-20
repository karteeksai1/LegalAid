# LegalAid RAG Quality Lab

The evaluation app runs at http://127.0.0.1:8010, alongside the existing LegalAid UI and AI service. It uses the 50-case ContractNLI golden dataset and 4,180 stable evidence sections across 50 contracts.

## Start

From the repository root, run `pnpm dev:eval`. The existing AI Python environment already has the needed dependencies. A fresh environment can install `services/eval_lab/requirements.txt`. The equivalent start command is `python -m uvicorn services.eval_lab.app:app --host 127.0.0.1 --port 8010`.

Copy `.env.eval.example` to `.env.eval`, fill only the values needed, and restart the service. The service reads root `.env` first and `.env.eval` overrides it. Avoid leaving empty override keys for credentials you intend to inherit. Credentials are never returned by the status API or saved with experiment results.

Set `EVAL_PINECONE_HOST` to your existing Pinecone dense index host. Use cosine distance and the embedding model's dimension. The default `multilingual-e5-large` uses 1024 dimensions. Supply `PINECONE_API_KEY` and, for answer evaluation, `GROQ_API_KEY`. The existing `GROQ_MODEL` is reused unless overridden. No index is created or deleted by the app.

Open Connection & setup, click Embed & index corpus, and wait until all sections are verified through Pinecone fetch. Indexing sends public contract text to Pinecone and incurs embedding/write charges. The namespace is derived from corpus, embedding model, index host, and sectioning version. Reindexing upserts the same IDs in that namespace. The original LegalAid document namespaces are untouched.

Start with a five-case development run. Cases are selected deterministically by round-robin label, so small smoke runs include support, contradiction, and abstention. Select 50/all for the complete benchmark or 15/held-out for the held-out subset. Do not tune on held-out results. All three strategies always run for the same selected cases. The optional oracle arm supplies published evidence and is identified separately.

## Architecture and reuse

The existing chat retrieval function in `services/ai/app/api/documents.py` uses keyword/synonym scoring. It does not perform Pinecone vector retrieval. The lab implements real vector retrieval as an isolated FastAPI app. It reuses the Python environment, Groq configuration/provider, golden dataset and deterministic scorer. A small static dashboard is served by FastAPI so the app needs one local port and no additional frontend build.

`core.py` handles corpus loading, BM25, RRF and context assembly. `providers.py` calls Pinecone's versioned REST embedding/query/upsert/rerank APIs and Groq's JSON chat completion API. `runner.py` bounds concurrent cases and persists each completed strategy result. `store.py` uses local SQLite with WAL in `work/eval_lab/results.sqlite3`. This local-first choice avoids requiring Neon connectivity for the evaluation dashboard. Use a single server worker. Interrupted jobs are marked interrupted at restart and may be rerun as new experiments.

Vector search retrieves source sections with a document-ID filter. Hybrid retrieves vector and lexical candidates, then combines them using equal-weight reciprocal-rank fusion with k=60. The lexical engine is an actual local Okapi BM25 implementation with k1=1.5, b=0.75, and per-contract IDF. Hybrid + reranking applies the configured Pinecone reranker to the same hybrid candidate pool. The section unit keeps evidence IDs independent of future chunking experiments. All strategies share model, prompt, temperature zero, corpus, hypothesis, candidate count, and context budget. Order rotates across cases to reduce systematic timing bias. Queries are embedded independently for each strategy and charged to that strategy.

Only document text and metadata enter the retrieval index. Golden answers and evidence labels are read by the scorer after generation. Oracle is the explicit exception. Each run records dataset/corpus/code/prompt/evaluator/config hashes, model names, index host and namespace, pricing assumptions and the exact case list. Temperature zero does not guarantee provider-level reproducibility or freeze provider model revisions.

## Metrics and diagnostics

Hit@5, Recall@5 and MRR use unique source section IDs against the published evidence sets. NotMentioned cases have null retrieval metrics and are excluded from those denominators. Label accuracy uses exact structured-label equality. Evidence precision/recall/F1 and citation validity reuse the golden scorer. Context citation validity also checks that citations appeared in selected context. Correct abstention and unnecessary abstention are available in case metrics and JSON exports. Category summaries and per-case traces are available in the dashboard.

A label match does not establish correctness of the free-text explanation. Evidence overlap is annotation agreement and cannot prove every generated claim is grounded. There is no LLM judge, so evaluator API cost is zero. Answer-generation and retrieval failures remain explicit, with answer accuracy counting application failures as failures. Evaluator errors are separately marked and excluded from unavailable metric denominators. Do not compare partial runs as completed results.

Local traces record preprocessing, embeddings (dimensions and usage), vector/lexical rankings, fusion, reranking, selected and skipped context, generation, validation, errors and timing. Provider response bodies on errors are suppressed. Trace inspection is in the case dialog and persisted/exported with runs. Langfuse export is not implemented in this slice. Failure categories are heuristic suggestions and can include retrieval miss, reranking loss, context truncation, insufficient context, generation error and citation failure. The benchmark has no dated legal labels for reliable outdated-evidence classification.

## Cost and regression comparisons

Configure the `EVAL_PRICE_*` values as USD per single token/read unit/rerank unit. Unknown rates display as unknown. These are usage-based estimates and exclude storage, index write charges and provider minimums. Initial indexing usage is tracked separately from experiment usage. Failed requests may incur unreported charges, so their costs remain unknown. No prices or benchmark gains are hardcoded.

The regression view compares completed experiments with identical cases and fixed comparison inputs. Accuracy and recall drop thresholds are configurable and initially provisional at 0.05. Establish thresholds from repeated baseline runs. Incompatible experiments are rejected. A 15-case held-out set gives coarse estimates and category counts can be very small.

## Validation

Run `pnpm test:eval`. Tests use fake providers and mocked HTTP responses, never paid APIs. The test suite checks metrics, fusion, context budgets, secret-safe failure recording, interrupted-job recovery, provider payloads, API preflight, and a three-strategy run. The browser was checked for initial rendering, dataset display and setup state. Live Pinecone/Groq benchmark calls remain unverified until a compatible Pinecone host is connected. No measured retrieval improvement is claimed.

The golden dataset itself remains version 2.0.0. See `evals/golden_v2/README.md` for attribution, license, selection and limitations.

Provider API references are https://docs.pinecone.io/reference/api/2025-10/inference/generate-embeddings, https://docs.pinecone.io/reference/api/2025-10/inference/rerank and https://docs.pinecone.io/reference/api/2025-10/data-plane/query.
