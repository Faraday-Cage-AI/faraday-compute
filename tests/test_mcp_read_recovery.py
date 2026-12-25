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


@pytest.mark.parametrize("failures", [1, 3])
def test_directory_and_session_can_recover_without_changing_workspace(failures):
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
                *(httpx.Response(502) for _ in range(failures)),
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
                assert [call.args for call in wait.await_args_list] == [
                    (2,),
                    *[(2,), (4,), (10,)][:failures],
                ]
                assert requests == [
                    ("GET", "https://studio.example.com/v1/" + name)
                    for name in ["workspaces", "workspaces"] + ["session"] * (1 + failures)
                ]
        finally:
            await account.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("status", [503, 504, 530])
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
        ("workspaces", {}, 503, {"Retry-After": "1"}),
        ("workspaces", {"payload": {"name": "Example"}}, 502, {"Retry-After": "1"}),
        ("session", {"method": "POST"}, 502, {"Retry-After": "0"}),
        ("managed-runs", {}, 502, {"Retry-After": "2"}),
        *(
            ("session", {}, 502, {"Retry-After": value})
            for value in (
                "30",
                "3600",
                "9" * 5000,
                "-1",
                "1.5",
                "",
                "bad",
                "1, 2",
                "Fri, 25 Dec 2026 07:11:06 GMT",
            )
        ),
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


@pytest.mark.parametrize(
    "codes, delays",
    [
        ([502, 502, 502, 502], [2, 4, 10]),
        ([502, 502, 401], [2, 4]),
        ([502, 503], [2]),
        ([530, 502], [2]),
        ([502, 502, 429], [2, 4]),
    ],
)
def test_only_repeated_bad_gateway_responses_extend_discovery(codes, delays):
    async def exercise():
        seen = []

        def reply(request):
            assert request.method == "GET" and request.url.path == "/v1/workspaces"
            seen.append(httpx.Response(codes[len(seen)]))
            return seen[-1]

        account = connection(reply)
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock) as wait:
                error = "company CLI session" if codes[-1] == 401 else f"Operator HTTP {codes[-1]}"
                with pytest.raises(Problem, match=error):
                    await account.directory()
                assert [r.status_code for r in seen] == codes
                assert all(r.is_closed for r in seen)
                assert [args[0][0] for args in wait.await_args_list] == delays
        finally:
            await account.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "headers, times", [({}, [0, 0, 2, 19]), ({"Retry-After": "20"}, [0, 0, 2, 3])]
)
def test_slow_directory_or_busy_origin_does_not_start_another_retry_window(headers, times):
    async def exercise():
        replies = []

        def reply(request):
            result = httpx.Response(502, headers=headers if replies else {})
            replies.append(result)
            return result

        account = connection(reply)
        try:
            clock = "faraday_compute.mcp.operator.monotonic"
            with (
                patch(clock, side_effect=times),
                patch("asyncio.sleep", new_callable=AsyncMock) as wait,
            ):
                with pytest.raises(Problem, match="Operator HTTP 502"):
                    await account.directory()
                assert len(replies) == 2
                wait.assert_awaited_once_with(2)
        finally:
            await account.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("retry_after", [None, *map(str, range(11))])
def test_discovery_survives_fifteen_second_release_and_obeys_gateway_minimum(retry_after):
    async def exercise():
        now = 0.0
        attempts = []

        def reply(request):
            nonlocal now
            assert request.method == "GET" and request.url.path == "/v1/workspaces"
            attempts.append(now)
            now += 0.17
            if attempts[-1] < 15:
                headers = {"Retry-After": retry_after} if retry_after is not None else {}
                return httpx.Response(502, headers=headers)
            return httpx.Response(200, json={"restored": True})

        async def pause(seconds):
            nonlocal now
            assert seconds >= int(retry_after or "0")
            now += seconds

        account = connection(reply)
        try:
            with (
                patch("faraday_compute.mcp.operator.monotonic", side_effect=lambda: now),
                patch("asyncio.sleep", side_effect=pause),
            ):
                assert await account.home.request("workspaces") == {"restored": True}
                assert 15 <= attempts[-1] <= 22
                assert len(attempts) <= 4
        finally:
            await account.close()

    asyncio.run(exercise())


