import ipaddress
import os
import queue
import socket
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
import yaml

from faraday_compute import db as database_module
from faraday_compute.config import Settings
from faraday_compute.models import spec_adapter
from faraday_compute.service import Service

ROOT = Path(__file__).resolve().parents[1]


def _pinned(url):
    """Resolve the server once, so tests that fake DNS cannot redirect harness connections."""
    parts = urlsplit(url)
    host = parts.hostname
    if not host or "hostaddr=" in parts.query:
        return url
    try:
        ipaddress.ip_address(host)
        return url
    except ValueError:
        pass
    address = socket.getaddrinfo(host, parts.port or 5432, type=socket.SOCK_STREAM)[0][4][0]
    # libpq still uses the host name for TLS verification and SNI.
    query = "&".join(filter(None, [parts.query, "hostaddr=" + address]))
    return urlunsplit(parts._replace(query=query))


ADMIN_URL = _pinned(os.getenv("FARADAY_TEST_DATABASE_URL", "").strip())
# Background jobs outlive the test that queued them. A later test may mock
# psycopg.connect for the application while a database is being copied or dropped.
_admin_connect = psycopg.connect
_PREFIX = f"faraday_test_{os.getpid()}_"
_TEMPLATE = _PREFIX + "template"
_pending: set[str] = set()
_created: set[str] = set()


def _url_for(name):
    return urlunsplit(urlsplit(ADMIN_URL)._replace(path="/" + name))


def _admin(sql):
    with _admin_connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(sql)


class _Databases:
    """Copies of the migrated template, made and dropped off the test's critical path.

    Copying a database forces a checkpoint (~100 ms), so a background thread keeps a few
    spares ready and another drops used ones; a test only pays for a rename.
    """

    def __init__(self):
        self.ready: queue.Queue[str] = queue.Queue(maxsize=4)
        self.dropping: queue.Queue[str | None] = queue.Queue()
        self.started = False
        self.stop = threading.Event()
        self.errors: list[str] = []
        self.failure: Exception | None = None

    def _start(self):
        _admin(f"DROP DATABASE IF EXISTS {_TEMPLATE} WITH (FORCE)")
        _admin(f"CREATE DATABASE {_TEMPLATE}")
        database_module.migrate(_url_for(_TEMPLATE))
        # Neon's TimescaleDB scheduler reconnects to every database that allows
        # connections, as a superuser we cannot terminate, and under load it can hold the
        # template past every retry. Copying a template needs no connection to it.
        _admin(f"ALTER DATABASE {_TEMPLATE} ALLOW_CONNECTIONS false")
        self.maker = threading.Thread(target=self._make, daemon=True)
        self.maker.start()
        threading.Thread(target=self._drop, daemon=True).start()
        self.started = True

    def _make(self):
        try:
            while not self.stop.is_set():
                name = _PREFIX + "spare_" + uuid.uuid4().hex[:12]
                self._copy_template(name)
                while not self.stop.is_set():
                    try:
                        self.ready.put(name, timeout=0.2)
                        break
                    except queue.Full:
                        continue
                else:
                    self.dropping.put(name)
        except Exception as exc:  # Surfaced by take(); a silent death would hang every test.
            self.failure = exc

    def _copy_template(self, name):
        # Through a proxy (Neon), a closed session can outlive its client for a few
        # seconds and block copying the template it used, and remote connections can
        # drop briefly.
        for attempt in range(60):
            try:
                _admin(f"CREATE DATABASE {name} TEMPLATE {_TEMPLATE} STRATEGY FILE_COPY")
                return
            except (psycopg.errors.ObjectInUse, psycopg.OperationalError):
                if attempt == 59 or self.stop.is_set():
                    raise
                time.sleep(0.5)

    def _drop(self):
        while (name := self.dropping.get()) is not None:
            try:
                _admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
            except psycopg.Error as exc:
                # Recorded instead of raised: a dead thread would hang the session's end.
                self.errors.append(f"{name}: {exc}")
            finally:
                self.dropping.task_done()
        self.dropping.task_done()

    def take(self, name):
        if not self.started:
            self._start()
        while True:
            try:
                spare = self.ready.get(timeout=1)
                break
            except queue.Empty:
                if self.failure is not None:
                    raise RuntimeError("Could not copy the test database template") from (
                        self.failure
                    )
        _admin(f"ALTER DATABASE {spare} RENAME TO {name}")

    def release(self, name):
        self.dropping.put(name)

    def close(self):
        if not self.started:
            return
        self.stop.set()
        # A spare still being created is queued for dropping; that must precede the sentinel.
        self.maker.join()
        while True:
            try:
                self.dropping.put(self.ready.get_nowait())
            except queue.Empty:
                break
        self.dropping.put(None)
        self.dropping.join()
        with _admin_connect(ADMIN_URL, autocommit=True) as conn:
            leftovers = conn.execute(
                "SELECT datname FROM pg_database WHERE datname LIKE %s", (_PREFIX + "%",)
            ).fetchall()
            for (name,) in leftovers:
                conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        if self.errors:
            print("Test databases that failed to drop at first:", *self.errors, sep="\n")


