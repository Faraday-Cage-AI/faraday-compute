# HTML fragments and CSS rules are one per line.
# ruff: noqa: E501
"""Small, server-rendered entry point. No credentials, external assets or third-party scripts."""

from html import escape

from .targets import PARAMS


def page(title, body):
    return f"""<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · Faraday Compute</title>
<link rel="icon" href="/studio/faraday-logo.svg"><link rel="stylesheet" href="/cloud.css">
</head><body><main><header><img src="/studio/faraday-logo.svg" alt="" width="30" height="30">
<strong>Faraday</strong> <span>Compute</span></header>{body}</main></body></html>"""


def login(challenge=False, failed=False):
    if challenge:
        heading = "Check your email"
        lead = "If your account has access, enter the code within five minutes."
        field = '<label for="code">Sign-in code</label><input id="code" name="code" autocomplete="one-time-code" inputmode="numeric" pattern="[0-9]{6,8}" required autofocus>'
        label = "Open workspace"
        action = "finish"
    else:
        heading = "Sign in to Studio"
        lead = "Use your company email. This browser stays signed in for up to 30 days."
        field = '<label for="email">Work email</label><input type="email" id="email" name="email" autocomplete="email" maxlength="254" required autofocus>'
        label = "Email me a code"
        action = "start"
    return page(
        heading,
        f"""<section class="login"><h1>{heading}</h1><p>{lead}</p>
        {"<p role='alert'>That code was invalid or expired. Request a new one.</p>" if failed else ""}
        <form method="post" action="/login/{action}">{field}<button>{label}</button></form>
        {'<p><a href="/">Start again</a></p>' if challenge else ""}</section>""",
    )


def recommendations(routes, book):
    if not routes:
        return ""
    lines = []
    for row in routes:
        option = row["choice"]
        if not option:
            summary = "Needs a fresh, qualified benchmark"
        elif row["operation"] == "train":
            score = f"{option['best_correct']}/{option['samples']}"
            outcome = "passed" if option["passed_eval"] else "below target"
            summary = f"{option['sku']} · ${option['total_usd']:.3f} per run · {score} {outcome}"
        else:
            summary = (
                f"{option['sku']} · {option['batching']} · {option['correct']}/{option['samples']} · "
                f"${option['warm_usd_per_1k_correct']:.4f} warm · ${option['cold_usd_per_1k_correct']:.4f} with startup"
            )
        detail = ""
        if option and (costs := option.get("costs")):
            fields = [
                ("Processing", "work_usd"),
                ("Setup and teardown", "overhead_usd"),
                ("Idle", "idle_usd"),
                ("Billing minimum and rounding", "billing_floor_usd"),
                ("One-time fees", "fixed_usd"),
                ("Usage fees", "usage_usd"),
            ]
            breakdown = " · ".join(
                f"{name} ${costs[key]:.6f}" for name, key in fields if costs[key]
            )
            detail = (
                f"<details><summary>Estimated bill · ${option['total_usd']:.6f}</summary>"
                f"<p>{costs['billable_seconds']:g} seconds billed · {breakdown}</p></details>"
            )
        label = "Review run" if row["workload"] in book.get("previewable", []) else "Details"
        button = action("preview_job", label, workload=row["workload"])
        lines.append(
            f"<li><strong>{escape(row['label'])}</strong><div><span>{escape(summary)}</span>{detail}</div>{button}</li>"
        )
    return f"""<h2>Lowest measured cost</h2>
    <p>Inference costs are per 1,000 correct answers. Training costs are per job. Expand the estimate to see what you pay for.</p>
    <ul>{"".join(lines)}</ul><details><summary>How Studio chooses</summary>
    <p>Studio compares the same workload and traffic level, checks accuracy, false releases and p95 latency, and excludes results over seven days old. Warm cost includes processing and usage fees. The full estimate includes startup, idle time, rounding and recorded fees. Unreported network and storage charges are excluded.</p></details>"""


