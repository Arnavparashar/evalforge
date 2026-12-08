"""Shared helpers for api tests (kept out of conftest.py so tests can import them)."""

import os
import uuid
from dataclasses import dataclass

API_URL = os.environ.get("API_URL", "http://api:8000")


@dataclass(frozen=True)
class ProjectKey:
    project_id: uuid.UUID
    name: str
    key: str
    key_id: uuid.UUID
