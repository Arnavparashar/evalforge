"""Admin CLI: `python -m evalforge_api.cli <command>`.

Key management is deliberately CLI-only (run inside the api container): there is no user
auth yet, so exposing key creation over HTTP would let anyone mint keys.
"""

import argparse
import asyncio
import sys
import uuid

from sqlalchemy import select

from evalforge_api.auth import get_or_create_project, issue_key, revoke_key
from evalforge_api.db import get_engine, get_sessionmaker
from evalforge_api.models import ApiKey, Project


async def _create_key(project_name: str, key_name: str) -> int:
    async with get_sessionmaker()() as session, session.begin():
        project = await get_or_create_project(session, project_name)
        issued = await issue_key(session, project, key_name)
    print(f"project:    {project_name} ({issued.project_id})")
    print(f"key id:     {issued.id}")
    print("api key (shown once, store it now):")
    print(issued.raw)
    return 0


async def _list_keys(project_name: str) -> int:
    async with get_sessionmaker()() as session:
        rows = await session.execute(
            select(ApiKey)
            .join(Project, Project.id == ApiKey.project_id)
            .where(Project.name == project_name)
            .order_by(ApiKey.created_at)
        )
        for (key,) in rows:
            state = f"revoked {key.revoked_at:%Y-%m-%d}" if key.revoked_at else "active"
            print(f"{key.id}  {key.prefix}…  {key.name:<20} {state}")
    return 0


async def _revoke(key_id: str) -> int:
    async with get_sessionmaker()() as session, session.begin():
        ok = await revoke_key(session, uuid.UUID(key_id))
    print("revoked" if ok else "no active key with that id")
    return 0 if ok else 1


async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="evalforge-admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("create-key", help="create a project if needed and issue an API key")
    p.add_argument("--project", required=True)
    p.add_argument("--name", default="default")
    p = sub.add_parser("list-keys")
    p.add_argument("--project", required=True)
    p = sub.add_parser("revoke-key")
    p.add_argument("key_id")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "create-key":
            return await _create_key(args.project, args.name)
        if args.cmd == "list-keys":
            return await _list_keys(args.project)
        return await _revoke(args.key_id)
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
