"""Build the committed SQuAD v1.1 subset from the official dev file.

    python -I sample_app/data/build_subset.py path/to/dev-v1.1.json

Deterministic: the same input and seed always give the same subset.
- corpus.jsonl: every paragraph of N_ARTICLES randomly chosen dev articles (the retrieval corpus,
  so BM25 has to find the right paragraph among many from the same topics);
- questions.jsonl: N_QUESTIONS questions drawn evenly from those articles, at most one per
  paragraph, with all reference answers.
"""

import hashlib
import json
import random
import sys
from pathlib import Path

SEED = 20261209
N_ARTICLES = 5
N_QUESTIONS = 60
OUT = Path(__file__).resolve().parent / "squad_subset"
EXPECTED_SHA256 = "95aa6a52d5d6a735563366753ca50492a658031da74f301ac5238b03966972c9"


def main(src: Path) -> None:
    raw = src.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != EXPECTED_SHA256:
        sys.exit(f"unexpected sha256 {digest}; is this the official dev-v1.1.json?")
    articles = json.loads(raw)["data"]
    rng = random.Random(SEED)
    chosen = sorted(rng.sample(range(len(articles)), N_ARTICLES))

    corpus, questions = [], []
    per_article = N_QUESTIONS // N_ARTICLES
    for a in chosen:
        article = articles[a]
        title = article["title"].replace("_", " ")
        candidates = []
        for p, para in enumerate(article["paragraphs"]):
            doc_id = f"{article['title']}#{p}"
            corpus.append({"id": doc_id, "title": title, "text": para["context"]})
            if para["qas"]:
                candidates.append((doc_id, para["qas"]))
        for doc_id, qas in rng.sample(candidates, per_article):
            qa = rng.choice(qas)
            answers = list(dict.fromkeys(ans["text"].strip() for ans in qa["answers"]))
            questions.append(
                {
                    "id": qa["id"],
                    "question": qa["question"].strip(),
                    "answers": answers,
                    "context_id": doc_id,
                    "title": title,
                }
            )

    OUT.mkdir(exist_ok=True)
    for name, rows in (("corpus.jsonl", corpus), ("questions.jsonl", questions)):
        with open(OUT / name, "w", encoding="utf-8", newline="\n") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    titles = sorted({q["title"] for q in questions})
    print(f"{len(questions)} questions, {len(corpus)} corpus paragraphs, articles: {titles}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
