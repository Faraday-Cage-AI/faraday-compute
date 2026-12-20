"""Workspace alerts through signed Studio sessions and an offline SES HTTP transport."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Event

import psycopg
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ReadTimeoutError
from botocore.httpsession import URLLib3Session
from fastapi.testclient import TestClient
from test_access import access as access
from test_workspaces import login

from faraday_compute import workspace_budget
from faraday_compute.api import create_app
from faraday_compute.budget_emails import BudgetEmails
from faraday_compute.db import CONTROL, database, workspace_schema
from faraday_compute.db_import import CONTROL_TABLES, DERIVED_TABLES, import_sqlite
from faraday_compute.store import Store
from faraday_compute.workspaces import HOME, WorkspaceDirectory

PATH = "/v1/workspace-budget/email"
SQLITE_SCHEMA = (Path(__file__).parent / "fixtures" / "sqlite_state_schema.sql").read_text()
OPT_IN = {"enabled": True, "expected_revision": 0}


class Mailbox:
    def __init__(self):
        self.messages = []
        self.status = 200
        self.received = Event()

    def send(self, request):
        assert request.url == "https://email.us-east-1.amazonaws.com/v2/email/outbound-emails"
        assert request.method == "POST"
        self.messages.append(json.loads(request.body))
        self.received.set()
        if self.status == 0:
            raise ReadTimeoutError(endpoint_url=request.url)
        response = AWSResponse(request.url, self.status, {}, None)
        response._content = (
            b'{"MessageId":"offline-id"}' if self.status == 200 else b'{"message":"slow down"}'
        )
        return response


@pytest.fixture
def mailbox(monkeypatch):
    box = Mailbox()
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "offline")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "offline")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("FARADAY_BUDGET_EMAIL_FROM", "alerts@example.org")
    monkeypatch.setenv("FARADAY_BUDGET_EMAIL_REGION", "us-east-1")
    monkeypatch.setattr(URLLib3Session, "send", lambda _, req: box.send(req))
    return box


def monitor(settings, space=HOME):
    directory = WorkspaceDirectory(settings)
    store = Store(settings, schema=workspace_schema(space))
    return BudgetEmails(directory, space, store, Event())


def policy(reserve="8", revision=0, projects=()):
    return dict(
        expected_revision=revision,
        limit_usd="10",
        reset_day=1,
        storage_reserve_usd=reserve,
        projects=list(projects),
    )


def set_budget(worker, *args, **kwargs):
    return workspace_budget.save(
        worker.store, workspace_budget.Change(**policy(*args, **kwargs)), "owner"
    )


def test_company_admin_only_and_disabled_by_default(access, monkeypatch):
    monkeypatch.delenv("FARADAY_BUDGET_EMAIL_FROM", raising=False)
    monkeypatch.delenv("FARADAY_BUDGET_EMAIL_REGION", raising=False)
    settings = access[0]
    owner = login(access)
    with TestClient(create_app(settings)) as api:
        token = {"Authorization": "Bearer " + settings.token}
        assert api.get(PATH).status_code == 401
        assert api.get(PATH, headers=token).status_code == 403
        assert api.post(PATH, headers=token, json=OPT_IN).status_code == 403
        assert (
            api.post(PATH, headers={**owner, "X-Faraday-CSRF": ""}, json=OPT_IN).status_code == 403
        )
        status = api.get(PATH, headers=owner)
        assert status.headers["cache-control"] == "no-store"
        assert not status.json()["available"]
        assert api.post(PATH, headers=owner, json=OPT_IN).status_code == 409
        assert api.get(PATH, headers=owner).json()["revision"] == 0


def test_real_worker_delivers_after_restart_without_an_open_tab(access, mailbox):
    settings = access[0]
    owner = login(access)
    # Configure without a running service, then start a fresh process lifespan.
    api = TestClient(create_app(settings))
    assert (
        api.post(PATH, headers=owner, json={**OPT_IN, "email": "other@example.org"}).status_code
        == 422
    )
    saved = api.post(PATH, headers=owner, json=OPT_IN).raise_for_status().json()
    assert saved["revision"] == 1 and saved["enabled"] and saved["available"]
    assert api.post(PATH, headers=owner, json=OPT_IN).status_code == 409
    projects = [{"project": "confidential", "limit_usd": "0"}]
    api.post(
        "/v1/workspace-budget", headers=owner, json=policy(projects=projects)
    ).raise_for_status()
    assert not mailbox.messages
    with TestClient(create_app(settings)):
        assert mailbox.received.wait(8)
    assert len(mailbox.messages) == 1
    msg = mailbox.messages[0]
    assert msg["FromEmailAddress"] == "alerts@example.org"
    assert msg["Destination"] == {"ToAddresses": ["operator@example.com"]}
    body = msg["Content"]["Simple"]["Body"]["Text"]["Data"]
    assert "80% committed" in body and "1 project budget is exhausted" in body
    assert "https://studio.example.com/studio/budgets?workspace=home" in body
    assert "confidential" not in body and "$" not in body
    state = api.get(PATH, headers=owner).json()
    assert state["last_status"] == "accepted" and state["last_attempt_at"]
    assert "offline-id" not in json.dumps(state)


def test_deduplicate_across_concurrency_restarts_and_edits_then_roll_over(
    access, mailbox, monkeypatch
):
    settings = access[0]
    owner = login(access)
    api = TestClient(create_app(settings))
    worker = monitor(settings)
    set_budget(worker, "7.999999")
    api.post(PATH, headers=owner, json=OPT_IN).raise_for_status()
    worker.check()
    assert not mailbox.messages
    set_budget(worker, "8", 1)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda w: w.check(), [worker, monitor(settings)]))
    assert len(mailbox.messages) == 1
    set_budget(worker, "9", 2)
    monitor(settings).check()
    assert len(mailbox.messages) == 1
    set_budget(worker, "10", 3)
    worker.check()
    assert len(mailbox.messages) == 2 and "exhausted" in json.dumps(mailbox.messages[-1])
    set_budget(worker, "8", 4)
    worker.check()
    assert len(mailbox.messages) == 2
    future = workspace_budget.utc_now() + timedelta(days=33)
    monkeypatch.setattr(workspace_budget, "utc_now", lambda: future)
    worker.check()
    assert len(mailbox.messages) == 3
    disabled = {"enabled": False, "expected_revision": 1}
    assert not api.post(PATH, headers=owner, json=disabled).json()["enabled"]
    set_budget(worker, "10", 5)
    worker.check()
    assert len(mailbox.messages) == 3


@pytest.mark.parametrize("handoff", [0, 200])
def test_removing_and_restoring_caps_preserves_marks_until_reset(access, mailbox, handoff):
    worker = monitor(access[0])
    api = TestClient(create_app(access[0]))
    api.post(PATH, headers=login(access), json=OPT_IN).raise_for_status()
    cap = dict(project="one", limit_usd="0")
    set_budget(worker, "0", projects=[cap])
    mailbox.status = handoff
    worker.check()
    assert len(mailbox.messages) == 1
    with worker.directory.store.connection() as db:
        db.execute("UPDATE budget_emails SET retry_at=0")
    mailbox.status = 200
    set_budget(worker, "8", 1)
    worker.check()
    assert len(mailbox.messages) == 2
    set_budget(worker, "8", 2, projects=[cap])
    worker.check()
    assert len(mailbox.messages) == 2


def test_workspace_scope_and_admin_revocation(access, mailbox):
    owner, guest = login(access), login(access, "guest@example.com")
    api = TestClient(create_app(access[0]))
    space = api.post("/v1/workspaces", headers=owner, json={"name": "Other"}).json()["id"]
    prefix = "/w/" + space
    people = "/v1/workspaces/" + space
    invitation = api.post(
        people + "/invitations", headers=owner, json={"email": "guest@example.com", "role": "admin"}
    ).json()["id"]
    api.post(people + "/invitations/" + invitation + "/accept", headers=guest).raise_for_status()
    api.post(prefix + PATH, headers=guest, json=OPT_IN).raise_for_status()
    assert not api.get(prefix + PATH, headers=owner).json()["enabled"]
    home, child = monitor(access[0]), monitor(access[0], space)
    set_budget(home)
    home.check()
    child.check()
    assert not mailbox.messages
    set_budget(child)
    child.check()
    assert [m["Destination"] for m in mailbox.messages] == [{"ToAddresses": ["guest@example.com"]}]
    body = mailbox.messages[0]["Content"]["Simple"]["Body"]["Text"]["Data"]
    assert body.endswith(f"https://studio.example.com/studio/budgets?workspace={space}")
    assert "Other" not in body
    api.patch(
        people + "/members/" + invitation, headers=owner, json={"role": "operator"}
    ).raise_for_status()
    assert api.get(prefix + PATH, headers=guest).status_code == 403
    assert api.post(prefix + PATH, headers=guest, json=OPT_IN).status_code == 403
    set_budget(child, "10", 1)
    child.check()
    api.patch(
        people + "/members/" + invitation, headers=owner, json={"role": "admin"}
    ).raise_for_status()
    assert not api.get(prefix + PATH, headers=guest).json()["enabled"]
    child.check()
    assert len(mailbox.messages) == 1


def test_losing_configured_admin_access_cancels_delivery(access, mailbox):
    settings = access[0]
    both = replace(settings, access_emails=(*settings.access_emails, "other@example.org"))
    guest = login(access, "other@example.org")
    api = TestClient(create_app(both))
    api.post(PATH, headers=guest, json=OPT_IN).raise_for_status()
    set_budget(monitor(settings))
    monitor(both).check()
    assert not mailbox.messages
    assert not api.get(PATH, headers=guest).json()["enabled"]


@pytest.mark.parametrize("status", [429, 0])
def test_back_off_rejection_and_do_not_replay_ambiguous_handoff(access, mailbox, status):
    settings = access[0]
    api = TestClient(create_app(settings))
    owner = login(access)
    worker = monitor(settings)
    api.post(PATH, headers=owner, json=OPT_IN).raise_for_status()
    initial = set_budget(worker)
    mailbox.status = status
    worker.check()
    worker.check()
    assert len(mailbox.messages) == 1
    assert api.get(PATH, headers=owner).json()["last_status"] == (
        "retrying" if status else "unconfirmed"
    )
    mailbox.status = 200
    with worker.directory.store.connection() as db:
        db.execute("UPDATE budget_emails SET retry_at=0")
    monitor(settings).check()
    assert len(mailbox.messages) == (2 if status else 1)
    assert workspace_budget.read(worker.store)["available_usd"] == initial["available_usd"]


def test_opt_out_while_loading_credentials_never_hands_off_to_ses(access, mailbox, monkeypatch):
    owner = login(access)
    api = TestClient(create_app(access[0]))
    api.post(PATH, headers=owner, json=OPT_IN).raise_for_status()
    worker = monitor(access[0])
    set_budget(worker)
    final_check = worker._recipient

    def unsubscribe(key, token):
        api.post(
            PATH, headers=owner, json={"enabled": False, "expected_revision": 1}
        ).raise_for_status()
        return final_check(key, token)

    monkeypatch.setattr(worker, "_recipient", unsubscribe)
    worker.check()
    assert not mailbox.messages
    status = api.get(PATH, headers=owner).json()
    assert not status["enabled"] and status["revision"] == 2


def test_retry_drops_an_alert_when_the_threshold_no_longer_applies(access, mailbox):
    owner = login(access)
    api = TestClient(create_app(access[0]))
    api.post(PATH, headers=owner, json=OPT_IN).raise_for_status()
    worker = monitor(access[0])
    set_budget(worker)
    mailbox.status = 429
    worker.check()
    with worker.directory.store.connection() as db:
        db.execute("UPDATE budget_emails SET retry_at=0")
    set_budget(worker, "6", 1)
    mailbox.status = 200
    worker.check()
    assert len(mailbox.messages) == 1
    set_budget(worker, "8", 2)
    worker.check()
    assert len(mailbox.messages) == 2


def export_sqlite(url, folder):
    """Write a Postgres home installation back out as a SQLite-era ``state.sqlite3``."""
    folder.mkdir(parents=True)
    with closing(sqlite3.connect(folder / "state.sqlite3")) as out, psycopg.connect(url) as pg:
        out.executescript(SQLITE_SCHEMA)
        tables = [
            r[0]
            for r in out.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for table in set(tables) - DERIVED_TABLES:
            schema = CONTROL if table in CONTROL_TABLES else "home"
            columns = [c[1] for c in out.execute(f'PRAGMA table_info("{table}")')]
            names = ", ".join(f'"{c}"' for c in columns)
            rows = pg.execute(f'SELECT {names}, rowid FROM {schema}."{table}" ORDER BY rowid')
            marks = ",".join("?" * (len(columns) + 1))
            out.executemany(
                f'INSERT INTO "{table}" ({names}, rowid) VALUES ({marks})', rows.fetchall()
            )
        out.commit()


def test_imported_state_keeps_consent_marks_and_uncertain_handoffs(
    access, mailbox, monkeypatch, another_database, tmp_path
):
    settings = replace(access[0], access_emails=(*access[0].access_emails, "other@example.org"))
    api = TestClient(create_app(settings))
    for email in ("operator@example.com", "other@example.org"):
        api.post(PATH, headers=login(access, email), json=OPT_IN).raise_for_status()
    caps = [{"project": "one", "limit_usd": "5"}]
    set_budget(monitor(settings), projects=caps)
    deliver = mailbox.send

    def send(request):
        # The second admin's handoff times out after SES may have accepted it.
        other = json.loads(request.body)["Destination"]["ToAddresses"] == ["other@example.org"]
        mailbox.status = 0 if other else 200
        return deliver(request)

    monkeypatch.setattr(mailbox, "send", send)
    monitor(settings).check()
    assert len(mailbox.messages) == 2
    with Store(settings, schema=CONTROL).connection() as db:
        before = db.execute("SELECT * FROM budget_emails ORDER BY member").fetchall()
    assert sorted(r["status"] for r in before) == ["accepted", "unconfirmed"]
    budget = workspace_budget.read(Store(settings))

    folder = tmp_path / "sqlite"
    export_sqlite(settings.database_url, folder)
    target = another_database()
    database(target)  # Creates the database from the migrated template.
    import_sqlite(target, folder)
    moved = replace(settings, database_url=target)
    with Store(moved, schema=CONTROL).connection() as db:
        after = db.execute("SELECT * FROM budget_emails ORDER BY member").fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in before]
    imported = workspace_budget.read(Store(moved))
    assert imported["projects"] == budget["projects"]
    assert imported["limit_usd"] == budget["limit_usd"]

    # A fresh process on the imported database: same consent, nothing sent again,
    # and the uncertain handoff is not retried once its back-off has passed.
    with TestClient(create_app(moved)) as restarted:
        for email in ("operator@example.com", "other@example.org"):
            state = restarted.get(PATH, headers=login(access, email)).json()
            assert state["enabled"] and state["revision"] == 1
        with Store(moved, schema=CONTROL).connection() as db:
            db.execute("UPDATE budget_emails SET retry_at=0")
        monitor(moved).check()
    assert len(mailbox.messages) == 2

    future = workspace_budget.utc_now() + timedelta(days=33)
    monkeypatch.setattr(workspace_budget, "utc_now", lambda: future)
    monitor(moved).check()
    monitor(moved).check()
    assert sorted(m["Destination"]["ToAddresses"][0] for m in mailbox.messages[2:]) == [
        "operator@example.com",
        "other@example.org",
    ]
