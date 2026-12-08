import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from api_helpers import API_URL, ProjectKey
from sqlalchemy import delete

from evalforge_api.auth import get_or_create_project, issue_key
from evalforge_api.db import get_sessionmaker
from evalforge_api.models import Project


@pytest.fixture
async def project_key() -> AsyncIterator[ProjectKey]:
    """A fresh project with one active key; deleted (with its data) afterwards."""
    name = f"test-{uuid.uuid4().hex[:12]}"
    async with get_sessionmaker()() as session, session.begin():
        project = await get_or_create_project(session, name)
        issued = await issue_key(session, project)
    yield ProjectKey(project.id, name, issued.raw, issued.id)
    async with get_sessionmaker()() as session, session.begin():
        await session.execute(delete(Project).where(Project.id == project.id))


@pytest.fixture
async def api() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=API_URL, timeout=10) as client:
        yield client
