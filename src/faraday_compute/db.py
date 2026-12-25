"""Postgres access with the transaction semantics the stores were written against.

The stores were written for SQLite, so this layer keeps SQLite's observable behavior:
``?`` placeholders, rows readable by index or column name, a write lock held from the
first write (or ``BEGIN IMMEDIATE``) until commit, and a snapshot for ``BEGIN``.
Each workspace lives in its own schema; a connection only ever sees one schema.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import secrets
import threading
import time
import weakref
from contextlib import contextmanager, suppress
from decimal import Decimal
from functools import lru_cache
from importlib import resources
from urllib.parse import urlsplit

import psycopg
import psycopg.sql
from psycopg import pq
from psycopg.adapt import Dumper, Loader
from psycopg_pool import ConnectionPool

Error = DatabaseError = psycopg.Error
OperationalError = DatabaseUnavailable = psycopg.OperationalError
IntegrityError = psycopg.IntegrityError

logger = logging.getLogger(__name__)


class LockBusy(Exception):
    """Another session holds a named lock."""


CONTROL = "control"
HOME_SCHEMA = "home"
RUNTIME_ROLE = "faraday_runtime"
SCHEMA = re.compile(r"control|home|ws_[0-9a-f]{16}|tmp_[0-9a-f]{16}")
_MIGRATION_LOCK = 0x46415241_44415900  # Serializes migrations within one database.
_IDLE_SCRATCH = 2
# Over a remote link each round trip costs tens of milliseconds, so a connection used
# within this many seconds is handed out without a liveness query. Older ones are
# checked, because the server may have closed them (Neon suspends idle computes).
_FRESH_SECONDS = 5.0
_last_used: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_session: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

_BEGIN = re.compile(
    r"\s*BEGIN(?:\s+(DEFERRED|IMMEDIATE|EXCLUSIVE))?(?:\s+TRANSACTION)?\s*;?\s*", re.I
)
_WRITE = re.compile(r"\s*(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP)\b", re.I)
_WITH_WRITE = re.compile(r"\s*WITH\b.*\b(?:INSERT|UPDATE|DELETE)\b", re.I | re.S)
_SELECT_LIST = re.compile(r"\bSELECT\b(.*?)\bFROM\b", re.I | re.S)
_EXPLICIT_ROWID = re.compile(r"(?<![.\w])rowid\b(?!\s+AS\b)", re.I)


def workspace_schema(space: str) -> str:
    """The Postgres schema that holds one workspace's state."""
    if space == "home":
        return HOME_SCHEMA
    if not re.fullmatch(r"ws-[0-9a-f]{16}", space):
        raise ValueError("Invalid workspace identifier")
    return space.replace("-", "_")


class Row:
    """Index and column-name access, like ``sqlite3.Row``."""

    __slots__ = ("_keys", "_values")

    def __init__(self, keys, values):
        self._keys = keys
        self._values = values

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        try:
            return self._values[self._keys[key]]
        except KeyError:
            return self._values[self._keys[key.lower()]]

    def keys(self):
        return list(self._keys)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        if isinstance(other, Row):
            return self._values == other._values and self.keys() == other.keys()
        if isinstance(other, tuple):
            return tuple(self._values) == other
        return NotImplemented

    def __hash__(self):
        return hash(tuple(self._values))

    def __repr__(self):
        return f"Row({dict(zip(self._keys, self._values, strict=False))!r})"


@lru_cache(maxsize=4096)
def _translate(query: str) -> str:
    """Rewrite ``?`` placeholders outside literals and escape ``%`` for psycopg."""
    out, quote = [], None
    for char in query:
        if quote:
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char == "?":
            out.append("%s")
            continue
        out.append("%%" if char == "%" else char)
    return "".join(out)


@lru_cache(maxsize=4096)
def _keeps_rowid(query: str) -> bool:
    # Every table carries a ``rowid`` identity column so that SQLite-era ordering and
    # cursors keep working. ``SELECT *`` must not expose it, as SQLite never did.
    match = _SELECT_LIST.search(query)
    return bool(match and _EXPLICIT_ROWID.search(match[1]))


