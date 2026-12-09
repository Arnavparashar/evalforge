# sample_app

A small RAG question-answering app, used as the **application under test** for Evalforge.
It retrieves passages with BM25 (keyword search, no embeddings), then makes one LLM call. Every
answer is recorded as an Evalforge trace with a `retrieve` span and a `generate` (LLM) span.

## Versions

Selected with `--version` or the `SAMPLE_APP_VERSION` env var. Each differs from A in exactly one
variable; retrieval (BM25, top 3) and sampling (temperature 0, seed 0) are identical.

| Version | Changes from A | Model | Prompt |
|---|---|---|---|
| A | – (baseline) | `openai/gpt-oss-20b` | grounded, extractive |
| B | grounding and answer-format instructions removed | `openai/gpt-oss-20b` | "You are a helpful assistant." |
| C | cheaper, weaker model | `allam-2-7b` | grounded, extractive (same as A) |

Every trace carries `metadata.app_version`, `metadata.model` and `metadata.prompt_template_hash`
(first 12 hex chars of SHA-256 over the system prompt and user template), plus `retriever`,
`top_k`, `temperature` and `question_id`.

Models can be overridden with `SAMPLE_APP_MODEL_SMALL` and `SAMPLE_APP_MODEL_WEAK`, and the
provider with `LLM_BASE_URL` / `LLM_API_KEY`. Any OpenAI-compatible API works (Groq, OpenAI, Ollama).

## Run

```sh
make apikey PROJECT=sample-app            # once; copy the ef_... key
make sample-app VERSION=A KEY=ef_...      # all 60 questions; LIMIT=5 for a quick run
```

The run prints SQuAD exact match / F1, BM25 retrieval hit rate, latency and answer length.
These are the app's own sanity numbers; the platform's scorers come in Phase 3.

## Data

`data/squad_subset/` holds 60 questions and a 229-paragraph retrieval corpus taken from the
SQuAD v1.1 dev set. See [data/README.md](data/README.md) for attribution and license.
