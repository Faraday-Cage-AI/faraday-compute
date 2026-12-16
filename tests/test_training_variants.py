import json
from hashlib import sha256

import pytest
from test_managed_sagemaker import aws_managed  # noqa: F401
from test_reviewed_uploads import URL, configure, upload
from test_source_api import client_for

from faraday_compute.managed_models import ManagedRunOptions
from faraday_compute.training_variants import alternate_format, alternate_reference


def read(folder, name):
    return [json.loads(line) for line in (folder / name).read_text().splitlines()]


def path(dataset):
    return f"/v1/data/datasets/{dataset['id']}/training-variants"


def approve(variants, recipe="format-v1"):
    return dict(
        recipe=recipe,
        approved_by="reviewer",
        approved_for_training=True,
        selected=[item["id"] for item in variants],
    )


def test_variant_recipes_preserve_values_and_avoid_ambiguous_numbers():
    assert alternate_format('{"part":"001","qty":"3"}') == 'qty = "3"\npart = "001"'
    assert alternate_format('{"a":1,"a":2}') is None
    assert alternate_format('{"x":[1]}') is None
    assert alternate_format(r'{"part":"\ud800"}') is None
    assert alternate_format('why "two"?') == '{"request":"why \\"two\\"?"}'
    for prompt in [
        "Pay 24.80",
        "Invoice 1.5",
        "Ticket 42-abc",
        "Case 73B",
        "Order 22 and order 37",
        "Order 22 contains 22 units",
    ]:
        assert alternate_reference(prompt, "ok", "f" * 64) is None
    assert alternate_reference("Order 42", "Ship 42", "f" * 64) is None
    assert alternate_reference("Check order #37, cost 500", "ok", "0" * 64) == (
        "Check order #10000000, cost 500"
    )


@pytest.mark.parametrize("recipe", ["format-v1", "reference-v1"])
def test_variants_preserve_holdouts_and_lineage(settings, aws_managed, recipe):  # noqa: F811
    runs, _, cloud, _ = aws_managed
    configure(runs, company=True)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        parent = c.post(URL, json=upload()).json()["dataset"]
        root = settings.data_dir / settings.tenant / "sources"
        source = root / "datasets" / parent["id"]
        before = c.get("/v1/data/workspace").json()
        url = path(parent)
        preview = c.post(url + "/preview", json={"recipe": recipe})
        assert preview.status_code == 200, preview.text
        options = preview.json()["variants"]
        assert len(options) == parent["counts"]["train"]
        train = read(source, "train.sft.jsonl")
        assert {r["original"] for r in options} == {r["prompt"] for r in train}
        assert len({v["prompt"] for v in options}) == len(options)
        assert c.get("/v1/data/workspace").json() == before
        picked = options[:3]
        for invalid in (0, 1001, True, 1.5):
            assert (
                c.post(url + "/preview", json={"recipe": recipe, "limit": invalid}).status_code
                == 422
            )
        limited = c.post(url + "/preview", json={"recipe": recipe, "limit": 3}).json()
        assert limited["variants"] == picked
        body = {**approve(picked, recipe), "limit": 3}
        result = c.post(url, json=body)
        assert result.status_code == 201, result.text
        child = result.json()["dataset"]
        assert child["id"] != parent["id"]
        assert child["training_variants"] == {
            "added": 3,
            "source_dataset": parent["id"],
            "recipe": recipe,
        }
        assert child["evidence_kind"] == parent["evidence_kind"] == "customer"
        assert child["group_counts"] == parent["group_counts"]
        assert child["counts"] == dict(parent["counts"], train=len(train) + 3)
        assert (
            c.post(url, json={**body, "selected": body["selected"][::-1]}).json() == result.json()
        )
        assert c.post(path(child) + "/preview", json={"recipe": recipe}).status_code == 409
        dest = root / "datasets" / child["id"]
        for split in ("dev", "test"):
            f = f"{split}.eval.jsonl"
            assert (dest / f).read_bytes() == (source / f).read_bytes()
        training = read(dest, "train.sft.jsonl")
        assert training == train + [
            {"prompt": v["prompt"], "completion": v["answer"]} for v in picked
        ]
        assert read(dest, "train.rl.jsonl") == [{"prompt": v["prompt"]} for v in training]
        lineage = read(dest, "lineage.jsonl")
        parents = {r["id"]: r for r in read(source, "lineage.jsonl")}
        extra = [r for r in lineage if r.get("synthetic")]
        assert len(extra) == 3
        for row in extra:
            original = parents[row["parent_id"]]
            assert row["group"] == original["group"]
            assert row["split"] == original["split"] == "train"
        quote = runs.prepare(ManagedRunOptions(name="variants", dataset=child["id"], method="sft"))
        assert quote["training_file"] == "train.sft.jsonl" and not quote["reserved"]
        env = c.post(
            "/v1/environments/from-dataset",
            json={"dataset": child["id"], "approve_retained_copy": True},
        )
        assert env.status_code == 201, env.text
        tasks = read(root / "environments" / env.json()["id"], "lineage.jsonl")
        assert {t["source_id"] for t in tasks if t.get("synthetic")} == {r["id"] for r in extra}
        assert all(t["split"] == "train" for t in tasks if t.get("synthetic"))
        assert not any(method.startswith("create_") for method, _ in cloud.calls)


