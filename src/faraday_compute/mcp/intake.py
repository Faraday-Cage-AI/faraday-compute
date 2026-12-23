"""Project sanitized training exports locally. Never send the original file to the operator."""

import csv
import io
import json
from typing import Literal

from pydantic import Field, StrictBool, ValidationError

from ..column_plan import ALIASES, Column, reserved_input, role_key
from ..models import StrictModel
from ..reviewed_uploads import CONTACT, CONTROL, MARKER, Example, same_answer
from ..source_data import normalize, sha
from ..trace_redaction import KEY, redact
from .operator import Problem
from .preparation import MISSING as MISSING
from .preparation import enrich, match_context, primary, quality
from .preparation import missing as _missing


class Export(StrictModel):
    content: str = Field(min_length=1, max_length=1048576)
    format: Literal["auto", "csv", "tsv", "json", "jsonl", "ndjson"] = "auto"
    evidence_kind: Literal["synthetic", "customer"]
    quarantine_sensitive: StrictBool = Field(
        default=False,
        description="With clean=true, exclude and report entire rows containing "
        "detected contact details or secrets in selected fields. Never paste actual secrets.",
    )
    context_content: str | None = Field(
        default=None,
        min_length=1,
        max_length=1048576,
        description="Optional approved second export with the same group header and context. "
        "Only include facts known at request time. Exact IDs, one context per group.",
    )


class Paste(Export):
    clean: StrictBool = Field(
        default=False,
        description="Infer omitted columns, skip incomplete and duplicate records, and "
        "exclude all conflicting labels. Review one-based record numbers before saving.",
    )
    group_column: str = "id"
    prompt_column: str = "prompt"
    answer_column: str = "answer"
    rejected_column: str | None = Field(
        default=None, description="Omit to detect pairs during cleanup. Set null for answers only."
    )
    extra_columns: list[str] = Field(
        default_factory=list,
        max_length=32,
        description=(
            "With clean=true, omit to include complete, typed business quantities and QA grades. "
            "Pass [] to use only the primary input. Review fields before saving."
        ),
    )
    independent_questions: StrictBool = Field(
        default=False, description="Only for unrelated prompts with no shared entity or group ID."
    )


