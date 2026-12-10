"""The committed gate recordings must cover every version CI might gate, with no network.

If a prompt, the retriever or a model changes, these fail fast with the re-record hint,
before the gate itself runs.
"""

import json

import pytest

from evalforge_api.scoring.judge import RUBRICS, cache_key
from evalforge_api.settings import get_settings
from evalforge_worker.targets import RECORDINGS_FILE
from sample_app.app import DATA_DIR, RagApp
from sample_app.recording import ReplayProvider
from sample_app.versions import RELEASE_VERSION, VERSIONS

ITEMS = [
    json.loads(line)
    for line in (DATA_DIR / "dataset.jsonl").read_text(encoding="utf-8").splitlines()
    if line.strip()
]
VERDICTS = {
    json.loads(line)["key"]
    for line in (DATA_DIR / "judge_verdicts.jsonl").read_text(encoding="utf-8").splitlines()
    if line.strip()
}


def test_release_version_is_a_known_version() -> None:
    assert RELEASE_VERSION in VERSIONS


@pytest.mark.parametrize("version", sorted(VERSIONS))
def test_recordings_and_verdicts_cover_every_item(version: str) -> None:
    app = RagApp(VERSIONS[version], ReplayProvider(DATA_DIR / RECORDINGS_FILE))
    judge_model = get_settings().judge_model
    for item in ITEMS:
        answer = app.answer(item["input"]["question"])  # raises RecordingMissing if stale
        key = cache_key(
            RUBRICS["correctness"], item["input"], answer.text, item["expected_output"], judge_model
        )
        assert key in VERDICTS, f"{version}: no recorded verdict for {item['input']['question']!r}"