def _row_factory(query):
    keep = _keeps_rowid(query)

    def factory(cursor):
        description = cursor.description
        if description is None:
            return lambda values: values
        positions, keys, seen_rowid = [], {}, False
        for index, column in enumerate(description):
            name = column.name
            if name == "rowid":
                if not keep or seen_rowid:
                    continue
                seen_rowid = True
            keys.setdefault(name, len(positions))
            positions.append(index)
        if len(positions) == len(description):
            return lambda values: Row(keys, values)
        return lambda values: Row(keys, tuple(values[i] for i in positions))

    return factory


class _IntBoolLoader(Loader):
    def load(self, data):
        return 1 if bytes(data) == b"t" else 0


class _BoolDumper(Dumper):
    oid = psycopg.adapters.types["int8"].oid

    def dump(self, obj):
        return b"1" if obj else b"0"


class _NumberLoader(Loader):
    # SUM over BIGINT yields NUMERIC. SQLite returned Python integers for integral totals.
    def load(self, data):
        value = Decimal(bytes(data).decode())
        return int(value) if value == value.to_integral_value() else float(value)


def _configure(conn):
    conn.adapters.register_dumper(bool, _BoolDumper)
    conn.adapters.register_loader("bool", _IntBoolLoader)
    conn.adapters.register_loader("numeric", _NumberLoader)


def _check(conn):
    if time.monotonic() - _last_used.get(conn, 0.0) > _FRESH_SECONDS:
        ConnectionPool.check_connection(conn)


def _returned(conn):
    _last_used[conn] = time.monotonic()


def _lock_query(schema):
    return psycopg.sql.SQL("SELECT pg_advisory_xact_lock(hashtextextended({}, 0))").format(
        psycopg.sql.Literal("faraday:" + schema)
    )


class Connection:
    """One checked-out connection bound to a single schema."""

    def __init__(self, raw, schema, *, read_only=False):
        self.raw = raw
        self.schema = schema
        self.read_only = read_only
        self._transaction = False
        self._locked = False

    def _begin(self, isolation):
        if self._transaction:
            raise OperationalError("cannot start a transaction within a transaction")
        mode = " READ ONLY" if self.read_only else ""
        self.raw.execute(f"BEGIN ISOLATION LEVEL {isolation}{mode}")
        self._transaction = True

    def _lock(self):
        if not self._locked:
            self.raw.execute(_lock_query(self.schema))
            self._locked = True

    def _begin_locked(self):
        if self._transaction:
            raise OperationalError("cannot start a transaction within a transaction")
        # One round trip: without parameters, both statements go in a single simple query.
        self.raw.execute(
            psycopg.sql.SQL("BEGIN ISOLATION LEVEL READ COMMITTED; {}").format(
                _lock_query(self.schema)
            )
        )
        self._transaction = self._locked = True

    def _prepare_write(self):
        if self.read_only:
            raise OperationalError("cannot write through a read-only connection")
        if not self._transaction:
            self._begin_locked()
        self._lock()

    def execute(self, query, params=None):
        begin = _BEGIN.fullmatch(query)
        if begin:
            mode = (begin[1] or "DEFERRED").upper()
            if mode == "DEFERRED" or self.read_only:
                self._begin("REPEATABLE READ")
            else:
                self._begin_locked()
            return self.raw.cursor()
        if _WRITE.match(query) or _WITH_WRITE.match(query):
            self._prepare_write()
        cursor = self.raw.cursor(row_factory=_row_factory(query))
        if params is None:
            cursor.execute(query)
        else:
            cursor.execute(_translate(query), tuple(params))
        return cursor

    def executemany(self, query, seq):
        self._prepare_write()
        cursor = self.raw.cursor(row_factory=_row_factory(query))
        cursor.executemany(_translate(query), [tuple(p) for p in seq])
        return cursor

    def executescript(self, script):
        self._prepare_write()
        self.raw.execute(script)

    def commit(self):
        if self._transaction:
            self._transaction = self._locked = False
            self.raw.execute("COMMIT")

    def rollback(self):
        if self._transaction:
            self._transaction = self._locked = False
            self.raw.execute("ROLLBACK")

    def iterdump(self):
        """Every row of this schema as text, for checks that secrets never reach storage."""
        tables = self.raw.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name",
            (self.schema,),
        ).fetchall()
        for (table,) in tables:
            yield f"-- {table}"
            identifier = psycopg.sql.Identifier(self.schema, table)
            for row in self.raw.execute(psycopg.sql.SQL("SELECT * FROM {}").format(identifier)):
                yield repr(tuple(row))

    @property
    def in_transaction(self):
        return self._transaction


