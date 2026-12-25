"""Record Python's answers for the inference port.

Run from the repository root:
    .venv/bin/python backend/cmd/operator/testdata/gen_inference_cases.py

Writes chat_validation.json (the 422 detail Python returns for each body, or
none when the body is valid) and token_costs.json (the estimated cost Python
settles for each usage and price combination).
"""

import itertools
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))
from faraday_compute.chat_contract import ChatRequest
from faraday_compute.validation import schema_fields, validation_details

root = Path(__file__).resolve().parents[4]
fields = schema_fields(json.loads((root / "docs/operator-inventory/openapi.json").read_text()))


def expand(text):
    """{{N*x}} stands for N copies of x, so large bodies stay small on disk."""
    return re.sub(r"\{\{(\d+)\*(.*?)\}\}", lambda m: m.group(2) * int(m.group(1)), text)


U = '{"role":"user","content":"hi"}'
TOOL = (
    '{"type":"function","function":{"name":"f","description":"d","parameters":{"type":"object"}}}'
)
CALL = '{"id":"c1","type":"function","function":{"name":"f","arguments":"{}"}}'
RESULT = '{"role":"tool","tool_call_id":"c1","content":"ok"}'
ASSIST = f'{{"role":"assistant","content":null,"tool_calls":[{CALL}]}}'


def body(messages=U, **extra):
    parts = ['"model":"m"', f'"messages":[{messages}]']
    parts += [f'"{k}":{v}' for k, v in extra.items()]
    return "{" + ",".join(parts) + "}"


def named_tools(count):
    names = (TOOL.replace('"f"', f'"f{i}"') for i in range(count))
    return "[" + ",".join(names) + "]"


