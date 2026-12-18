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


def recommendations(routes):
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
                f"${option['warm_usd_per_1k_correct']:.4f} warm · ${option['cold_usd_per_1k_correct']:.4f} cold"
            )
        lines.append(
            f"<li><strong>{escape(row['label'])}</strong><span>{escape(summary)}</span></li>"
        )
    return f"""<h2>Lowest measured cost</h2>
    <p>Inference shows GPU cost per 1,000 correct answers. Cold includes time outside the measured request windows. Training shows the full billed job.</p>
    <ul>{"".join(lines)}</ul><details><summary>How Studio chooses</summary>
    <p>Each workload keeps its model and traffic level. Studio checks accuracy, false releases and p95 latency before comparing cost. It uses the conservative end of repeated measurements and excludes results over seven days old. Each training recipe is separate. These synthetic tests exclude storage and network charges.</p></details>"""


def cloud(actor, providers, history, routes):
    cards = []
    for key, display in [("aws", "AWS"), ("modal", "Modal"), ("shadeform", "Shadeform")]:
        row = providers[key]
        controls = ""
        if key in PARAMS:
            config = (
                '{"region":"us-west","key":"TOKEN_ID","secret":"TOKEN_SECRET"}'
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
    <div class="notice"><strong>GPU launches paused</strong><br>Review runs, prepare synthetic data and save drafts. New compute requires a funded run.</div>
    <h2>Connections</h2><section class="grid">{"".join(cards)}</section>
    {recommendations(routes)}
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