def _check_url(url):
    if not url:
        raise RuntimeError("Set FARADAY_DATABASE_URL to a Postgres connection string")
    parts = urlsplit(url)
    if parts.scheme not in {"postgres", "postgresql"}:
        raise RuntimeError("FARADAY_DATABASE_URL must be a postgres:// connection string")
    if parts.hostname and "-pooler." in parts.hostname:
        # Transaction pooling does not keep a connection's search_path between
        # statements, which would let a query run against another workspace's schema.
        raise RuntimeError("Use Neon's direct endpoint, not the -pooler endpoint")


class Database:
    def __init__(self, url):
        _check_url(url)
        self.url = url
        self._locks = None
        self._lock_guard = threading.Lock()
        self._closed = False
        self._idle = []
        self.pool = ConnectionPool(
            url,
            min_size=1,
            max_size=int(os.getenv("FARADAY_DATABASE_POOL_SIZE", "10")),
            max_idle=60,
            kwargs={"autocommit": True, "prepare_threshold": None},
            configure=_configure,
            check=_check,
            reset=_returned,
            name="faraday",
            open=True,
        )
        try:
            check_schema(self)
        except BaseException:
            self.pool.close()
            raise

    @contextmanager
    def connect(self, schema, *, timeout=10, read_only=False):
        if not SCHEMA.fullmatch(schema):
            raise ValueError("Invalid database schema")
        with self.pool.connection() as raw:
            settings = (schema, f"{max(1, int(timeout * 1000))}ms", "on" if read_only else "off")
            # Session settings survive on the pooled connection; only a change needs a query.
            if _session.get(raw) != settings:
                raw.execute(
                    "SELECT set_config('search_path', %s, false), "
                    "set_config('lock_timeout', %s, false), "
                    "set_config('default_transaction_read_only', %s, false)",
                    settings,
                )
                _session[raw] = settings
            db = Connection(raw, schema, read_only=read_only)
            try:
                yield db
            except BaseException:
                if raw.info.transaction_status != pq.TransactionStatus.UNKNOWN:
                    db.rollback()
                raise
            else:
                db.commit()

    def _lock_pool(self):
        with self._lock_guard:
            if self._locks is None:
                self._locks = ConnectionPool(
                    self.url,
                    min_size=0,
                    max_size=int(os.getenv("FARADAY_DATABASE_LOCK_POOL_SIZE", "32")),
                    max_idle=60,
                    kwargs={"autocommit": True, "prepare_threshold": None},
                    check=_check,
                    reset=_returned,
                    name="faraday-locks",
                    open=True,
                )
            return self._locks

    @contextmanager
    def session_lock(self, schema, name, *, timeout=5):
        """Hold a named lock across transactions and processes, for a runner's lifetime.

        Raises ``LockBusy`` at once when another session holds it. Losing the
        connection releases the lock, as a dead process released its file lock.
        """
        if not SCHEMA.fullmatch(schema):
            raise ValueError("Invalid database schema")
        key = f"faraday:{schema}:{name}"
        with self._lock_pool().connection(timeout=timeout) as raw:
            held = raw.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (key,)
            ).fetchone()[0]
            if not held:
                raise LockBusy(name)
            try:
                yield
            finally:
                try:
                    raw.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))
                except psycopg.Error:
                    pass  # A broken session has already released the lock.

    def provision_scratch(self):
        name = "tmp_" + secrets.token_hex(8)
        with self.pool.connection() as raw:
            raw.execute("SELECT control.provision_workspace(%s)", (name,))
        return name

    def _drop_scratch(self, name):
        with self.pool.connection() as raw:
            raw.execute("SELECT control.drop_scratch(%s)", (name,))

    # Provisioning runs every workspace migration: tens of milliseconds idle and several
    # hundred under load, for each dataset check. Emptying a used schema takes a few
    # milliseconds, so used schemas are emptied and kept for the next check.
    def take_scratch(self):
        with self._lock_guard:
            if self._idle:
                return self._idle.pop()
        return self.provision_scratch()

    def release_scratch(self, name):
        try:
            with self.pool.connection() as raw:
                raw.execute("SELECT control.reset_scratch(%s)", (name,))
        except BaseException:
            with suppress(psycopg.Error):
                self._drop_scratch(name)
            raise
        with self._lock_guard:
            if not self._closed and len(self._idle) < _IDLE_SCRATCH:
                self._idle.append(name)
                return
        self._drop_scratch(name)

    def close(self):
        with self._lock_guard:
            self._closed = True
            locks, self._locks = self._locks, None
            idle, self._idle = self._idle, []
        for name in idle:
            try:
                self._drop_scratch(name)
            except psycopg.Error:
                logger.warning("Could not drop idle scratch schema %s", name)
        if locks is not None:
            locks.close()
        self.pool.close()