chat = [
    body(),
    body(U + "," + U.replace("user", "assistant") + "," + U),
    "{}",
    "[]",
    "null",
    "5",
    '"x"',
    '{"model":"m"}',
    f'{{"messages":[{U}]}}',
    f'{{"model":5,"messages":[{U}]}}',
    f'{{"model":"","messages":[{U}]}}',
    f'{{"model":"A b","messages":[{U}]}}',
    '{{"model":"{}","messages":[{}]}}'.format("a" * 64, U),
    body(extra=1),
    body(messages=""),
    body(messages="1"),
    body(messages="[]"),
    body(messages=",".join([U] * 21)),
    body(messages=",".join([U] * 20)),
    body(messages='{"role":"x","content":"hi"}'),
    body(messages='{"role":"user"}'),
    body(messages='{"role":"user","content":""}'),
    body(messages='{"role":"user","content":5}'),
    body(messages='{"role":"user","content":null}'),
    body(messages='{"role":"user","content":"hi","x":1}'),
    body(messages='{{"role":"user","content":"{}"}}'.format("{{128001*x}}")),
    body(messages='{{"role":"user","content":"{}"}}'.format("{{128000*x}}")),
    body(messages='{"role":"system","content":"s"},' + U),
    body(messages=U + ',{"role":"system","content":"s"},' + U),
    body(messages='{"role":"assistant","content":"a"}'),
    body(max_tokens=0),
    body(max_tokens=1),
    body(max_tokens=8192),
    body(max_tokens=8193),
    body(max_tokens='"5"'),
    body(max_tokens=1.5),
    body(max_tokens=2.0),
    body(max_tokens="null"),
    body(max_tokens="true"),
    body(stream="true"),
    body(stream="false"),
    body(stream='"true"'),
    body(stream=1),
    body(stream="null"),
    body(stream="true", stream_options='{"include_usage":true}'),
    body(stream="true", stream_options='{"include_usage":false}'),
    body(stream="true", stream_options='{"include_usage":1}'),
    body(stream="true", stream_options="{}"),
    body(stream="true", stream_options='{"x":1}'),
    body(stream="true", stream_options="null"),
    body(stream_options='{"include_usage":true}'),
    body(stream="false", stream_options='{"include_usage":true}'),
    body(stream_options="null"),
    body(stream_options="5"),
    body(tools=f"[{TOOL}]"),
    body(tools="[]"),
    body(tools="null"),
    body(tools="[{}]".format(",".join([TOOL] * 2))),
    body(tools=named_tools(17)),
    body(tools=named_tools(16)),
    body(tools='[{"type":"function"}]'),
    body(
        tools='[{"type":"other","function":{"name":"f","description":"d","parameters":{"type":"object"}}}]'
    ),
    body(tools='[{"function":{"name":"f","description":"d","parameters":{"type":"object"}}}]'),
    body(
        tools='[{"type":"function","function":{"name":"1f","description":"d","parameters":{"type":"object"}}}]'
    ),
    body(
        tools='[{"type":"function","function":{"name":"f","description":"","parameters":{"type":"object"}}}]'
    ),
    body(
        tools='[{"type":"function","function":{"name":"f","description":"d","parameters":{"type":"array"}}}]'
    ),
    body(tools='[{"type":"function","function":{"name":"f","description":"d","parameters":{}}}]'),
    body(tools='[{"type":"function","function":{"name":"f","description":"d","parameters":[]}}]'),
    body(
        tools='[{"type":"function","function":{"name":"f","description":"d","parameters":{"type":"object"},"x":1}}]'
    ),
    body(
        tools='[{{"type":"function","function":{{"name":"f","description":"d","parameters":{{"type":"object","p":"{}"}}}}}}]'.format(
            "{{16000*x}}"
        )
    ),
    body(tools=f"[{TOOL}]", tool_choice='"auto"'),
    body(tools=f"[{TOOL}]", tool_choice='"none"'),
    body(tools=f"[{TOOL}]", tool_choice='"required"'),
    body(tool_choice='"auto"'),
    body(tool_choice="null"),
    body(tools=f"[{TOOL}]", parallel_tool_calls="false"),
    body(tools=f"[{TOOL}]", parallel_tool_calls="true"),
    body(parallel_tool_calls="false"),
    body(parallel_tool_calls="null"),
    body(tools=f"[{TOOL}]", stream="true"),
    body(messages=",".join([U, ASSIST, RESULT, U]), tools=f"[{TOOL}]"),
    body(messages=",".join([U, ASSIST, RESULT]), tools=f"[{TOOL}]"),
    body(messages=",".join([U, ASSIST]), tools=f"[{TOOL}]"),
    body(messages=",".join([U, ASSIST, U]), tools=f"[{TOOL}]"),
    body(messages=",".join([U, RESULT]), tools=f"[{TOOL}]"),
    body(messages=",".join([U, ASSIST, RESULT, ASSIST, RESULT]), tools=f"[{TOOL}]"),
    body(messages=",".join([U, ASSIST, RESULT.replace("c1", "c2")]), tools=f"[{TOOL}]"),
    body(messages=",".join([U, ASSIST]), stream="true"),
    body(messages=",".join([U, ASSIST])),
    body(messages=",".join([U, ASSIST, RESULT])),
    body(
        messages=",".join(
            [U, f'{{"role":"assistant","content":"x","tool_calls":[{CALL}]}}', RESULT]
        ),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join([U, f'{{"role":"user","content":"x","tool_calls":[{CALL}]}}', RESULT]),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join(
            [
                U,
                '{{"role":"assistant","content":null,"tool_calls":[{},{}]}}'.format(
                    CALL, CALL.replace("c1", "c2")
                ),
            ]
        ),
        tools=f"[{TOOL}]",
    ),
    body(messages=",".join([U, '{"role":"assistant","content":null,"tool_calls":[]}'])),
    body(
        messages=",".join([U, ASSIST.replace('"arguments":"{}"', '"arguments":"[]"'), RESULT]),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join([U, ASSIST.replace('"arguments":"{}"', '"arguments":"x"'), RESULT]),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join([U, ASSIST.replace('"arguments":"{}"', '"arguments":""'), RESULT]),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join([U, ASSIST.replace('"id":"c1"', '"id":"a b"'), RESULT]),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join(
            [U, ASSIST.replace('"type":"function","function"', '"type":"x","function"'), RESULT]
        ),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join(
            [U, ASSIST.replace('"name":"f","arguments"', '"name":"g","arguments"'), RESULT]
        ),
        tools=f"[{TOOL}]",
    ),
    body(
        messages=",".join(
            [U, ASSIST.replace('"arguments":"{}"', '"arguments":"{}","x":1'), RESULT]
        ),
        tools=f"[{TOOL}]",
    ),
    body(messages=",".join([U, '{"role":"tool","content":"ok"}'])),
    body(messages=",".join([U, '{"role":"tool","tool_call_id":"c1"}'])),
    body(messages=U.replace('"role":"user"', '"role":"user","tool_call_id":"c1"')),
    body(messages='{{"role":"user","content":"{}"}}'.format("{{100*é}}")),
    body(messages='{{"role":"user","content":"{}"}}'.format("{{70000*😀}}")),
    f'{{"model":"m","model":"n","messages":[{U}]}}',
    f'{{"model":"m","messages":[{U}],"messages":[{U}]}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":1,"max_tokens":0}}',
    # Syntax errors are reported by the route's body reader, not by this model.
    f'{{"model":"m","messages":[{U}],"tools":[{{"type":"function","function":{{"name":"f","description":"d","parameters":{{"type":"object","p":NaN}}}}}}]}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":-Infinity}}',
    f'{{"model":NaN,"messages":[{U}]}}',
    '{"model":"m","messages":NaN}',
    f'{{"model":"m","messages":[{U}],"stream":NaN}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":NaN}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":Infinity}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":1e2}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":1E400}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":-0}}',
    f'{{"model":"m","messages":[{U}],"max_tokens":5.0}}',
    f'{{"model":"m","messages":[{U}],"zzz":1,"aaa":2}}',
]