def warm_table(comparison):
    if not comparison:
        return ""
    rows = []
    for row in comparison["options"]:
        rows.append(
            f"""<li><strong>{escape(row["provider"])} · {escape(row["gpu"])}</strong>
            <span>{row["correct"]}/96 correct · {row["p95_ms"]:.0f} ms p95</span>
            <strong>${row["usd_per_1000_correct"]:.5f}</strong></li>"""
        )
    proof = comparison.get("allocation_loss")
    status = ""
    if proof:
        order = " → ".join(
            {"modal": "Modal", "aws": "AWS", "shadeform": "Shadeform"}[p]
            for p in proof["removal_order"]
        )
        first, second = proof["interrupted_request_ms"]
        status = f"""<h2>GPU failover test</h2>
        <p>Removed in order · {order}. All three GPUs stopped.</p>
        <p>Four clients · {proof["complete_batches"]:,} completed batches ·
        {proof["rejected_after_last_removal"]} rejected after the last GPU stopped.</p>
        <p>Interrupted requests finished in {first / 1000:.2f} s and {second / 1000:.2f} s.
        Training resumed at steps 4 and 8 and finished step 12.</p>
        <details><summary>Test scope</summary><p>Repeated synthetic orders ·
        {proof["correct"]:,} correct decisions · {proof["false_releases"]:,} false releases.
        One LoRA projection. Serving used the original adapter. Only the test resources
        were removed.</p></details>"""
    return f"""<h2>Warm inference on Qwen3 4B LoRA</h2>
    <p>Cost per 1,000 correct answers, lowest first. Each GPU repeated the same 96 synthetic orders in batches of 16.</p>
    <ul>{"".join(rows)}</ul><p>Includes the active GPU and controller. Excludes startup, standby, transfer and storage.
    This completed test has no running replicas.</p>{status}"""


def cloud(actor, providers, history, routes, book, warm=None):
    cards = []
    for key, display in [("aws", "AWS"), ("modal", "Modal"), ("shadeform", "Shadeform")]:
        row = providers[key]
        controls = ""
        if key in PARAMS:
            config = (
                '{"host":"team--faraday-batch-control.modal.run","key":"PROXY_KEY","secret":"PROXY_SECRET"}'
                if key == "modal"
                else '{"key":"API_KEY"}'
            )
            controls = f"""<form action="/check/{key}" method="post"><button class="secondary">Check access</button></form>
                <details><summary>Connection settings</summary><p>Ask an AWS administrator to save a SecureString at <code>{PARAMS[key]}</code>.</p>
                <p><code>{escape(config)}</code></p><a href="https://console.aws.amazon.com/systems-manager/parameters/?region=us-east-1" rel="noreferrer">AWS Parameter Store ↗</a></details>"""
        cards.append(
            f"""<article><h3>{display}</h3><p>{escape(row["detail"])}</p>{controls}</article>"""
        )
    rows = ""
    for run in history:
        duration = run["billable_seconds"]
        label = escape(run["state"])
        if type(duration) is int:
            label += f" · {duration:,} s billed"
        rows += (
            f"""<li><a href="/studio/training">{escape(run["name"])}</a><span>{label}</span></li>"""
        )
    return page(
        "Cloud",
        f"""<nav><span>{escape(actor["email"])}</span> <a href="/sign-out">Sign out</a></nav>
    <div class="intro"><div><h1>Workspace</h1><p>Private AWS workspace · Synthetic data only</p></div>
    <a class="button" href="/studio/training">Open Studio →</a></div>
    {job_panel(book)}
    <h2>Connections</h2><section class="grid">{"".join(cards)}</section>
    {warm_table(warm)}
    {recommendations(routes, book)}
    <div class="line"><h2>Training</h2><a href="/reports/benchmark">Benchmark report ↗</a></div>
    <ul>{rows or "<li>No saved runs</li>"}</ul><footer><a href="/studio/data">Data</a> <a href="/studio/training">Training</a> <a href="/studio/evals">Evaluations</a></footer>""",
    )