def create_scratch(url):
    """Provision a private, empty workspace schema and return its name."""
    return database(url).provision_scratch()


@contextmanager
def scratch_schema(url):
    """A private, empty workspace schema, emptied for reuse or dropped afterwards."""
    db = database(url)
    name = db.take_scratch()
    try:
        yield name
    finally:
        db.release_scratch(name)


def child_environment(settings) -> dict[str, str]:
    """What a worker subprocess needs to open the same workspace state."""
    environment = {
        "FARADAY_DATABASE_URL": settings.database_url,
        "FARADAY_DATABASE_URL_FILE": "",
        "FARADAY_DATABASE_SCHEMA": settings.database_schema,
    }
    # With sslrootcert=system, libpq reads the operator's mounted CA bundle
    # via OpenSSL. Preserve that trust path across the worker's clean env.
    if cert_file := os.environ.get("SSL_CERT_FILE"):
        environment["SSL_CERT_FILE"] = cert_file
    return environment


_databases: dict[str, Database] = {}
_databases_lock = threading.Lock()


def database(url) -> Database:
    with _databases_lock:
        found = _databases.get(url)
        if found is None:
            found = _databases[url] = Database(url)
        return found


def close_database(url):
    with _databases_lock:
        found = _databases.pop(url, None)
    if found:
        found.close()


@atexit.register
def close_all():
    with _databases_lock:
        found = list(_databases.values())
        _databases.clear()
    for item in found:
        item.close()


# Migrations ------------------------------------------------------------------------


def _migrations(kind):
    folder = resources.files("faraday_compute") / "migrations" / kind
    files = sorted(f for f in folder.iterdir() if f.name.endswith(".sql"))
    return [(f.name.removesuffix(".sql"), f.read_text()) for f in files]


def latest_control_version():
    return _migrations(CONTROL)[-1][0]


REVIEW_CLEANUP_ERROR = "Reply review cleanup check failed. Check tables, triggers and grants."


def review_cleanup_ready(conn) -> bool:
    """Check the installed hooks once per operator pool, independent of the version ledger."""
    # The two trigger functions run as the writer. A restored function bound to
    # a different search path could erase a different workspace's decisions.
    return conn.execute("""
        WITH live(schema_name) AS (
            SELECT 'home' UNION SELECT replace(id, '-', '_') FROM control.workspaces
        ), required(hook, handler, reviews) AS (
            VALUES
              ('remove_ineligible_reply_reviews', 'remove_reply_reviews',
               'environment_reply_reviews'),
              ('remove_ineligible_prompt_reviews', 'remove_prompt_reviews',
               'prompt_reply_reviews')
        )
        SELECT NOT EXISTS (
            SELECT FROM live l CROSS JOIN required r
            WHERE NOT EXISTS (
                SELECT FROM pg_namespace n
                JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = 'traces'
                JOIN pg_trigger t ON t.tgrelid = c.oid
                JOIN pg_proc f ON f.oid = t.tgfoid AND f.pronamespace = n.oid
                JOIN pg_class v ON v.relnamespace = n.oid AND v.relname = r.reviews
                WHERE n.nspname = l.schema_name AND t.tgname = r.hook AND f.proname = r.handler
                  AND t.tgenabled IN ('O', 'A') AND t.tgtype = 17  -- AFTER UPDATE FOR EACH ROW
                  AND ('search_path=' || n.nspname || ', pg_catalog') = ANY(f.proconfig)
                  AND has_table_privilege(v.oid, 'SELECT') AND has_table_privilege(v.oid, 'DELETE')
                  AND EXISTS (
                      SELECT FROM pg_attribute a WHERE a.attrelid = v.oid
                        AND a.attname = 'criteria' AND a.atttypid = 'jsonb'::regtype
                        AND NOT a.attisdropped
                  )
                  AND (cardinality(t.tgattr) = 0 OR 2 = (
                      SELECT count(*) FROM pg_attribute a
                      WHERE a.attrelid = c.oid AND a.attnum = ANY(t.tgattr)
                        AND a.attname IN ('status', 'redactions')
                  ))
            )
        )
    """).fetchone()[0]


