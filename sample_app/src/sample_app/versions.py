"""The three versions under test. Each differs from A in exactly one variable.

- A: baseline. Grounded, extractive prompt on the small model.
- B: A with the grounding and answer-format instructions removed (same model).
- C: A on a cheaper, weaker model (same prompt).

Retrieval (BM25, top-k) and sampling (temperature 0) are identical across all versions.
"""

import hashlib
import os
from dataclasses import dataclass, field
from typing import Any

GROUNDED_SYSTEM = (
    "You answer questions using only the numbered context passages provided.\n"
    "Rules:\n"
    "- Use only information stated in the context; never use outside knowledge.\n"
    "- Reply with the shortest span copied verbatim from the context that answers the "
    "question. No full sentences, no explanation, no citations.\n"
    "- If the context does not contain the answer, reply exactly: unanswerable"
)
# Version B: the grounding rules and the answer-format rules are gone.
UNGROUNDED_SYSTEM = "You are a helpful assistant."

USER_TEMPLATE = "Context:\n{context}\n\nQuestion: {question}\nAnswer:"

SMALL_MODEL = os.environ.get("SAMPLE_APP_MODEL_SMALL", "openai/gpt-oss-20b")
WEAK_MODEL = os.environ.get("SAMPLE_APP_MODEL_WEAK", "allam-2-7b")

# Per-model request settings: needed to run each model sensibly, not a tuning knob.
# gpt-oss is a reasoning model: low effort keeps cost down and leaves room for the answer.
MODEL_EXTRA: dict[str, dict[str, Any]] = {
    "openai/gpt-oss-20b": {"reasoning_effort": "low"},
    "openai/gpt-oss-120b": {"reasoning_effort": "low"},
}

TEMPERATURE = 0.0
MAX_TOKENS = 1024
TOP_K = 3
SEED = 0


@dataclass(frozen=True)
class AppVersion:
    name: str
    model: str
    system_prompt: str
    user_template: str = USER_TEMPLATE
    description: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def prompt_template_hash(self) -> str:
        """Stable 12-char fingerprint of the full prompt template (system + user)."""
        material = f"{self.system_prompt}\n---\n{self.user_template}".encode()
        return hashlib.sha256(material).hexdigest()[:12]

    def request_extra(self) -> dict[str, Any]:
        return {"seed": SEED, **MODEL_EXTRA.get(self.model, {}), **self.extra}


# The version this commit ships. CI's eval gate (`make gate`) scores it against the baseline
# version and blocks the merge if quality drops.
RELEASE_VERSION = "B"

VERSIONS: dict[str, AppVersion] = {
    "A": AppVersion("A", SMALL_MODEL, GROUNDED_SYSTEM, description="good baseline prompt"),
    "B": AppVersion("B", SMALL_MODEL, UNGROUNDED_SYSTEM, description="grounding removed"),
    "C": AppVersion("C", WEAK_MODEL, GROUNDED_SYSTEM, description="cheaper, weaker model"),
}


def get_version(name: str | None = None) -> AppVersion:
    """Select by argument, else the SAMPLE_APP_VERSION env var, else the release version."""
    key = (name or os.environ.get("SAMPLE_APP_VERSION") or RELEASE_VERSION).strip().upper()
    if key not in VERSIONS:
        raise ValueError(f"unknown version {key!r}; choose one of {sorted(VERSIONS)}")
    return VERSIONS[key]