CSS = """*{box-sizing:border-box}body{font:15px/1.55 system-ui,sans-serif;color:#152437;margin:0;background:#fafbfd}
main{max-width:1000px;margin:auto;padding:30px 5% 48px}header,nav,.intro,.line,li,footer{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header{font-size:18px;letter-spacing:-.55px}span,p,details{color:#4f6076}nav,.line,.intro,li{justify-content:space-between}nav{margin:20px 0;font-size:14px}
h1,h2,h3,p{margin:0}h1{font-size:32px;letter-spacing:-1.3px}h2{font-size:19px;margin:28px 0 12px;letter-spacing:-.45px}
h3{font-size:16px}p{margin:6px 0 14px}a,summary{color:#2352c6;text-decoration:none;font-weight:550}
a:hover{text-decoration:underline}.button,button,input{font:inherit;font-weight:550;border-radius:9px;padding:10px 16px}
.button,button{border:1px solid #254fc1;color:white;background:#2759d4;cursor:pointer}
.button:hover,button:hover{background:#153d9f;color:white;text-decoration:none}button.secondary{background:white;color:#213448;border-color:#c4cedc;padding:7px 12px}
button.secondary:hover{background:#f1f5fa}.login,article,ul{background:white;border:1px solid #dae0e9;border-radius:14px;padding:22px}
.login{margin:11vh auto;max-width:430px;padding:32px}label{display:block;margin-top:25px;font-weight:550}
input,.login button{width:100%;margin:8px 0}input{border:1px solid #acb7ca;font-weight:400}
.notice{background:#edf3ff;border-radius:12px;padding:16px 20px;color:#284475;margin:16px 0 28px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,235px),1fr));gap:12px}
details{margin-top:16px;font-size:13px}summary{cursor:pointer}code,span,li a{overflow-wrap:anywhere}
ul{margin:0;padding:0 19px}li{padding:15px 0}li+li{border-top:1px solid #e2e7ee}
footer{gap:20px;margin-top:22px}[role=alert]{color:#a71717}*:focus-visible{outline:3px solid #6093ee;outline-offset:3px}
@media(max-width:520px){.login{padding:22px}h1{font-size:27px}.button{width:100%;text-align:center}.line{margin-bottom:8px}}"""


def action(name, label, **fields):
    inputs = "".join(
        f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in fields.items()
    )
    return f'<form action="/cloud/jobs/{name}" method="post">{inputs}<button>{escape(label)}</button></form>'


def job_line(row):
    fields = dict(job_id=row["job_id"])
    status = escape(row["state"])
    provider, sku, profile = row["provider"], row["sku"], row["profile"]
    if row.get("attempts"):
        current = row["attempts"][-1]
        provider = row.get("selected_provider", current["provider"])
        sku = current["sku"]
        for route in row["routes"]:
            if route["provider"] == provider:
                profile, sku = route["profile"], route["sku"]
                break
    detail = ""
    if row.get("stage"):
        detail = "<br>" + escape(row["stage"])
    if "compute_usd" in row:
        detail += (
            f"<br>{row['billable_seconds']} s billed · ${row['compute_usd']:.4f} estimated compute"
        )
    if summary := row.get("result"):
        detail += f"""<div class="notice"><strong>Qwen3-4B LoRA · {escape(summary["gpu"])}</strong>
        <br>{summary["steps"]} steps · {summary["training_seconds"]:.1f} s training and validation
        <br>{summary["correct"]}/{summary["samples"]} correct · Base {summary["base_correct"]}/{summary["samples"]}
        <br>{summary["false_ship"]} unsafe approvals · {summary["p50_ms"]:.1f} ms p50 · {summary["p95_ms"]:.1f} ms p95
        <br>Synthetic orders with inventory balance supplied. No production deployment.
        <details><summary>Checkpoint SHA-256</summary><code>{escape(summary["checkpoint_sha256"])}</code></details></div>"""
    if row.get("attempts"):
        detail += "<ul>"
        for attempt in row["attempts"]:
            text = f"{attempt['provider']} · {attempt['sku']} · {attempt['stage']}"
            if a := attempt.get("result"):
                text += f" · {a['correct']}/{a['samples']} correct · {a['p95_ms']:.1f} ms p95"
            if "compute_usd" in attempt:
                text += f" · ${attempt['compute_usd']:.4f} estimated"
            detail += "<li>" + escape(text) + "</li>"
        detail += "</ul>"
    reservation = f"${row['hold_cents'] / 100:.2f} reserved"
    if rec := row.get("reconciliation"):
        reservation = (
            f"${rec['metered_cents'] / 100:.2f} usage rounded up · "
            f"${rec['buffer_cents'] / 100:.2f} contingency · "
            f"original hold ${row['hold_cents'] / 100:.2f}"
        )
    buttons = action("get_job", "Check status", **fields)
    if row["state"] not in ("stopped", "completed", "failed", "stopping"):
        buttons += action("stop_job", "Request stop", **fields)
    return f"""<li><div><strong>{escape(provider)} · {escape(row.get("selected_sku", sku))} · {status}</strong>{detail}
    <br><span>{escape(profile)} · {escape(reservation)}</span>
    <br><code>{escape(row["job_id"])}</code></div>{buttons}</li>"""