def check_schema(db: Database):
    with db.pool.connection() as raw:
        found = raw.execute(
            "SELECT to_regclass('control.schema_migrations') IS NOT NULL "
            "AND to_regclass('control.workspaces') IS NOT NULL "
            "AND to_regclass('control.workspace_schema_versions') IS NOT NULL"
        ).fetchone()[0]
        current = (
            raw.execute("SELECT max(version) FROM control.schema_migrations").fetchone()[0]
            if found
            else None
        )
        if current == latest_control_version():
            # A release can add workspace SQL without changing the control version.
            # Include home even before the first login, and ignore disposable scratch schemas.
            required = [version for version, _ in _migrations("workspace")]
            pending = raw.execute(
                """
                WITH live(schema_name) AS (
                    SELECT 'home' UNION SELECT replace(id, '-', '_') FROM control.workspaces
                )
                SELECT 1 FROM live
                LEFT JOIN control.workspace_schema_versions USING (schema_name)
                GROUP BY schema_name
                HAVING NOT (array_agg(version) @> %s::text[])
                LIMIT 1
                """,
                (required,),
            ).fetchone()
            if pending is None:
                if not review_cleanup_ready(raw):
                    raise RuntimeError(REVIEW_CLEANUP_ERROR)
                return
    raise RuntimeError("The database schema is not up to date. Run `faraday db migrate` first.")


def _ensure_runtime_role(conn):
    """A simultaneous CREATE in another database can lose the role race."""
    if conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (RUNTIME_ROLE,)).fetchone():
        return
    try:
        # The outer migration must remain usable after a concurrent CREATE.
        with conn.transaction():
            conn.execute(f"CREATE ROLE {RUNTIME_ROLE} NOLOGIN")
    except (psycopg.errors.DuplicateObject, psycopg.errors.UniqueViolation) as exc:
        # Roles span the cluster. Another database can win the name between
        # our lookup and CREATE, or during the catalog's unique index insert.
        if (
            isinstance(exc, psycopg.errors.UniqueViolation)
            and exc.diag.constraint_name != "pg_authid_rolname_index"
        ):
            raise
        if not conn.execute(
            "SELECT 1 FROM pg_roles WHERE rolname=%s AND NOT "
            "(rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole "
            "OR rolreplication OR rolbypassrls)",
            (RUNTIME_ROLE,),
        ).fetchone():
            raise