def test_reject_changed_approvals_wrong_project_pairs_and_holdout_collisions(
    settings,
    aws_managed,  # noqa: F811
):
    runs, _, _, _ = aws_managed
    configure(runs, company=True)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        parent = c.post(URL, json=upload()).json()["dataset"]
        url = path(parent)
        recipe = {"recipe": "format-v1"}
        options = c.post(url + "/preview", json=recipe).json()["variants"]
        body = approve(options[:1])
        before = c.get("/v1/data/workspace").json()
        for extra in [
            {"approved_for_training": False},
            {"approved_for_training": 1},
            {"approved_by": "password=secret"},
            {"selected": []},
            {"selected": body["selected"] * 2},
            {"prompt": "injected"},
            {"selected": ["f" * 64]},
            {"recipe": "reference-v1"},
        ]:
            assert c.post(url, json={**body, **extra}).status_code in (409, 422)
        assert c.get("/v1/data/workspace").json() == before
        payload = upload()
        victim = options[0]
        withheld = json.loads(
            (
                settings.data_dir
                / settings.tenant
                / "sources"
                / "datasets"
                / parent["id"]
                / "test.eval.jsonl"
            )
            .read_text()
            .splitlines()[0]
        )
        next(r for r in payload["rows"] if r["prompt"].strip() == withheld["input"])["prompt"] = (
            victim["prompt"]
        )
        newer = c.post(URL, json=payload).json()["dataset"]
        preview = c.post(path(newer) + "/preview", json=recipe).json()
        assert victim["prompt"] not in {v["prompt"] for v in preview["variants"]}
        assert c.post(path(newer), json=body).status_code == 409
        configure(runs, company=False)
        assert c.post(url + "/preview", json=recipe).status_code == 409
        assert c.post(url, json=body).status_code == 409
        paired = upload()
        paired["evidence_kind"] = "synthetic"
        for item in paired["rows"]:
            item["rejected"] = "other"
        parent = c.post(URL, json=paired).json()["dataset"]
        assert c.post(path(parent) + "/preview", json=recipe).status_code == 409


def stock():
    data = upload()
    data["name"] = "stock-decisions"
    data["evidence_kind"] = "synthetic"
    for i, r in enumerate(data["rows"], start=1):
        requested = 12 + i * 2
        available = requested + (-4, 0, 5)[i % 3]
        r.update(
            prompt=json.dumps(
                {"Item": f"Part {i}", "Available": str(available), "Requested": str(requested)},
                separators=(",", ":"),
            ),
            answer="ship" if available >= requested else "hold",
            group=sha256(("faraday-upload-v1\0" + str(i)).encode()).hexdigest(),
        )
    return data


