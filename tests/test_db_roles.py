"""Exercise a migration losing the race to create the cluster-wide runtime role."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier

import psycopg
import pytest
from psycopg import sql

from faraday_compute import db


@pytest.fixture
def isolated_role(database_url, monkeypatch):
    db.database(database_url)
    role = "faraday_test_" + secrets.token_hex(8)
    monkeypatch.setattr(db, "RUNTIME_ROLE", role)
    with psycopg.connect(database_url, autocommit=True) as owner:
        try:
            yield owner, role
        finally:
            owner.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("atomic", [False, True])
def test_parallel_role_creation_on_fresh_cluster(database_url, isolated_role, atomic):
    owner, role = isolated_role
    # Each process has its own database's migration lock. Make both lookups
    # miss before either tries the real CREATE against the shared catalog.
    barrier = Barrier(2, timeout=15)

    class Concurrent(psycopg.Connection):
        def execute(self, query, *args, **kwargs):
            if query.startswith("CREATE ROLE "):
                barrier.wait()
            return super().execute(query, *args, **kwargs)

    def start():
        with Concurrent.connect(database_url, autocommit=True) as conn:
            with conn.transaction() if atomic else nullcontext():
                db._ensure_runtime_role(conn)
                db._ensure_runtime_role(conn)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(start), pool.submit(start)
        first.result(timeout=30)
        second.result(timeout=30)
    roles = owner.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname=%s", (role,))
    assert roles.fetchall() == [(False,)]


@pytest.mark.parametrize(
    "conflict", ["duplicate", "unrelated", "missing", "permission", "login", "createdb"]
)
def test_only_a_concurrent_group_can_resolve_a_conflict(database_url, isolated_role, conflict):
    owner, role = isolated_role

    class AfterLookup(psycopg.Connection):
        def execute(self, query, *args, **kwargs):
            if query.startswith("CREATE ROLE "):
                if conflict == "missing":
                    raise psycopg.errors.DuplicateObject()
                # Test the LOGIN flag without enabling connections to the test role.
                attributes = {
                    "login": sql.SQL("LOGIN CONNECTION LIMIT 0 PASSWORD NULL"),
                    "createdb": sql.SQL("NOLOGIN CREATEDB"),
                }.get(conflict, sql.SQL("NOLOGIN"))
                owner.execute(sql.SQL("CREATE ROLE {} {}").format(sql.Identifier(role), attributes))
                if conflict == "unrelated":
                    raise psycopg.errors.UniqueViolation()
                if conflict == "permission":
                    raise psycopg.errors.InsufficientPrivilege()
            return super().execute(query, *args, **kwargs)

    with AfterLookup.connect(database_url, autocommit=True) as conn:
        if conflict == "duplicate":
            db._ensure_runtime_role(conn)
        else:
            with pytest.raises(
                {
                    "missing": psycopg.errors.DuplicateObject,
                    "login": psycopg.errors.DuplicateObject,
                    "createdb": psycopg.errors.DuplicateObject,
                    "unrelated": psycopg.errors.UniqueViolation,
                    "permission": psycopg.errors.InsufficientPrivilege,
                }[conflict]
            ):
                db._ensure_runtime_role(conn)
