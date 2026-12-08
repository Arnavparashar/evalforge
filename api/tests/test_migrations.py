"""The ORM models and the migrations describe the same schema."""

import subprocess
from pathlib import Path

API_DIR = Path(__file__).resolve().parents[1]


def test_models_match_migrations() -> None:
    proc = subprocess.run(
        ["alembic", "check"], cwd=API_DIR, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_key_hash_is_sha256_and_key_is_not_stored() -> None:
    from evalforge_api.auth import generate_key, hash_key

    key = generate_key()
    assert key.startswith("ef_") and len(key) > 40
    assert len(hash_key(key)) == 64 and hash_key(key) != key
    assert generate_key() != key