def test_boundary_cases_are_new_verified_and_only_from_train(settings, aws_managed):  # noqa: F811
    runs, _, _, _ = aws_managed
    configure(runs, company=False)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        payload = stock()
        parent = c.post(URL, json=payload).json()["dataset"]
        repo = settings.data_dir / settings.tenant / "sources" / "datasets"
        recipe = {"recipe": "boundary-v1"}
        url = path(parent)
        result = c.post(url + "/preview", json=recipe).json()
        assert result["rule"] == dict(
            left="Available", right="Requested", inclusive=False, below="hold", above="ship"
        )
        assert len(result["variants"]) == parent["counts"]["train"]
        originals = {r["prompt"] for r in read(repo / parent["id"], "train.sft.jsonl")}
        assert originals == {r["original"] for r in result["variants"]}
        for v in result["variants"]:
            args = json.loads(v["prompt"])
            assert v["answer"] != v["original_answer"]
            assert args["Item"] == json.loads(v["original"])["Item"]
            distance = int(args["Available"]) - int(args["Requested"])
            assert distance == (-1 if v["answer"] == "hold" else 0)
        choice = result["variants"][:2]
        saved = c.post(url, json=approve(choice, "boundary-v1"))
        assert saved.status_code == 201, saved.text
        child = saved.json()["dataset"]
        for name in ("test.eval.jsonl", "dev.eval.jsonl"):
            assert child["files"][name] == parent["files"][name]
        for i, row in enumerate(read(repo / child["id"], "train.sft.jsonl")[-2:]):
            assert row == dict(prompt=choice[i]["prompt"], completion=choice[i]["answer"])
        # One exception in training defeats the candidate rule. Never silently apply a majority.
        target = next(r for r in payload["rows"] if r["prompt"] == choice[0]["original"])
        target["answer"] = choice[0]["answer"]
        different = c.post(URL, json=payload).json()["dataset"]
        assert c.post(path(different) + "/preview", json=recipe).json()["variants"] == []


def test_boundary_abstains_on_ambiguous_unseen_and_identifier_cases():
    from faraday_compute.decision_boundaries import find_boundary

    data = [
        {"qty": str(x), "requested": str(y)}
        for x, y in [(1, 2), (1, 5), (2, 5), (2, 2), (5, 2), (5, 1)]
    ]
    groups = list("abcdef")
    labels = ["hold"] * 3 + ["ship"] * 3
    assert find_boundary(data, labels, groups)
    assert not find_boundary(data[:3] + [data[-1]] + data[4:], labels, groups)
    assert not find_boundary(data, labels, ["a"] * len(data))
    assert not find_boundary([dict(r, other=r["qty"]) for r in data], labels, groups)
    assert not find_boundary(
        [dict(id=r["qty"], requested=r["requested"]) for r in data], labels, groups
    )
    assert not find_boundary([{**data[0], "qty": "001"}] + data[1:], labels, groups)


def test_combined_limit_and_selection_bound_to_source(settings, aws_managed):  # noqa: F811
    runs, _, _, _ = aws_managed
    configure(runs, company=True)
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        payload = upload()
        payload["rows"] = [
            dict(row=i, group=sha256(str(i).encode()).hexdigest(), prompt=f"Order {i}", answer="ok")
            for i in range(1, 1000)
        ]
        url = path(c.post(URL, json=payload).json()["dataset"])
        preview = c.post(url + "/preview", json={"recipe": "format-v1"}).json()
        assert preview["max_additions"] == 1
        options = preview["variants"]
        assert c.post(url, json=approve(options[:2])).status_code == 409
        assert c.post(url, json=approve(options[:1])).status_code == 201
        other = path(c.post(URL, json={**payload, "name": "other"}).json()["dataset"])
        assert c.post(other, json=approve(options[:1])).status_code == 409