def job(result):
    if "error" in result:
        text = f'<p role="alert">{escape(result["error"])}</p>'
    elif result.get("job"):
        row = result["job"]
        text = "<ul>" + job_line(row) + "</ul>"
        if row["state"] == "unconfirmed":
            text += (
                "<p>The provider has not confirmed the job. Its reservation remains in place.</p>"
            )
        if row["provider"] == "shadeform" and ("routes" not in row or row.get("capacity_failover")):
            text += "<p>This status tracks the rental. Verify the model output separately.</p>"
    elif "jobs" in result:
        text = job_panel(result)
    else:
        text = f"<h2>{escape(result['label'])}</h2>"
        if result["launch_enabled"]:
            choice = result["choice"]
            amount = f"${result['hold_cents'] / 100:.2f}"
            capacity = ""
            if result.get("capacity_failover"):
                capacity = "<p>Synthetic batch. Switch only when capacity is confirmed unavailable.</p><ol>"
                for r in result["routes"]:
                    label = (
                        f"{r['provider']} · {r['sku']} · {r['region']} · "
                        f"{r['correct']}/{r['samples']} correct · {r['runtime_s']}s limit · "
                        f"${r['estimate_usd']:.4f} estimate · ${r['hold_cents'] / 100:.2f} hold"
                    )
                    capacity += "<li>" + escape(label) + "</li>"
                capacity += "</ol>"
            elif "routes" in result:
                mode = (
                    "Run each eligible provider once for comparison"
                    if result["qualify_all"]
                    else "Use the cheapest eligible provider. Switch only after confirmed non-allocation"
                )
                capacity = "<p>" + mode + ". Synthetic orders only.</p><ol>"
                for r in result["routes"]:
                    label = (
                        f"{r['provider']} · {r['sku']} · {r['region']} · "
                        f"${r['hourly_usd']}/hour · {r['runtime_s']} seconds maximum · "
                        f"${r['estimate_usd']:.4f} estimate · {r['correct']}/96 correct · "
                        f"{r['unsafe']} unsafe · {r['p95_ms']:.1f} ms p95 · "
                        f"${r['hold_cents'] / 100:.2f} hold"
                    )
                    if not r["network_isolated"]:
                        label += " · Network access, public synthetic inputs only"
                    capacity += "<li>" + escape(label) + "</li>"
                capacity += "</ol>"
            if result.get("capacity"):
                options = " · ".join(
                    f"{escape(v['sku'])} at ${v['hourly_usd']:.3f}/hr" for v in result["capacity"]
                )
                capacity = f"""<p>Train a LoRA adapter and reload it for 96 synthetic order decisions. Inventory balance is provided.</p>
                <p>One isolated GPU, in this preference order<br>{options}</p>
                <p>Compute estimate up to ${max(v["estimate_usd"] for v in result["capacity"]):.4f} across these options. The GPU shuts down after this run.</p>"""
            text += f"""<article><h3>{escape(choice["provider"])} · {escape(choice["sku"])} · {escape(choice["region"])}</h3>
            <p>{escape(choice["profile"])} · {result["runtime_s"]} seconds maximum runtime</p>{capacity}
            <p>Estimated ${result.get("estimate_usd", choice["total_usd"]):.4f} · {amount} reserved until reconciliation</p>
            {action("submit_job", f"Reserve {amount} and start", workload=result["workload"], quote=result["quote"])}</article>"""
        else:
            text += f'<p class="notice">{escape(result["reason"])}</p>'
            if plan := result.get("capacity_forecast"):
                text += "<h3>GPU failover</h3>"
                text += "<p>Based on recent synthetic benchmarks. Live capacity is checked at launch.</p>"
                if not plan["order"]:
                    text += (
                        "<p>No eligible route. Refresh the benchmark before requesting a run.</p>"
                    )
                else:
                    text += "<ol>"
                    for r in plan["routes"]:
                        if r["provider"] in plan["order"]:
                            label = (
                                f"{r['provider']} · {r['sku']} · {r['measured_on']} · "
                                f"${r['estimate_usd']:.4f} estimate · {r['correct']}/96 correct"
                            )
                            if not r["network_isolated"]:
                                label += " · Public synthetic inputs only"
                            text += "<li>" + escape(label) + "</li>"
                    text += "</ol><h3>If a provider declines</h3><ul>"
                    for case in plan["unavailable"]:
                        first = " → ".join(case["immediate"]) or "Stop"
                        later = " → ".join(case["after_120s"]) or "Stop"
                        text += (
                            "<li>"
                            + escape(
                                f"{case['provider']} unavailable · {first} · After 2 min · {later}"
                            )
                            + "</li>"
                        )
                    text += "</ul>"
            choice = result.get("estimate")
            if choice:
                score = choice.get("correct", choice.get("best_correct"))
                detail = f"{score} of {choice['samples']} correct"
                if "p95_ms" in choice:
                    detail += (
                        f" · {choice['p95_ms']:.0f} ms p95 · {choice['unsafe']} false releases"
                    )
                elif not choice["passed_eval"]:
                    detail += " · Below the training accuracy target"
                text += f"""<article><h3>Last AWS benchmark · {escape(choice["measured_on"])}</h3>
                <p>{escape(choice["sku"])} · ${choice["total_usd"]:.4f} per cold run</p>
                <span>{escape(detail)}</span></article>"""
        for r in result["excluded"]:
            text += f"<p>{escape(r['profile'])} · {escape(r['reason'])}</p>"
    return page("Cloud jobs", f'<nav><a href="/">← Workspace</a></nav><h1>Cloud jobs</h1>{text}')


def job_panel(book):
    if "error" in book:
        return '<p role="alert">Job history is unavailable. Check again before submitting.</p>'
    title = "Review a job" if book["previewable"] else "GPU launches paused"
    detail = (
        f"${book['available_cents'] / 100:.2f} available · ${book['held_cents'] / 100:.2f} reserved"
    )
    if not book["limit_cents"]:
        detail = "No GPU budget assigned. You can still prepare data and review benchmarks."
    rows = "".join(job_line(row) for row in book["jobs"])
    ready = "".join(
        action(
            "preview_job",
            "Compare GPU routes" if "routed" in k else "Review Qwen3-4B LoRA run",
            workload=k,
        )
        for k in book["previewable"]
        if k in ("qwen3-4b-lora-balance-v1", "qwen3-4b-lora-routed-v1")
    )
    if book.get("fleet_review") and book["fleet_review"] not in book["previewable"]:
        ready += action("preview_job", "View GPU failover", workload=book["fleet_review"])
    return f'<div class="notice"><strong>{title}</strong><br>{detail}{ready}</div>' + (
        f"<h2>Cloud jobs</h2><ul>{rows}</ul>" if rows else ""
    )