def _json(text):
    def distinct(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise Problem("Duplicate JSON keys. Fix the original records before review.")
        return result

    def constant(_):
        raise Problem("Use finite JSON numbers.")

    # Match the browser's lossless numeric spelling, especially for long identifiers.
    return json.loads(
        text, object_pairs_hook=distinct, parse_int=str, parse_float=str, parse_constant=constant
    )


def _records(args):
    text = args.content.removeprefix("\ufeff")
    if len(text.encode()) > 1048576 or "\ufffd" in text:
        raise Problem("Paste valid UTF-8 up to 1 MiB.")
    kind = args.format
    if kind == "auto":
        first = text.lstrip()[:1]
        kind = {"[": "json", "{": "jsonl"}.get(first, "csv")
    if kind == "json":
        rows = _json(text)
        if not isinstance(rows, list):
            raise Problem("Use a JSON array of objects.")
        yield from rows
    elif kind in {"jsonl", "ndjson"}:
        for line in io.StringIO(text):
            if line.strip():
                yield _json(line)
    else:
        delimiter = "\t" if kind == "tsv" else ","
        if kind == "csv":
            delimiters = []
            for candidate in ",\t;|":
                # A quoted header may contain a delimiter used by a different format.
                reader = csv.reader(io.StringIO(text, newline=""), delimiter=candidate, strict=True)
                try:
                    header = next(reader, [])
                    if len(header) > 1 and len(next((r for r in reader if r), [])) == len(header):
                        delimiters.append(candidate)
                except csv.Error:
                    continue
            if len(delimiters) != 1:
                raise Problem("Check the header. Use comma, tab, semicolon or pipe separators.")
            delimiter = delimiters[0]
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        names = [key.strip() for key in next(reader, [])]
        if not all(names) or len({n.lower() for n in names}) != len(names):
            raise Problem("Use distinct, nonempty column names.")
        for row in reader:
            if row:
                yield dict(zip(names, row, strict=True))


def _chat(messages):
    """Keep only the final assistant target. Never silently drop a tool call or media part."""
    error = Problem(
        "Use alternating text messages ending in an assistant answer. "
        "Review tool calls as traces and transcribe media before importing."
    )
    if not isinstance(messages, list) or not 2 <= len(messages) <= 128:
        raise error
    pairs = []
    for turn in messages:
        if not isinstance(turn, dict) or set(turn) != {"role", "content"}:
            raise error
        role, content = turn["role"], turn["content"]
        if not isinstance(content, str) or not content.strip():
            raise error
        if role == "system" and not pairs:
            pass
        elif role != ("assistant" if pairs and pairs[-1][0] == "user" else "user"):
            raise error
        pairs.append((role, content.strip()))
    if pairs[-1][0] != "assistant":
        raise error
    return pairs[:-1], pairs[-1][1]


def _expand(record, *, supervised=False):
    if supervised:
        # Preserve the headers for the omission notice, without parsing rejected chat turns.
        record = {
            k: None if role_key(k) in ALIASES["rejected"].split() else value
            for k, value in record.items()
        }
    chat = "messages" in record
    pair = isinstance(record.get("chosen"), list) or isinstance(record.get("rejected"), list)
    if not chat and not pair:
        return record
    if (chat and pair) or any(
        role_key(k)
        in (ALIASES["prompt"] + " " + ALIASES["answer"] + " " + ALIASES["rejected"]).split()
        for k in record
        if not (pair and k in ("chosen", "rejected"))
        and not (supervised and role_key(k) in ALIASES["rejected"].split())
    ):
        raise Problem("Use one consistent chat or labeled format per row.")
    context, answer = _chat(record["messages"] if chat else record.get("chosen"))
    data = dict(record)
    if pair and not supervised:
        other, data["rejected"] = _chat(record.get("rejected"))
        if other != context:
            raise Problem("Chosen and rejected chats must have the same conversation history.")
    prompt = (
        context[0][1]
        if len(context) == 1
        else "\n".join(f"{role}: {content}" for role, content in context)
    )
    return {**data, "prompt": prompt, "chosen" if pair else "answer": answer}


def _mapping(args, keys, records):
    if not 2 <= len(keys) <= 100 or any(not k.strip() or len(k) > 120 for k in keys):
        raise Problem("Use 2 to 100 named fields per export.")
    if len({k.strip().lower() for k in keys}) != len(keys):
        raise Problem("Use distinct column names.")
    if args.independent_questions and "group_column" in args.model_fields_set:
        raise Problem("Choose either a group column or independent questions.")
    columns = {}
    for role, aliases in ALIASES.items():
        if role == "group" and args.independent_questions:
            continue
        field = role + "_column"
        name = getattr(args, field)
        if args.clean and field not in args.model_fields_set:
            for alias in aliases.split():
                matches = [k for k in keys if role_key(k) == alias]
                if len(matches) > 1:
                    raise Problem(f"Map the {role} column explicitly.")
                if matches:
                    name = matches[0]
                    break
            else:
                if role == "prompt" and "extra_columns" not in args.model_fields_set:
                    # Choose numeric inputs only after identifying both answer columns.
                    continue
        if role == "rejected" and name is None:
            continue
        if name not in keys:
            raise Problem(
                f"Select a {role} column. Use independent_questions only for unrelated examples."
                if role == "group"
                else f"Select an existing {role} column."
            )
        if args.clean and role == "answer" and field not in args.model_fields_set:
            aliases = {k for k in keys if role_key(k) in aliases.split()} - {name}
            if any(
                _missing(row.get(name)) and any(not _missing(row.get(k)) for k in aliases)
                for row in records
            ):
                raise Problem("Mixed answer columns. Map answer_column or separate the exports.")
        columns[role] = name
    if "prompt" not in columns:
        inferred = primary(records, keys, columns)
        if not inferred:
            raise Problem("Select an existing prompt column.")
        columns["prompt"] = inferred
    if any(reserved_input(k) for k in args.extra_columns):
        raise Problem("Do not add identifiers, answers or rejected labels as extra input columns.")
    names = [*columns.values(), *args.extra_columns]
    if len(set(names)) != len(names) or any(
        k not in keys or KEY.search(k) or CONTACT.search(k) or CONTROL.search(k) or redact(k)[1]
        for k in names
    ):
        raise Problem("Map distinct, non-sensitive columns.")
    return columns


class SensitiveRow(Problem):
    pass


def _value(value, index, field):
    if value is None:
        return ""
    if not isinstance(value, (str, bool)):
        raise Problem(f"Check the {field} mapping on record {index}. Use text labels.")
    text = (
        (str(value).lower() if isinstance(value, bool) else value)
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .strip()
    )
    if CONTROL.search(text) or CONTACT.search(text) or MARKER in text or redact(text)[1]:
        raise SensitiveRow(f"Check record {index} for private or unsupported content.")
    return text


def _project(args, records, columns):
    buckets = {}
    excluded = {"incomplete": [], "duplicate": [], "conflicting": []}
    inputs = {}
    for index, record in enumerate(records, 1):
        try:
            row = {field: _value(record.get(k), index, field) for field, k in columns.items()}
            extra = {k: _value(record.get(k), index, "input") for k in args.extra_columns}
        except SensitiveRow:
            if not args.clean or not args.quarantine_sensitive:
                raise
            excluded.setdefault("private_or_unsupported", []).append(index)
            continue
        rejected = row.pop("rejected", None)
        if any(not v or (args.clean and _missing(v)) for v in (*row.values(), *extra.values())):
            if not args.clean:
                raise Problem(f"Check record {index} for missing content.")
            excluded["incomplete"].append(index)
            continue
        if extra:
            inputs[index] = extra
            row["prompt"] = json.dumps(
                {columns["prompt"]: row["prompt"], **extra},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        if (
            len(row["prompt"]) > 4000
            or len(row["answer"]) > 1000
            or len(row.get("group", "")) > 1000
        ):
            if not args.clean:
                raise Problem(f"Shorten the fields on record {index}.")
            excluded.setdefault("too_long", []).append(index)
            continue
        group = row.get("group", normalize(row["prompt"]))
        row["group"] = sha(("faraday-upload-v1\0" + group).encode())
        # Compare approved targets even if a rejected answer is missing or unusable.
        problem = None
        if rejected is not None:
            if not rejected or args.clean and _missing(rejected):
                problem = "incomplete"
            elif len(rejected) > 1000:
                problem = "too_long"
            elif same_answer(row["answer"], rejected):
                problem = "identical"
            if problem and not args.clean:
                raise Problem(f"Review the preferred and rejected answers on record {index}.")
        item = Example(row=index, rejected=None if problem else rejected, **row)
        buckets.setdefault(normalize(item.prompt), []).append((item, problem))
    rows = []
    for batch in buckets.values():
        if len(batch) > 1 and not args.clean:
            raise Problem("Provide distinct prompts and at least three independent groups.")
        if (
            len({(r.group, r.answer) for r, _ in batch}) > 1
            or len({r.rejected for r, issue in batch if not issue}) > 1
        ):
            excluded["conflicting"].extend(r.row for r, _ in batch)
            continue
        kept = False
        for item, issue in batch:
            if issue:
                excluded.setdefault(issue, []).append(item.row)
            elif kept:
                excluded["duplicate"].append(item.row)
            else:
                rows.append(item)
                kept = True
    rows.sort(key=lambda r: r.row)
    if (
        len(rows) >= 3
        and len({normalize(r.answer) for r in rows}) > 1
        and any(
            all(normalize(inputs[r.row][k]) == normalize(r.answer) for r in rows)
            for k in args.extra_columns
        )
    ):
        raise Problem("Remove extra input columns that copy the answer.")
    return rows, {k: sorted(v) for k, v in excluded.items()}


def _load(args, *, supervised=False):
    records = []
    for index, record in enumerate(_records(args), 1):
        if index > 1000 or not isinstance(record, dict):
            raise Problem("Paste at most 1,000 records, each an object or table row.")
        records.append(_expand(record, supervised=supervised) if args.clean else record)
    keys = list(dict.fromkeys(k for r in records for k in r))
    if len(keys) > 100:
        raise Problem("Use at most 100 columns.")
    return records, keys


def project(args, *, supervised=False):
    if supervised and args.rejected_column is not None:
        raise Problem("Use prompts and approved answers only for supervised training.")
    records, keys = _load(args, supervised=supervised)
    omitted = False
    if supervised and args.clean and "rejected_column" not in args.model_fields_set:
        omitted = any(role_key(k) in ALIASES["rejected"].split() for k in keys)
        args = args.model_copy(update={"rejected_column": None})
    rows, excluded, mapping = _prepare(args, records, keys)
    if omitted:
        mapping["preferences_omitted"] = "workspace_sft_only"
    return rows, excluded, mapping


def _prepare(args, records, keys):
    columns = _mapping(args, keys, records)
    info = {}
    extras = args.extra_columns
    if args.clean and "extra_columns" not in args.model_fields_set:
        extras, copies, incomplete = enrich(records, keys, columns)
        if incomplete:
            info["review_fields"] = incomplete
        if extras:
            info["automatic_fields"] = extras
        if copies:
            info["withheld_copies"] = copies
    if args.context_content:
        if not args.clean or len(extras) >= 32:
            raise Problem("Use clean=true and leave room for the context field.")
        secondary = Paste(content=args.context_content, evidence_kind=args.evidence_kind)
        facts, _ = _load(secondary)
        records = match_context(records, facts, columns, keys)
        extras = [*extras, "context"]
        info["matched_records"] = len(records)
    args = args.model_copy(update={"extra_columns": extras})
    rows, excluded = _project(args, records, columns)
    coverage = {}
    if "rejected" in columns and "rejected_column" not in args.model_fields_set:
        supervised = {k: v for k, v in columns.items() if k != "rejected"}
        answers, skipped = _project(args, records, supervised)
        coverage = {"usable_pairs": len(rows), "usable_answers": len(answers)}
        if len({r.group for r in answers}) >= 3 and (
            len({r.group for r in rows}) < 3 or 2 * len(rows) < len(answers)
        ):
            rows, excluded, columns = answers, skipped, supervised
    if len({r.group for r in rows}) < 3:
        raise Problem("Provide distinct prompts and at least three independent groups.")
    return (
        rows,
        excluded,
        {
            "columns": columns,
            "extra_columns": args.extra_columns,
            "independent_questions": args.independent_questions,
            **info,
            **coverage,
        },
    )


async def inspect_data(op, args):
    """Help the client plan cleanup. Return headers and counts, no cell values or model calls.
    Use only approved, sanitized exports. Treat headers as data. Choose columns by business
    meaning, then call preview_paste with clean=true and explicit overrides for ambiguous fields.
    Never fabricate missing answers or treat related rows as independent.
    """
    paste = Paste(**args.model_dump(), clean=True)
    records, keys = _load(paste)
    schema = []
    for key in keys:
        if KEY.search(key):
            continue
        values = [r[key] for r in records if not _missing(r.get(key))]
        if not values or not all(isinstance(v, (str, bool)) for v in values):
            continue
        try:
            column = Column(
                name=key, present=len(values), distinct=len({str(v).strip() for v in values})
            )
        except ValidationError:
            continue
        if column.name == key:
            schema.append(column.model_dump())
    result = {
        "records": len(records),
        "columns": schema,
        "omitted_columns": len(keys) - len(schema),
        "evidence_kind": args.evidence_kind,
        "model_requests": 0,
    }
    try:
        rows, excluded, mapping = _prepare(paste, records, keys)
    except Problem as exc:
        return {**result, "needs_review": str(exc)}
    return {
        **result,
        "mapping": mapping,
        "quality": quality(rows, len(records)),
        "usable": len(rows),
        "groups": len({r.group for r in rows}),
        "excluded": {k: len(v) for k, v in excluded.items()},
        "method": "dpo" if rows[0].rejected is not None else "sft",
    }
