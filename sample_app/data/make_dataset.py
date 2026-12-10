"""Write squad_subset/dataset.jsonl: the 60 questions in Evalforge's dataset item format.

    python sample_app/data/make_dataset.py

Each item: input {"question"}, expected_output [gold answers], metadata {question_id, context_id}.
`question_id` matches the sample app's trace metadata, which is how scoring joins them.
"""

import json
from pathlib import Path

HERE = Path(__file__).parent / "squad_subset"


def main() -> None:
    with open(HERE / "questions.jsonl", encoding="utf-8") as f:
        questions = [json.loads(line) for line in f]
    with open(HERE / "dataset.jsonl", "w", encoding="utf-8", newline="\n") as out:
        for q in questions:
            item = {
                "input": {"question": q["question"]},
                "expected_output": q["answers"],
                "metadata": {"question_id": q["id"], "context_id": q["context_id"]},
            }
            out.write(json.dumps(item, ensure_ascii=False) + "\n")
    print(f"wrote {len(questions)} items to {HERE / 'dataset.jsonl'}")


if __name__ == "__main__":
    main()
