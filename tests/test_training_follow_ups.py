"""Follow-up prompts must come from the approved training split only."""

from test_managed_sagemaker import aws_managed as aws_managed
from test_reviewed_uploads import URL, configure, upload
from test_source_api import client_for
from test_training_variants import read


def spec(**kwargs):
    return dict(evidence_kind="customer", situation="mixed", limit=5) | kwargs


def approve(result, **kwargs):
    return (
        spec(
            preview_digest=result["preview_digest"],
            approved_for_training=True,
            approved_by="ops",
            replies=[
                dict(id=row["id"], answer=f"Reviewed reply {i}", model_assisted=i == 1)
                for i, row in enumerate(result["cases"][:2])
            ],
        )
        | kwargs
    )


def route(dataset):
    return f"/v1/data/datasets/{dataset['id']}/follow-ups"


def original(client, runs):
    configure(runs, company=True)
    client.app.state.managed_runs = runs
    data = upload()
    for i, r in enumerate(data["rows"]):
        r.update(
            prompt=f"Can my request for item {i} still be changed?",
            answer=f"Private original reply {i}",
        )
    response = client.post(URL, json=data)
    assert response.status_code == 201, response.text
    return response.json()["dataset"]


def test_follow_ups_require_new_answers_and_preserve_evaluation(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    with client_for(settings) as c:
        parent = original(c, runs)
        assert parent["follow_ups_available"]
        assert c.get(f"/v1/data/artifacts/datasets/{parent['id']}").json()["follow_ups_available"]
        url = route(parent)
        root = settings.data_dir / settings.tenant / "sources" / "datasets"
        folder = root / parent["id"]
        before = c.get("/v1/data/workspace").json()
        train = read(folder, "train.sft.jsonl")
        records = read(folder, "lineage.jsonl")
        source = [r for r in records if r["split"] == "train"]
        response = c.post(url + "/preview", json=spec())
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["dataset"] == parent["id"]
        assert preview["training_rows"] == len(train)
        assert preview["model_requests"] == 0
        assert len(preview["cases"]) == 5
        assert len({r["change"] for r in preview["cases"]}) >= 3
        assert "Private original reply" not in response.text
        for row in preview["cases"]:
            seed = next(t for t in train if t["prompt"] == row["original"])
            assert row["prompt"] == seed["prompt"] + "\n\nFollow-up\n" + row["change"]
            assert "answer" not in row and "group" not in row
        for split in ("dev", "test"):
            for row in read(folder, f"{split}.eval.jsonl"):
                assert row["input"] not in response.text
        assert c.post(url + "/preview", json=spec()).json() == preview
        assert c.get("/v1/data/workspace").json() == before
        body = approve(preview)
        saved = c.post(url, json=body)
        assert saved.status_code == 201, saved.text
        new = saved.json()["dataset"]
        assert new["training_variants"] == {
            "recipe": "follow-up-v1",
            "source_dataset": parent["id"],
            "added": 2,
        }
        assert new["counts"] == {**parent["counts"], "train": len(train) + 2}
        assert new["evidence_kind"] == parent["evidence_kind"]
        assert c.post(url, json=body).json()["dataset"]["id"] == new["id"]
        child = root / new["id"]
        assert read(folder, "train.sft.jsonl") == train
        for split in ("dev", "test"):
            f = split + ".eval.jsonl"
            assert parent["files"][f] == preview["holdout_sha256"][split] == new["files"][f]
            assert (folder / f).read_bytes() == (child / f).read_bytes()
        revised = read(child, "train.sft.jsonl")
        assert revised[: len(train)] == train
        assert revised[len(train) :] == [
            {"prompt": r["prompt"], "completion": f"Reviewed reply {i}"}
            for i, r in enumerate(preview["cases"][:2])
        ]
        assert read(child, "train.rl.jsonl") == [{"prompt": r["prompt"]} for r in revised]
        added = [r for r in read(child, "lineage.jsonl") if r.get("synthetic")]
        assert len(added) == 2
        for i, r in enumerate(added):
            old = next(s for s in source if s["id"] == r["parent_id"])
            assert r["split"] == old["split"] == "train"
            assert r["group"] == old["group"]
            assert r["recipe"] == "follow-up-v1"
            assert r["model_assisted"] is (i == 1)
        assert c.post(route(new) + "/preview", json=spec()).status_code == 409
        assert c.post(f"/v1/data/datasets/{new['id']}/eval-check").status_code == 200
        assert not cloud.calls


def test_follow_ups_reject_invalid_content_and_mismatched_approvals(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    with client_for(settings) as c:
        url = route(original(c, runs))
        preview = c.post(url + "/preview", json=spec()).json()
        body = approve(preview)
        first = body["replies"][0]
        before = c.get("/v1/data/workspace").json()
        for patch in (
            dict(situation="retry"),
            dict(limit=4),
            dict(preview_digest="0" * 64),
            dict(replies=[first | {"id": "1" * 64}]),
            dict(evidence_kind="synthetic"),
        ):
            fail = c.post(url, json=body | patch)
            assert fail.status_code == 409, fail.text
        for patch in (
            dict(replies=[]),
            dict(replies=[first, first]),
            dict(approved_for_training=False),
            dict(approved_for_training=1),
            dict(approved_by=" "),
            dict(approved_by="Bearer redacted"),
            dict(replies=[first | {"prompt": "substitute"}]),
            dict(replies=[first | {"model_assisted": 1}]),
            dict(replies=[first | {"answer": "private@example.net"}]),
            dict(replies=[first | {"answer": " "}]),
            dict(replies=[first | {"answer": "x" * 1001}]),
            dict(replies=[first | {"answer": "N/A"}]),
            dict(replies=[first | {"answer": "api_key=private"}]),
        ):
            fail = c.post(url, json=body | patch)
            assert fail.status_code == 422, fail.text
            assert "private" not in fail.text and "Reviewed reply" not in fail.text
        for patch in (
            {"situation": "custom"},
            {"change": "unreviewed"},
            {"limit": True},
            {"limit": 21},
            {"situation": "custom", "change": "private@example.net"},
            {"situation": "custom", "change": "Bearer sensitive"},
            {"situation": "custom", "change": " "},
            {"situation": "custom", "change": "x" * 321},
        ):
            fail = c.post(url + "/preview", json=spec(**patch))
            assert fail.status_code == 422
            assert "private" not in fail.text
        assert c.post(url + "/preview", json=spec(evidence_kind="synthetic")).status_code == 409
        assert c.get("/v1/data/workspace").json() == before
        configure(runs, company=False)
        assert c.post(url, json=body).status_code == 409
        assert not cloud.calls


def test_review_a_single_custom_follow_up_and_reject_replaced_inputs(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    with client_for(settings) as c:
        parent = original(c, runs)
        url = route(parent)
        options = spec(
            situation="custom", change="Our receiving team closes at noon. What can we do?", limit=1
        )
        preview = c.post(url + "/preview", json=options).json()
        (item,) = preview["cases"]
        assert item["prompt"].endswith(options["change"])
        assert "original_answer" not in item
        body = approve(preview) | options
        assert (
            c.post(url, json=body | {"change": "Our receiving team closes at five."}).status_code
            == 409
        )
        saved = c.post(url, json=body)
        assert saved.status_code == 201, saved.text
        assert saved.json()["dataset"]["training_variants"]["added"] == 1
        folder = settings.data_dir / settings.tenant / "sources" / "datasets" / parent["id"]
        (folder / "train.sft.jsonl").write_bytes(b"changed")
        before = c.get("/v1/data/workspace").json()
        assert any(r["id"] == parent["id"] for r in before["errors"])
        # The store verifies the source manifest before regenerating a preview.
        assert c.post(url, json=body).status_code == 422
        assert c.post(url + "/preview", json=options).status_code == 422
        assert c.get("/v1/data/workspace").json() == before
        assert not cloud.calls


def test_follow_ups_keep_structured_output_tasks_out_of_free_text_training(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    with client_for(settings) as c:
        configure(runs, company=True)
        c.app.state.managed_runs = runs
        data = upload()
        for r in data["rows"]:
            r["answer"] = '{"eligible":true}'
        parent = c.post(URL, json=data).json()["dataset"]
        assert parent["metric"] == "json_match"
        assert c.post(route(parent) + "/preview", json=spec()).status_code == 409
        assert not cloud.calls


def test_withdrawal_blocks_new_previews_pending_replies_and_training_versions(
    settings, aws_managed
):
    runs, _, cloud, _ = aws_managed
    with client_for(settings) as c:
        parent = original(c, runs)
        key = parent["id"]
        snapshot = c.get(f"/v1/data/artifacts/datasets/{key}").json()["sources"][0]["id"]
        url = route(parent)
        preview = c.post(url + "/preview", json=spec()).raise_for_status().json()
        body = approve(preview)
        saved = c.post(url, json=body).raise_for_status().json()["dataset"]
        c.post(
            f"/v1/data/datasets/{key}/withdraw",
            json={"confirm_withdrawal_and_stop": True, "snapshot_id": snapshot},
        ).raise_for_status()
        assert c.post(url + "/preview", json=spec()).status_code == 409
        assert c.post(url, json=body | {"replies": body["replies"][:1]}).status_code == 409
        assert c.post(f"/v1/data/datasets/{saved['id']}/eval-check").status_code == 409
        assert not cloud.calls


def test_label_only_sft_is_ineligible_even_with_exact_match(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    with client_for(settings) as c:
        configure(runs, company=True)
        c.app.state.managed_runs = runs
        for labels in [("ship", "hold"), ("send for review", "allow the shipment")]:
            data = upload()
            for i, row in enumerate(data["rows"]):
                row["answer"] = labels[i % 2]
            parent = c.post(URL, json=data).raise_for_status().json()["dataset"]
            assert parent["metric"] == "exact_match" and "follow_ups_available" not in parent
            manifest = c.get(f"/v1/data/artifacts/datasets/{parent['id']}").json()
            assert "follow_ups_available" not in manifest
            assert c.post(route(parent) + "/preview", json=spec()).status_code == 409
        assert not cloud.calls


def test_kubernetes_support_rechecks_company_upload_policy_before_save(settings, monkeypatch):
    from test_managed_kube import setup

    from faraday_compute.managed_runs import ManagedRuns

    cluster, driver, _ = setup(settings)
    profile = cluster.profile
    profile.compute.kubernetes_customer_uploads = True
    managed = ManagedRuns(cluster.settings, profile)
    verified = []
    monkeypatch.setattr(
        "faraday_compute.training_variants.verify_data_target",
        lambda cfg, target: verified.append((cfg.context, target.name)),
    )
    with client_for(settings) as c:
        c.app.state.managed_runs = managed
        data = upload()
        for i, row in enumerate(data["rows"]):
            row["answer"] = f"We can check the delivery time for request {i}."
        headers = {"X-Faraday-Profile-SHA256": managed.profile_sha256()}
        parent = c.post(URL, headers=headers, json=data).raise_for_status().json()["dataset"]
        assert parent["follow_ups_available"]
        url = route(parent)
        preview = c.post(url + "/preview", headers=headers, json=spec()).raise_for_status().json()
        body = approve(preview, approved_by="operator-token")
        assert (
            c.post(url, headers={"X-Faraday-Profile-SHA256": "e" * 64}, json=body).status_code
            == 409
        )
        profile.compute.kubernetes_customer_uploads = False
        assert (
            c.post(
                url, headers={"X-Faraday-Profile-SHA256": managed.profile_sha256()}, json=body
            ).status_code
            == 409
        )
        profile.compute.kubernetes_customer_uploads = True
        saved = c.post(url, headers=headers, json=body).raise_for_status().json()["dataset"]
        assert verified == [(cluster.settings.context, profile.name)] * 2
        assert saved["counts"]["train"] == parent["counts"]["train"] + 2
        assert parent["files"]["test.eval.jsonl"] == saved["files"]["test.eval.jsonl"]
        variants = f"/v1/data/datasets/{parent['id']}/training-variants"
        args = {"recipe": "format-v1", "limit": 1}
        offered = (
            c.post(variants + "/preview", headers=headers, json=args).raise_for_status().json()
        )
        choice = dict(
            **args,
            approved_by="operator-token",
            approved_for_training=True,
            selected=[offered["variants"][0]["id"]],
        )
        assert (
            c.post(
                variants, headers={"X-Faraday-Profile-SHA256": "a" * 64}, json=choice
            ).status_code
            == 409
        )
        revised = (
            c.post(variants, headers=headers, json=choice).raise_for_status().json()["dataset"]
        )
        assert revised["counts"]["train"] == parent["counts"]["train"] + 1
        assert verified == [(cluster.settings.context, profile.name)] * 4
        assert managed.list()["items"] == []


def test_follow_up_and_variant_contracts_describe_the_reviewed_profile(settings):
    from faraday_compute.api import create_app

    spec = create_app(settings).openapi()
    root = "/v1/data/datasets/{identifier}/"
    schemas = spec["components"]["schemas"]
    for action in ("follow-ups", "training-variants"):
        for suffix in ("/preview", ""):
            post = spec["paths"][root + action + suffix]["post"]
            parameters = post["parameters"]
            assert any(p["in"] == "path" and p["name"] == "identifier" for p in parameters)
            assert any(
                p["in"] == "header" and p["name"] == "X-Faraday-Profile-SHA256" for p in parameters
            )
            if action == "follow-ups":
                name = "FollowUpRequest" if suffix else "FollowUpApproval"
                schema = post["requestBody"]["content"]["application/json"]["schema"]
                assert schema == {"$ref": f"#/components/schemas/{name}"}
                assert {"situation", "evidence_kind"} <= set(schemas[name]["required"])
    fields = schemas["FollowUpApproval"]["properties"]
    assert fields["approved_for_training"]["const"] is True
    assert fields["replies"]["items"]["$ref"] == "#/components/schemas/ReviewedReply"
    assert "prompt" not in schemas["ReviewedReply"]["properties"]
