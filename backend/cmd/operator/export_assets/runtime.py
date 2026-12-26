"""Portable lesson runtime. This file is exported intact; it needs only Python's stdlib."""

import argparse
import hashlib
import json
from pathlib import Path


def content_digest(value: dict) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def verify_bundle(bundle: dict) -> dict:
    content = bundle["content"]
    if content.get("schema_version") != 1:
        raise ValueError("Unsupported bundle schema")
    if content_digest(content) != bundle["digest"]:
        raise ValueError("Bundle digest mismatch")
    return content


def matching_lessons(bundle: dict, workflow: str, scope: dict[str, str]) -> list[dict]:
    content = verify_bundle(bundle)
    if content["workflow"] != workflow:
        raise ValueError("Bundle belongs to a different workflow")
    return [
        lesson
        for lesson in content["lessons"]
        if all(scope.get(key) == value for key, value in lesson["scope"].items())
    ]


def build_messages(
    bundle: dict,
    workflow: str,
    scope: dict[str, str],
    user_input: str,
    system_prompt: str,
    reference_context: str = "",
    use_lessons: bool = True,
) -> list[dict]:
    lessons = matching_lessons(bundle, workflow, scope)
    instructions = system_prompt
    if reference_context:
        instructions += "\n\nReference information:\n" + reference_context
    if use_lessons and lessons:
        guidance = [{"key": item["key"], "lesson": item["lesson"]} for item in lessons]
        instructions += "\n\nApproved company guidance for this request:\n" + json.dumps(guidance)
    # Both evaluation arms receive identical task, reference information and scope.
    request = json.dumps({"scope": scope, "request": user_input}, ensure_ascii=False)
    return [{"role": "system", "content": instructions}, {"role": "user", "content": request}]


def main() -> int:
    parser = argparse.ArgumentParser(description="Use an owned bundle without a Faraday service")
    parser.add_argument("--bundle", type=Path, default=Path(__file__).with_name("bundle.json"))
    parser.add_argument("--workflow", required=True)
    parser.add_argument("--scope", required=True, help="Explicit JSON object from the application")
    parser.add_argument("--input")
    parser.add_argument("--system-prompt", default="Apply the supplied company guidance.")
    args = parser.parse_args()
    bundle = json.loads(args.bundle.read_text())
    scope = json.loads(args.scope)
    if not isinstance(scope, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in scope.items()
    ):
        parser.error("scope must be an object of string values")
    if args.input is None:
        result = {"lessons": matching_lessons(bundle, args.workflow, scope)}
    else:
        result = {
            "messages": build_messages(bundle, args.workflow, scope, args.input, args.system_prompt)
        }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
