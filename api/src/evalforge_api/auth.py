"""Project-scoped API keys.

Keys look like `ef_<43 url-safe chars>` (256 bits of randomness). Only a SHA-256 digest is
stored: a fast unsalted hash is appropriate because the key is high-entropy (it can't be
brute-forced the way a password can), and it lets us look keys up by an indexed equality.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.db import get_session
from evalforge_api.models import ApiKey, Project

KEY_PREFIX = "ef_"
DISPLAY_PREFIX_LEN = 10


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


@dataclass(frozen=True)
class IssuedKey:
    id: uuid.UUID
    project_id: uuid.UUID
    raw: str  # shown once to the caller, never persisted


async def get_or_create_project(session: AsyncSession, name: str) -> Project:
    project = await session.scalar(select(Project).where(Project.name == name))
    if project is None:
        project = Project(name=name)
        session.add(project)
        await session.flush()
    return project


async def issue_key(session: AsyncSession, project: Project, name: str = "default") -> IssuedKey:
    raw = generate_key()
    key = ApiKey(
        project_id=project.id, name=name, prefix=raw[:DISPLAY_PREFIX_LEN], key_hash=hash_key(raw)
    )
    session.add(key)
    await session.flush()
    return IssuedKey(id=key.id, project_id=project.id, raw=raw)


async def revoke_key(session: AsyncSession, key_id: uuid.UUID) -> bool:
    key = await session.get(ApiKey, key_id)
    if key is None or key.revoked_at is not None:
        return False
    key.revoked_at = datetime.now(UTC)
    return True


_bearer = HTTPBearer(auto_error=False)
_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="missing or invalid API key",
    headers={"WWW-Authenticate": "Bearer"},
)


async def require_project(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Project:
    """FastAPI dependency: resolve the Bearer API key to its project, or 401."""
    if creds is None or not creds.credentials.startswith(KEY_PREFIX):
        raise _UNAUTHORIZED
    project = await session.scalar(
        select(Project)
        .join(ApiKey, ApiKey.project_id == Project.id)
        .where(ApiKey.key_hash == hash_key(creds.credentials), ApiKey.revoked_at.is_(None))
    )
    if project is None:
        raise _UNAUTHORIZED
    return project