cases = []
for text in chat:
    try:
        ChatRequest.model_validate_json(expand(text))
        cases.append({"body": text})
    except Exception as exc:
        cases.append({"body": text, "detail": validation_details(exc.errors(), fields)})
Path(__file__).with_name("chat_validation.json").write_text(json.dumps(cases, indent=1) + "\n")

# Token cost: the same expression InferenceService._finish settles.
prices = [0, 0.15, 1.5, 6.0, 2.5e-07, 1e-05, 0.1, 3.0000001, 12345.678, 5e-324]
tokens = [0, 1, 7, 11, 1000, 123457, 10**9]
costs = []
for rin, rout, rcache, prompt, completion, cached in itertools.product(
    [1.5, 3.0000001, 1e-05],
    [6.0, 12345.678, 0],
    [None, 0.0, 0.075],
    [0, 11, 123457, 10**9],
    [0, 7, 1000],
    [None, 0, 5, 100000],
):
    if cached is not None and cached > prompt:
        continue
    cost, basis = None, "unknown_usage_or_rates"
    if rcache is not None and cached is None:
        basis = "unknown_cached_usage"
    else:
        discounted = cached if rcache is not None else 0
        cost = (
            (prompt - discounted) * Decimal(str(rin))
            + discounted * Decimal(str(rcache or 0))
            + completion * Decimal(str(rout))
        ) / 1_000_000
        basis = "reported_cache_split" if rcache is not None else "all_input_at_standard_rate"
    costs.append(
        {
            "input": repr(rin),
            "output": repr(rout),
            "cached": None if rcache is None else repr(rcache),
            "prompt": prompt,
            "completion": completion,
            "cached_tokens": cached,
            "basis": basis,
            "cost": None if cost is None else str(cost),
            "float": None if cost is None else repr(float(cost)),
        }
    )
Path(__file__).with_name("token_costs.json").write_text(json.dumps(costs, indent=1) + "\n")
print(len(cases), "chat bodies,", len(costs), "costs")
