"""Phase 3 e2e: import a dataset file with the CLI, then score an app version's traces with
the `score` CLI (code scorers; the judge is covered with a mock endpoint in test_judge.py)."""

import json
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from api_helpers import ProjectKey

from evalforge_api.db import get_sessionmaker
from evalforge_api.models import Trace

ANSWERS = {
    "q1": ("1889", ["1889"]),
    "q2": ("It was in Paris.", ["Paris"]),
    "q3": ("Rome", ["Lyon"]),
}


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "evalforge_api.cli", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


async def test_import_then_score_traces(project_key: ProjectKey, tmp_path: Path) -> None:
    data = tmp_path / "ds.jsonl"
    data.write_text(
        "\n".join(
            json.dumps(
                {"input": {"question": k}, "expected_output": gold, "metadata": {"question_id": k}}
            )
            for k, (_, gold) in ANSWERS.items()
        ),
        encoding="utf-8",
    )
    imported = _cli(
        "import-dataset", "--project", project_key.name, "--name", "qa",
        "--file", str(data), "--format", "jsonl",
    )  # fmt: skip
    assert imported.returncode == 0, imported.stderr
    assert "version 1, 3 items" in imported.stdout

    async with get_sessionmaker()() as session, session.begin():
        for k, (out, _) in ANSWERS.items():
            session.add(
                Trace(
                    id=uuid.uuid4(),
                    project_id=project_key.project_id,
                    name="rag_qa",
                    input={"question": k},
                    output=out,
                    metadata_={"app_version": "A", "question_id": k, "model": "openai/gpt-oss-20b"},
                    start_time=datetime.now(UTC),
                    status="ok",
                )
            )
    out = tmp_path / "rows.jsonl"
    scored = _cli(
        "score", "--project", project_key.name, "--dataset", "qa", "--app-version", "A",
        "--scorers", "f1,exact_match,contains", "--out", str(out),
    )  # fmt: skip
    assert scored.returncode == 0, scored.stderr
    report = json.loads(scored.stdout)
    assert report["items"] == 3 and report["app_models"] == ["openai/gpt-oss-20b"]
    # f1: 1, 0.5 ("it was in paris" vs "paris" -> p=1/4, r=1 -> 0.4), 0
    assert report["means"]["exact_match"] == round(1 / 3, 4)
    assert report["means"]["contains"] == round(2 / 3, 4)
    assert report["means"]["f1"] == round((1 + 0.4 + 0) / 3, 4)
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert {r["question_id"] for r in rows} == set(ANSWERS)
