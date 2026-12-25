"""Use the real stdio server, operator API, synthetic training fixture and loopback SFTP."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager

import asyncssh
import pytest
from mcp import Client, StdioServerParameters
from test_lora_transfer import layout
from test_managed_runs import managed as managed
from test_model_inventory import saved_model
from test_training_artifact import output as output
from test_workspace_mcp import operator, refused, tool

from faraday_compute.compute_policy import cloud_only
from faraday_compute.mcp.checkpoint_io import FILES, Checkpoint, Store, transfer
from faraday_compute.mcp.checkpoint_s3 import S3Store
from faraday_compute.source_data import sha


@asynccontextmanager
async def destination(root, base):
    identity = asyncssh.generate_private_key("ssh-ed25519")
    server = asyncssh.generate_private_key("ssh-ed25519")
    identity.write_private_key(root / "private")
    identity.write_public_key(root / "authorized")
    (root / "models").mkdir(mode=0o700)
    async with asyncssh.listen(
        "127.0.0.1",
        0,
        server_host_keys=[server],
        authorized_client_keys=str(root / "authorized"),
        sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(root)),
    ) as listener:
        port = listener.get_port()
        (root / "known").write_bytes(f"[127.0.0.1]:{port} ".encode() + server.export_public_key())
        yield Store(
            host="127.0.0.1",
            port=port,
            user="tester",
            source="default",
            bases=[base],
            root="/models",
            key_file=root / "private",
            known_hosts=root / "known",
            max_bytes=4096,
        )


def approval(quote):
    return {
        "preview_id": quote["preview_id"],
        "approval_digest": quote["approval_digest"],
        "approved": True,
    }


def transfer_client(api, settings, tmp_path, store=None, **stores):
    if store is not None:
        stores["other"] = store
    config = tmp_path / "targets.json"
    config.write_text(
        json.dumps(
            {
                "tenant": settings.tenant,
                "targets": {},
                "checkpoint_stores": {
                    name: item.model_dump(mode="json") for name, item in stores.items()
                },
            }
        )
    )
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "faraday_compute.mcp"],
        env={
            "FARADAY_URL": str(api.base_url),
            "FARADAY_API_TOKEN": settings.token,
            **({"FARADAY_MCP_TARGETS_FILE": str(config)} if stores else {}),
        },
    )
    return Client(server)


def copy_trained_adapter(settings, identifier, base, manifest):
    """Exercise the same MCP server with optimizer-produced weights on local SFTP."""
    root = settings.data_dir / "receiver"
    root.mkdir()
    route = {"run_id": identifier, "destination": "other"}

    async def exercise():
        async with destination(root, base) as store:
            store = store.model_copy(update={"max_bytes": 1024 * 1024})
            async with transfer_client(api, settings, root, store) as client:
                quote = await tool(client, "quote_checkpoint_transfer", **route)
                assert quote["base_sha256"] == base and quote["artifact_sha256"] == manifest
                assert quote["starts_compute"] is False
                assert quote["layers"] > 0 and quote["rank"] == 4
                receipt = await tool(client, "transfer_checkpoint", **approval(quote))
                assert receipt["state"] == "copied"
                assert (await tool(client, "checkpoint_status", **route))["state"] == "verified"
                folder = root / "models" / receipt["checkpoint_sha256"]
                assert {p.name for p in folder.iterdir()} == set(FILES)
                return folder, quote["checkpoint_sha256"]

    with operator(settings) as api:
        return asyncio.run(exercise())


@pytest.fixture(params=["aws"] if cloud_only() else ["managed", "aws"])
def checkpoint_run(request, settings, tmp_path, output):
    # Use an approved compute shape on cloud-only machines. No worker starts.
    if request.param == "managed":
        local = request.getfixturevalue("managed")
        layout(local[0].files.model_folder({"sha256": "a" * 64}), output[0] / "adapter")
        yield local
        return
    from test_managed_sagemaker import aws_managed_with_base

    base = tmp_path / "checkpoint-base"
    layout(base, output[0] / "adapter")
    for runs, _, cloud, job in aws_managed_with_base(settings, base):
        yield runs, job
        assert not cloud.calls


def test_transfer_discovery_never_contacts_a_store_or_creates_an_approval(
    old_sagemaker_adapter, output, tmp_path
):
    runs, _, cloud, request = old_sagemaker_adapter
    identifier, manifest, _ = saved_model((runs, request), output)
    base = manifest["binding"]["base_model_sha256"]
    size = sum(manifest["adapter"]["files"][name]["bytes"] for name in FILES)
    pinned = dict(
        run_id=identifier,
        expected_tenant=runs.settings.tenant,
        expected_workspace="home",
        expected_artifact_sha256=manifest["sha256"],
    )
    # No credentials, reachable bucket or SSH listener required for compatibility.
    store = S3Store(
        source="default",
        kind="s3",
        region="us-east-1",
        prefix="private-folder",
        owner="012345678901",
        bucket="private-adapters",
        bases=[base],
        max_bytes=size,
    )
    wrong = store.model_copy(update={"bases": ["f" * 64], "max_bytes": size - 1})

    async def exercise(api):
        async with transfer_client(api, runs.settings, tmp_path) as client:
            empty = await tool(client, "quote_checkpoint_transfer", **pinned)
            assert empty["destinations"] == [] and "FARADAY_MCP_TARGETS_FILE" in empty["guidance"]
            assert empty["setup_requirements"] == {
                "source": "default",
                "bases": [base],
                "minimum_max_bytes": size,
            }
            assert "approval_digest" not in empty and "preview_id" not in empty
            assert empty["starts_compute"] is False and not empty["destination_checked_remotely"]
            await refused(client, "checkpoint_status", run_id=identifier)
            await refused(client, "transfer_checkpoint", run_id=identifier)
        pinned["expected_checkpoint_sha256"] = empty["checkpoint_sha256"]
        async with transfer_client(api, runs.settings, tmp_path, east=wrong) as client:
            blocked = await tool(client, "quote_checkpoint_transfer", **pinned)
            assert (
                not blocked["destinations"][0]["compatible"]
                and "No destination accepts" in blocked["guidance"]
            )
            await refused(client, "quote_checkpoint_transfer", **pinned, destination="east")
        async with transfer_client(api, runs.settings, tmp_path, east=wrong, west=store) as client:
            options = await tool(client, "quote_checkpoint_transfer", **pinned)
            assert options["destinations"] == [
                dict(
                    destination="east",
                    transport="s3",
                    max_bytes=size - 1,
                    compatible=False,
                    blockers=["base_not_approved", "size_limit_exceeded"],
                ),
                dict(
                    destination="west", transport="s3", max_bytes=size, compatible=True, blockers=[]
                ),
            ]
            assert "approval_digest" not in options and "preview_id" not in options
            assert not any(v in str(options) for v in (store.bucket, store.owner, store.prefix))
            for field, bad in [
                ("expected_workspace", "ws-0123456789abcdef"),
                ("expected_tenant", "different"),
                ("expected_artifact_sha256", "c" * 64),
                ("expected_checkpoint_sha256", "d" * 64),
            ]:
                for selection in ({}, {"destination": "west"}):
                    await refused(
                        client, "quote_checkpoint_transfer", **(pinned | {field: bad} | selection)
                    )
            preview = await tool(client, "quote_checkpoint_transfer", **pinned, destination="west")
            assert preview["checkpoint_sha256"] == empty["checkpoint_sha256"]
            assert preview["preview_id"] and preview["approval_digest"]

    with operator(runs.settings) as api:
        asyncio.run(exercise(api))
    assert not cloud.calls


def test_real_mcp_copy_readback_and_reapproval(checkpoint_run, output, tmp_path):
    runs, _ = checkpoint_run
    settings = runs.settings
    identifier, manifest, directory = saved_model(checkpoint_run, output)
    base = manifest["binding"]["base_model_sha256"]
    route = {"run_id": identifier, "destination": "other"}
    root = tmp_path / "models"

    async def exercise():
        async with destination(tmp_path, base) as store:
            async with transfer_client(api, settings, tmp_path, store) as c:
                found = await tool(c, "list_compute_targets")
                assert found["targets"][0]["checkpoint_destinations"][0]["name"] == "other"
                assert "private" not in str(found)
                options = await tool(c, "quote_checkpoint_transfer", run_id=identifier)
                assert options["destinations"] == [
                    dict(
                        destination="other",
                        transport="sftp",
                        max_bytes=store.max_bytes,
                        compatible=True,
                        blockers=[],
                    )
                ]
                assert not list(root.iterdir()) and "private" not in str(options)
                assert store.host not in str(options)
                for extra in ({"host": "unknown"}, {"destination": "../other"}):
                    await refused(c, "quote_checkpoint_transfer", **(route | extra))
                status = await tool(c, "checkpoint_status", **route)
                assert status["state"] == "missing"
                preview = await tool(
                    c,
                    "quote_checkpoint_transfer",
                    **route,
                    expected_checkpoint_sha256=options["checkpoint_sha256"],
                )
                assert preview["artifact_sha256"] == manifest["sha256"]
                assert preview["rank"] == 16 and preview["layers"] == 1
                assert preview["file_details"] == manifest["adapter"]["files"]
                assert preview["permitted_use"] == "copy_for_evaluation"
                assert preview["format"] == "peft-safetensors"
                assert preview["base_sha256"] == base and preview["starts_compute"] is False
                ok = approval(preview)
                for bad in ({"approved": False}, {"approval_digest": "e" * 64}):
                    await refused(c, "transfer_checkpoint", **(ok | bad))
                assert not list(root.iterdir())
                # A base layout change after quoting must block publication even
                # though both adapter checksums still match the original manifest.
                snapshot = runs.files.model_folder({"sha256": base}) / "model.safetensors"
                original = snapshot.read_bytes()
                snapshot.write_bytes(b"changed")
                await refused(c, "transfer_checkpoint", **ok)
                await refused(c, "quote_checkpoint_transfer", **route)
                assert not list(root.iterdir())
                snapshot.write_bytes(original)
                ok = approval(await tool(c, "quote_checkpoint_transfer", **route))
                receipt = await tool(c, "transfer_checkpoint", **ok)
                assert receipt["state"] == "copied"
                await refused(c, "transfer_checkpoint", **ok)
                final = root / receipt["checkpoint_sha256"]
                assert {p.name for p in final.iterdir()} == set(FILES)
                for name in FILES:
                    assert (final / name).read_bytes() == (
                        directory / "adapter" / name
                    ).read_bytes()
                assert (await tool(c, "checkpoint_status", **route))["state"] == "verified"
                quote = await tool(c, "quote_checkpoint_transfer", **route)
                again = await tool(c, "transfer_checkpoint", **approval(quote))
                assert again["state"] == "verified"
                (final / FILES[0]).write_bytes(b"[]")
                await refused(c, "checkpoint_status", **route)
                quote = await tool(c, "quote_checkpoint_transfer", **route)
                await refused(c, "transfer_checkpoint", **approval(quote))
                assert (final / FILES[0]).read_bytes() == b"[]"
                quote = await tool(c, "quote_checkpoint_transfer", **route)
                # Corruption after a quote blocks the next approval.
                (directory / "adapter" / FILES[0]).unlink()
                await refused(c, "transfer_checkpoint", **approval(quote))

    with operator(settings) as api:
        asyncio.run(exercise())


def test_invalid_source_policy_and_interruption(tmp_path):
    base = "a" * 64
    pair = Checkpoint(
        base_sha256=base, files={k: {"bytes": len(k), "sha256": sha(k.encode())} for k in FILES}
    )

    async def exercise():
        async with destination(tmp_path, base) as store:

            async def ok():
                pass

            async def stream(name):
                yield name.encode()

            for policy in ({"bases": ["b" * 64]}, {"max_bytes": 1}):
                with pytest.raises(ValueError):
                    await transfer(store.model_copy(update=policy), pair, stream, ok)

            async def changed(name):
                yield name.upper().encode()

            with pytest.raises(ValueError):
                await transfer(store, pair, changed, ok)

            async def interrupted(name):
                yield name.encode()[:2]
                raise ConnectionError

            with pytest.raises(ConnectionError):
                await transfer(store, pair, interrupted, ok)
            checks = 0

            async def revoke():
                nonlocal checks
                checks += 1
                if checks > 1:
                    raise PermissionError

            with pytest.raises(PermissionError):
                await transfer(store, pair, stream, revoke)
            assert not list((tmp_path / "models").iterdir())
            (tmp_path / "models" / pair.digest).symlink_to(tmp_path / "models")
            with pytest.raises(ValueError):
                await transfer(store, pair, stream, ok)
            assert not (tmp_path / "models" / FILES[0]).exists()
            (tmp_path / "known").write_bytes(b"")
            with pytest.raises(asyncssh.HostKeyNotVerifiable):
                await transfer(store, pair, stream, ok)

    asyncio.run(exercise())


def test_adapter_export_avoids_full_weight_scans_and_rechecks_access(
    checkpoint_run, output, monkeypatch
):
    from faraday_compute import training_artifact
    from faraday_compute.source_eligibility import SourceBlocked

    runs, _ = checkpoint_run
    identifier, manifest, _ = saved_model(checkpoint_run, output)
    path = f"/v1/managed-runs/{identifier}/adapter"

    def unexpected(*args, **kwargs):
        raise AssertionError("Adapter transfer must not hash the merged model")

    monkeypatch.setattr(training_artifact, "inspect_model", unexpected)
    with operator(runs.settings) as api:
        response = api.get(path)
        assert response.status_code == 200
        assert response.json() == manifest
        assert api.get(path + "/README.md").status_code == 404
        assert api.get(path + "/model.safetensors").status_code == 404
        for name in FILES:
            response = api.get(path + "/" + name)
            assert response.status_code == 200
            assert sha(response.content) == manifest["adapter"]["files"][name]["sha256"]
    with pytest.raises(AssertionError):
        runs.export(identifier)

    def revoked(*args, **kwargs):
        raise SourceBlocked("Withdrawn")

    monkeypatch.setattr(runs.drafts.eligibility, "require", revoked)
    with pytest.raises(SourceBlocked):
        runs.export_adapter(identifier)


@pytest.fixture
def old_sagemaker_adapter(settings, output, tmp_path):
    from test_managed_sagemaker import aws_managed_with_base

    base = tmp_path / "legacy-base"
    layout(base, output[0] / "adapter", base_model_name_or_path="/opt/ml/input/data/model")
    yield from aws_managed_with_base(settings, base)


def test_sagemaker_receipt_round_trips_legacy_config_unchanged(
    old_sagemaker_adapter, output, tmp_path
):
    from faraday_compute.lora_import import import_adapter

    runs, _, cloud, request = old_sagemaker_adapter
    identifier, manifest, folder = saved_model((runs, request), output)
    base = manifest["binding"]["base_model_sha256"]
    route = {"run_id": identifier, "destination": "other"}

    async def exercise(api):
        async with destination(tmp_path, base) as store:
            async with transfer_client(api, runs.settings, tmp_path, store) as client:
                quote = await tool(client, "quote_checkpoint_transfer", **route)
                assert quote["base_sha256"] == base
                assert quote["artifact_sha256"] == manifest["sha256"]
                assert quote["file_details"] == manifest["adapter"]["files"]
                assert quote["rank"] == 16 and quote["layers"] == 1
                assert quote["starts_compute"] is False
                result = await tool(client, "transfer_checkpoint", **approval(quote))
                assert result["state"] == "copied"
                assert (await tool(client, "checkpoint_status", **route))["state"] == "verified"
                return quote["checkpoint_sha256"]

    with operator(runs.settings) as api:
        review = api.get(f"/v1/managed-runs/{identifier}/adapter-review")
        assert review.status_code == 200
        checkpoint = asyncio.run(exercise(api))
        assert review.json()["checkpoint_sha256"] == checkpoint
    dest = tmp_path / "import"
    dest.mkdir(mode=0o700)
    source = tmp_path / "models" / checkpoint
    args = source, runs.files.model_folder({"sha256": base}), dest, checkpoint
    preview = import_adapter(*args)
    assert preview["state"] == "preview" and not list(dest.iterdir())
    assert import_adapter(*args, preview["approval_digest"])["state"] == "imported"
    assert import_adapter(*args)["state"] == "verified"
    for name in FILES:
        data = (dest / checkpoint / name).read_bytes()
        assert data == (folder / "adapter" / name).read_bytes()
        assert sha(data) == manifest["adapter"]["files"][name]["sha256"]
    assert not cloud.calls
