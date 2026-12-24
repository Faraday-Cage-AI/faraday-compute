"""Regenerate testdata/python_cases.json from the Python operator's own parsers.

    uv run python backend/cmd/operator/testdata/gen_python_cases.py \
        backend/cmd/operator/testdata/python_cases.json

The Go port of json.loads error messages (pyjson_errors.go) and of csv.DictReader
(pycsv.go) is compared with these results in python_compat_test.go. The fuzz
cases use a fixed seed.
"""

import json
import random
import sys

from faraday_compute.connectors import _csv_rows, strict_json

random.seed(7)
json_cases = [
    "",
    " ",
    "{",
    "}",
    "[",
    "]",
    "[1,",
    "[1,]",
    "[1 2]",
    '{"a"}',
    '{"a":}',
    '{"a":1,}',
    '{"a" 1}',
    "{a:1}",
    '{"a":1 "b":2}',
    '{"a":1,"a":2}',
    '{"a":1,"a":2',
    '{"a":{"b":1,"b":2}}',
    '{"\\u0061":1,"a":2}',
    "nul",
    "null x",
    "tru",
    "NaN",
    "Infinity",
    "-Infinity",
    "[NaN]",
    "-",
    "-a",
    "01",
    "1.",
    "1.e5",
    "1e",
    "1e+",
    "--1",
    "+1",
    ".5",
    '"abc',
    '"a\\',
    '"a\\x"',
    '"a\\u12"',
    '"a\\u12g4"',
    '"a\\u1234',
    '"\tx"',
    '"a\nb"',
    '"\\ud800"',
    '"\\ud800\\udc00"',
    '"\\udc00"',
    '"\\ud800\\u0041"',
    '"\\ud800\\ug000"',
    '{"a": [1, 2, {"b": nul}]}',
    '{"a": 1}}',
    '{"a": 1} {',
    "[1] [2]",
    '{"a":1}\x00',
    '{"id": 1, "x": 1e999}',
    "[1,2,3",
    '{"a": tru}',
    '{"a": "b" "c"}',
    '{"a":\n"b",\n}',
    '  {"a": 1}  x',
    '\ufeff{"a":1}',
    '"\x7f"',
    "[\n1,\n2,\n]",
    '{"a":1,\n\n"b"',
    "123abc",
    "1 2",
    "true false",
    "[true false]",
    '{"a":1}{"b":2}',
]
out = {"json": []}
for text in json_cases:
    try:
        strict_json(text)
        msg = ""
        lone = (
            any(0xD800 <= ord(c) < 0xE000 for c in json.dumps(json.loads(text), ensure_ascii=False))
            if True
            else False
        )
    except ValueError as e:
        msg, lone = str(e), False
    except RecursionError:
        msg, lone = "RECURSION", False
    if msg == "":
        try:
            v = strict_json(text)
            lone = any(0xD800 <= ord(c) < 0xE000 for c in json.dumps(v, ensure_ascii=False))
        except Exception:
            lone = False
    out["json"].append({"text": text, "message": msg, "lone": lone})

# random JSON-ish fuzz
atoms = [
    "{",
    "}",
    "[",
    "]",
    ",",
    ":",
    '"a"',
    '"b"',
    "1",
    "-2",
    "1.5e3",
    "null",
    "true",
    "false",
    " ",
    "\n",
    "x",
    '"\\u00e9"',
    '"\\ud800"',
    '"\\',
    "NaN",
]
for _ in range(400):
    text = "".join(random.choice(atoms) for _ in range(random.randint(0, 9)))
    try:
        v = strict_json(text)
        msg = ""
        lone = any(0xD800 <= ord(c) < 0xE000 for c in json.dumps(v, ensure_ascii=False))
    except ValueError as e:
        msg, lone = str(e), False
    except RecursionError:
        continue
    out["json"].append({"text": text, "message": msg, "lone": lone})


def run_csv(text):
    rows = []
    try:
        for r in _csv_rows(text):
            if None in r or None in r.values():
                return {"rows": rows, "error": "WIDTH"}
            rows.append(list(r.items()))
        return {"rows": rows, "error": ""}
    except ValueError as e:
        return {"rows": rows, "error": str(e)}
    except Exception as e:
        return {"rows": rows, "error": "OTHER " + type(e).__name__ + str(e)}


csv_cases = [
    "a,b\n1,2\n",
    "a,b\r\n1,2\r\n",
    "a,b\n\n1,2\n\n",
    "a,b\n1\n",
    "a,b\n1,2,3\n",
    'a,b\n1,"x\ny"\n',
    'a,b\n1,"x""y"\n',
    'a,b\n1,"x"y\n',
    'a,b\n1,"x',
    'a,b\n1,x"y\n',
    "a,a\n1,2\n",
    "a,\n1,2\n",
    " ,b\n1,2\n",
    "\na,b\n1,2\n",
    "a,b\n1,2",
    "a,b\n1,2\r",
    "a,b\r1,2\r",
    "a,b\n1\r2,3\n",
    'a,b\n"1" ,2\n',
    'a,b\n "1",2\n',
    'a\n""\n',
    "a,b\n,\n",
    "a\n1\n\n\n2\n",
    '"a","b"\n"1","2"\n',
    "a,b\n1,2\x00\n",
    'a,b\n1,"2"\r\n3,4\r\n',
    'a,b\n1,"2\r\n"\n',
    "a,b\n1,2\n\r\n3,4\n",
    "a,b\n1,2\r\r\n3,4\n",
    'a,b\n"\n',
    "a\n\u2028x\n",
    "a,b\n1,\u00e9\n",
]
alphabet = ["a", "b", ",", '"', "\n", "\r", " ", "1", "\r\n"]
for _ in range(500):
    csv_cases.append("".join(random.choice(alphabet) for _ in range(random.randint(0, 14))))
out["csv"] = [{"text": t, **run_csv(t)} for t in csv_cases]
json.dump(out, open(sys.argv[1], "w"))
print(len(out["json"]), len(out["csv"]))