_databases = _Databases()


def _ensure_database(url):
    name = urlsplit(url).path.lstrip("/")
    if name not in _pending or name in _created:
        return
    _databases.take(name)
    _created.add(name)


_original_init = database_module.Database.__init__


def _lazy_init(self, url):
    _ensure_database(url)
    _original_init(self, url)


database_module.Database.__init__ = _lazy_init


def _release(name):
    database_module.close_database(_url_for(name))
    _pending.discard(name)
    if name in _created:
        _created.discard(name)
        _databases.release(name)


def _reserve():
    name = _PREFIX + uuid.uuid4().hex[:16]
    _pending.add(name)
    return name


@pytest.fixture(autouse=True)
def database_url(monkeypatch):
    """A private Postgres database per test, created on first use from a migrated template."""
    name = _reserve()
    url = _url_for(name)
    monkeypatch.setenv("FARADAY_DATABASE_URL", url)
    yield url
    _release(name)


@pytest.fixture
def another_database():
    """URLs of further empty databases, for tests that run separate installations."""
    names = []

    def make():
        names.append(_reserve())
        return _url_for(names[-1])

    yield make
    for name in names:
        _release(name)


def pytest_configure(config):
    if not ADMIN_URL:
        raise pytest.UsageError(
            "Set FARADAY_TEST_DATABASE_URL to a Postgres connection that may create "
            "databases, e.g. postgresql://postgres@127.0.0.1:5432/postgres"
        )


def pytest_sessionfinish(session, exitstatus):
    database_module.close_all()
    _databases.close()


@pytest.fixture
def evaluation():
    return spec_adapter.validate_python(
        yaml.safe_load((ROOT / "examples/evaluation.yaml").read_text())
    )


@pytest.fixture
def model():
    return spec_adapter.validate_python(yaml.safe_load((ROOT / "examples/model.yaml").read_text()))


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, token="test-only-token-" + "x" * 32, context="test-cluster")


@pytest.fixture
def training(evaluation):
    data = yaml.safe_load((ROOT / "examples/training.yaml.template").read_text())
    data["image"] = evaluation.image  # Structural test only; this image is not a trainer.
    return spec_adapter.validate_python(data)


class RecordingDriver:
    def __init__(self):
        self.applies = 0
        self.deletes = 0
        self.fail_apply = False

    def preflight(self, plan):
        pass

    def require_writes(self):
        pass

    def apply(self, plan):
        self.applies += 1
        if self.fail_apply:
            raise RuntimeError("uncertain apply outcome")

    def observe(self, plan):
        return {"phase": "pending"}

    def check_ownership(self, plan):
        return False

    def delete(self, plan):
        self.deletes += 1


@pytest.fixture
def driver():
    return RecordingDriver()


@pytest.fixture
def service(settings, driver):
    return Service(settings, driver)


@pytest.fixture
def offline_model_kernels(monkeypatch):
    """Exercise real training/serving while rejecting optional Hub kernel activation."""
    pytest.importorskip("trl")
    from transformers import PreTrainedModel

    original = PreTrainedModel.set_use_kernels

    def packaged_operations(model, use_kernels, *args, **kwargs):
        if use_kernels:
            raise AssertionError("An isolated worker tried to enable Hub kernels")
        return original(model, use_kernels, *args, **kwargs)

    monkeypatch.setattr(PreTrainedModel, "set_use_kernels", packaged_operations)