def migrate(url, *, runtime_login=None, rehearse=False):
    """Upgrade the installation atomically, or run the same steps and roll back."""
    _check_url(url)
    applied = []
    with psycopg.connect(url, autocommit=True, prepare_threshold=None) as conn:
        # The first workspace migration relies on this built-in. Check before
        # committing any control changes or creating roles on an older server.
        if not conn.execute(
            "SELECT to_regprocedure('pg_catalog.pg_input_is_valid(text,text)') IS NOT NULL"
        ).fetchone()[0]:
            raise ValueError("Studio requires pg_input_is_valid. Use PostgreSQL 17 or newer.")
        # The workspace SQL catalog is also used by the runtime to create
        # workspaces. Publish it only after every existing schema is upgraded.
        with conn.transaction(force_rollback=rehearse):
            conn.execute("SET LOCAL lock_timeout = '10s'")
            if rehearse:
                locked = conn.execute(
                    "SELECT pg_try_advisory_xact_lock(%s)", (_MIGRATION_LOCK,)
                ).fetchone()
                if not locked[0]:
                    raise ValueError("Another migration is running. Rehearse after it finishes.")
            else:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
            conn.execute("CREATE SCHEMA IF NOT EXISTS control")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS control.schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            done = {r[0] for r in conn.execute("SELECT version FROM control.schema_migrations")}
            control = _migrations(CONTROL)
            if done.difference(version for version, _ in control):
                raise ValueError("The database contains control migrations outside this release")
            for version, body in control:
                if version in done:
                    continue
                with conn.transaction():
                    conn.execute("SET LOCAL search_path TO control")
                    conn.execute(body)
                    conn.execute(
                        "INSERT INTO control.schema_migrations(version) VALUES (%s)", (version,)
                    )
                applied.append(f"control/{version}")
            conn.execute("SET LOCAL search_path TO pg_catalog")
            # Finish any concurrent registration before enumerating schemas.
            # New registrations must see the new catalog or the original one.
            conn.execute("LOCK TABLE control.workspaces IN SHARE MODE")
            workspace = _migrations("workspace")
            stored = dict(conn.execute("SELECT version, body FROM control.workspace_migrations"))
            required = {version for version, _ in workspace}
            if stored.keys() - required:
                raise ValueError("The database contains workspace migrations outside this release")
            for version, body in workspace:
                if version not in stored:
                    conn.execute(
                        "INSERT INTO control.workspace_migrations(version, body) VALUES (%s,%s)",
                        (version, body),
                    )
                elif stored[version] != body:
                    raise RuntimeError(f"Released workspace migration {version} was edited")
            _ensure_runtime_role(conn)
            conn.execute(f"GRANT USAGE ON SCHEMA control TO {RUNTIME_ROLE}")
            conn.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON control.workspaces, "
                "control.workspace_members, control.workspace_events, control.billing_contacts, "
                "control.billing_accounts, control.billing_event_receipts, control.budget_emails "
                f"TO {RUNTIME_ROLE}"
            )
            conn.execute(
                f"GRANT SELECT ON control.schema_migrations, control.workspace_schema_versions "
                f"TO {RUNTIME_ROLE}"
            )
            conn.execute(
                f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA control TO {RUNTIME_ROLE}"
            )
            conn.execute(
                "GRANT EXECUTE ON FUNCTION control.provision_workspace(text), "
                f"control.drop_scratch(text), control.reset_scratch(text) TO {RUNTIME_ROLE}"
            )
            # Share creation, cumulative limits and access history are committed
            # with admission in the owner's transaction.
            conn.execute(
                f"GRANT SELECT, INSERT ON control.checkpoint_shares, "
                f"control.checkpoint_share_events TO {RUNTIME_ROLE}"
            )
            conn.execute(
                "GRANT UPDATE(committed_micro, revoked_at) ON control.checkpoint_shares "
                f"TO {RUNTIME_ROLE}"
            )
            if runtime_login:
                if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", runtime_login):
                    raise ValueError("Runtime role must be a plain lowercase Postgres role name")
                conn.execute(f"GRANT {RUNTIME_ROLE} TO {runtime_login}")
            spaces = [HOME_SCHEMA] + [
                workspace_schema(r[0])
                for r in conn.execute(
                    "SELECT id FROM control.workspaces WHERE id <> 'home' ORDER BY id"
                )
            ]
            for schema in spaces:
                before = conn.execute(
                    "SELECT count(*) FROM control.workspace_schema_versions WHERE schema_name=%s",
                    (schema,),
                ).fetchone()[0]
                conn.execute("SELECT control.provision_workspace(%s)", (schema,))
                actual = {
                    version
                    for (version,) in conn.execute(
                        "SELECT version FROM control.workspace_schema_versions "
                        "WHERE schema_name=%s",
                        (schema,),
                    )
                }
                if actual != required:
                    raise ValueError("Incomplete workspace migration. Check the migration ledger.")
                if len(actual) != before:
                    applied.append(f"{schema}: {len(actual) - before} migration(s)")
    return applied