def test_suspended_client_never_resumes_a_stale_retry():
    async def exercise():
        seen = []

        def reply(request):
            seen.append(request.method)
            return httpx.Response(502, headers={"Retry-After": "5"})

        account = connection(reply)
        try:
            with (
                patch("faraday_compute.mcp.operator.monotonic", side_effect=[0, 0, 60]),
                patch("asyncio.sleep", new_callable=AsyncMock) as wait,
            ):
                with pytest.raises(Problem, match="Operator HTTP 502"):
                    await account.directory()
                assert seen == ["GET"]
                wait.assert_awaited_once_with(5)
        finally:
            await account.close()

    asyncio.run(exercise())


def test_explicit_directory_wait_recovers_from_the_minute_gateway_pause():
    async def exercise():
        seen = []

        def reply(request):
            assert (request.method, request.url.path) == ("GET", "/v1/workspaces")
            seen.append(request)
            if len(seen) < 3:
                return httpx.Response(502, headers={"Retry-After": "60"}, text="private details")
            return httpx.Response(
                200,
                json=dict(
                    workspaces=[], can_create=False, company_sign_in=True, email="dev@example.com"
                ),
            )

        account = connection(reply)
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock) as wait:
                first = await account.call("list_workspaces", {})
                assert first.is_error and "Wait at least 60 seconds" in first.content[0].text
                assert "private details" not in str(first)
                wait.assert_not_awaited()
                invalid = await account.call("list_workspaces", {"wait_for_restart": "true"})
                assert invalid.is_error and len(seen) == 1
                recovered = await account.call("list_workspaces", {"wait_for_restart": True})
                assert not recovered.is_error
                assert recovered.structured_content["identity"] == "company"
                wait.assert_awaited_once_with(60)
                assert len(seen) == 3
        finally:
            await account.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("value", ["60", "61", "2, 60", "private-header", "-1", "1.5"])
def test_long_wait_is_bounded_only_for_directory_and_never_echoes_raw_headers(value):
    async def exercise():
        seen = []

        def reply(request):
            seen.append(request.method)
            return httpx.Response(502, headers={"Retry-After": value}, text="private-body")

        account = connection(reply)
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock) as wait:
                result = await account.call("list_workspaces", {"wait_for_restart": True})
                assert result.is_error and "private" not in str(result)
                for route, payload in [("session", None), ("workspaces", {"name": "value"})]:
                    with pytest.raises(Problem, match="Operator HTTP 502"):
                        await account.home.request(route, payload, wait_for_restart=True)
                if value == "60":
                    wait.assert_awaited_once_with(60)
                    assert seen == ["GET", "GET", "GET", "POST"]
                else:
                    wait.assert_not_awaited()
                    assert seen == ["GET", "GET", "POST"]
        finally:
            await account.close()

    asyncio.run(exercise())


def test_cancelled_or_suspended_long_wait_never_checks_again():
    async def exercise():
        seen = []

        def reply(request):
            seen.append(httpx.Response(502, headers={"Retry-After": "60"}))
            return seen[-1]

        account = connection(reply)
        try:
            with patch("asyncio.sleep", side_effect=asyncio.CancelledError()):
                with pytest.raises(asyncio.CancelledError):
                    await account.directory(wait_for_restart=True)
            with (
                patch("faraday_compute.mcp.operator.monotonic", side_effect=[0, 0, 66]),
                patch("asyncio.sleep", new_callable=AsyncMock) as wait,
            ):
                with pytest.raises(Problem, match="timed out"):
                    await account.directory(wait_for_restart=True)
                wait.assert_awaited_once_with(60)
            assert len(seen) == 2 and all(item.is_closed for item in seen)
        finally:
            await account.close()

    asyncio.run(exercise())
