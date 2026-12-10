"""The RAG app: retrieve with BM25, then ask the LLM. Every answer is one Evalforge trace."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import evalforge
from sample_app.bm25 import BM25
from sample_app.llm import Provider
from sample_app.pricing import cost_usd
from sample_app.versions import MAX_TOKENS, TEMPERATURE, TOP_K, AppVersion


def _default_data_dir() -> Path:
    """`SAMPLE_APP_DATA_DIR`, else the source checkout's `sample_app/data/squad_subset`,
    else `./sample_app/data/squad_subset` (installed package run from the repo root)."""
    if env := os.environ.get("SAMPLE_APP_DATA_DIR"):
        return Path(env)
    in_checkout = Path(__file__).resolve().parents[2] / "data" / "squad_subset"
    return in_checkout if in_checkout.is_dir() else Path.cwd() / "sample_app/data/squad_subset"


DATA_DIR = _default_data_dir()
MAX_PASSAGE_CHARS = 1500  # keeps 3 passages well inside the smallest model's 4k context


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    answers: list[str]
    context_id: str


@dataclass(frozen=True)
class Answer:
    question_id: str
    text: str
    retrieved_ids: list[str]
    trace_id: str
    retry_wait_ms: float = 0.0
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None


def load_corpus(data_dir: Path = DATA_DIR) -> dict[str, dict[str, str]]:
    with open(data_dir / "corpus.jsonl", encoding="utf-8") as f:
        return {d["id"]: d for d in map(json.loads, f)}


def load_questions(data_dir: Path = DATA_DIR) -> list[Question]:
    with open(data_dir / "questions.jsonl", encoding="utf-8") as f:
        return [
            Question(q["id"], q["question"], q["answers"], q["context_id"])
            for q in map(json.loads, f)
        ]


class RagApp:
    def __init__(
        self,
        version: AppVersion,
        provider: Provider,
        corpus: dict[str, dict[str, str]] | None = None,
    ) -> None:
        self.version = version
        self.provider = provider
        self.corpus = corpus if corpus is not None else load_corpus()
        self.index = BM25({i: f"{d['title']}. {d['text']}" for i, d in self.corpus.items()})

    def metadata(self) -> dict[str, Any]:
        """Attached to every trace, so later phases can group and compare by version."""
        v = self.version
        return {
            "app_version": v.name,
            "model": v.model,
            "prompt_template_hash": v.prompt_template_hash,
            "retriever": "bm25",
            "top_k": TOP_K,
            "temperature": TEMPERATURE,
        }

    def answer(self, question: str, *, question_id: str | None = None) -> Answer:
        meta = self.metadata() | ({"question_id": question_id} if question_id else {})
        with evalforge.trace("rag_qa", input={"question": question}, metadata=meta) as trace:
            with evalforge.span("retrieve", kind="retrieval", input=question) as r:
                hits = self.index.search(question, TOP_K)
                r.update(output=[{"id": h.doc_id, "score": round(h.score, 4)} for h in hits])
            context = "\n\n".join(
                f"[{n}] {self.corpus[h.doc_id]['title']}: "
                f"{self.corpus[h.doc_id]['text'][:MAX_PASSAGE_CHARS]}"
                for n, h in enumerate(hits, 1)
            )
            messages = [
                {"role": "system", "content": self.version.system_prompt},
                {
                    "role": "user",
                    "content": self.version.user_template.format(
                        context=context, question=question
                    ),
                },
            ]
            with evalforge.span(
                "generate", kind="llm", model=self.version.model, input=messages
            ) as g:
                result = self.provider.chat(
                    self.version.model,
                    messages,
                    temperature=TEMPERATURE,
                    max_tokens=MAX_TOKENS,
                    extra=self.version.request_extra(),
                )
                g.update(
                    output=result.text,
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    cost_usd=cost_usd(
                        self.version.model, result.prompt_tokens, result.completion_tokens
                    ),
                    retry_wait_ms=result.retry_wait_ms,
                    metadata={"served_model": result.model},
                )
            trace.update(output=result.text)
        return Answer(
            question_id or "",
            result.text,
            [h.doc_id for h in hits],
            str(trace.id),
            result.retry_wait_ms,
            result.model,
            result.prompt_tokens,
            result.completion_tokens,
            cost_usd(self.version.model, result.prompt_tokens, result.completion_tokens),
        )
