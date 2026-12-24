"""Gateway errors may interrupt workspace discovery before a tool is called."""

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from faraday_compute.mcp.account import Account
from faraday_compute.mcp.operator import Problem


def connection(reply):
    return Account(
        "https://studio.example.com",
        "x" * 40,
        email="dev@example.com",
        transport=httpx.MockTransport(reply),
    )


def test_directory_and_session_can_recover_without_changing_workspace():
    async def exercise():
        requests = []
        responses = iter(
            [
                httpx.Response(530, text="private edge details"),
                httpx.Response(
                    200,
                    json=dict(
                        workspaces=[
                            dict(
                                id="home", name="Home", role="admin", invitation=None, expires=None
                            )
                        ],
                        can_create=False,
                        company_sign_in=True,
                        email="dev@example.com",
                    ),
                ),
                httpx.Response(502),
                httpx.Response(
                    200,
                    json=dict(
                        method="cloudflare_access",
                        email="dev@example.com",
                        role="operator",
                        tenant="home",
                    ),
                ),
            ]
        )

        def reply(request):
            requests.append((request.method, str(request.url)))
            return next(responses)

        account = connection(reply)
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock) as wait:
                assert (await account.directory()).workspaces[0].id == "home"
                await account.home.check_session()
                assert account.home.tenant == "home"
                assert [call.args for call in wait.await_args_list] == [(2,), (2,)]
                assert requests == [
                    ("GET", "https://studio.example.com/v1/" + name)
                    for name in ["workspaces", "workspaces", "session", "session"]
                ]
        finally:
            await account.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("status", [502, 503, 504, 530])
def test_still_unavailable_after_one_retry(status):
    async def exercise():
        seen = []

        def reply(request):
            seen.append(request.method)
            return httpx.Response(status, text="private edge details")

        account = connection(reply)
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock) as wait:
                with pytest.raises(Problem, match=f"Operator HTTP {status}") as error:
                    await account.directory()
                assert "private" not in str(error.value)
                assert seen == ["GET", "GET"]
                wait.assert_awaited_once_with(2)
        finally:
            await account.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "route, args, status, headers",
    [
        ("workspaces", {"payload": {"name": "Example"}}, 530, {}),
        ("workspaces", {"method": "DELETE"}, 502, {}),
        ("session", {"method": "POST"}, 504, {}),
        ("managed-runs", {}, 502, {}),
        ("workspaces", {}, 503, {"Retry-After": "30"}),
        *(("session", {}, code, {}) for code in (302, 401, 403, 409, 429, 500)),
    ],
)
def test_no_replay_of_writes_other_reads_or_authentication_errors(route, args, status, headers):
    async def exercise():
        seen = []

        def reply(request):
            seen.append(request.method)
            return httpx.Response(status, headers=headers)

        account = connection(reply)
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock) as wait:
                with pytest.raises(Problem, match=f"Operator HTTP {status}"):
                    await account.home.request(route, **args)
                assert len(seen) == 1
                wait.assert_not_awaited()
        finally:
            await account.close()

    asyncio.run(exercise())


def test_recovered_session_must_still_match_the_signed_in_identity():
    async def exercise():
        responses = iter(
            [
                httpx.Response(502),
                httpx.Response(
                    200,
                    json=dict(
                        method="cloudflare_access",
                        email="elsewhere@example.com",
                        role="operator",
                        tenant="home",
                    ),
                ),
            ]
        )
        account = connection(lambda request: next(responses))
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock):
                with pytest.raises(Problem, match="workspace changed"):
                    await account.home.check_session()
                assert account.home.tenant is None
        finally:
            await account.close()

    asyncio.run(exercise())


def test_cancellation_during_recovery_closes_the_stream_and_stops():
    async def exercise():
        replies = []

        def reply(request):
            result = httpx.Response(502)
            replies.append(result)
            return result

        account = connection(reply)
        try:
            with patch("asyncio.sleep", side_effect=asyncio.CancelledError()):
                with pytest.raises(asyncio.CancelledError):
                    await account.directory()
            assert len(replies) == 1 and replies[0].is_closed
        finally:
            await account.close()

    asyncio.run(exercise())
