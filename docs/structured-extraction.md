# Cost per correct record

Compare complete records from multiple extraction models on identical public prompts. The
[offline evaluator](../examples/structured_extraction.py) exports requests without annotations
and scores saved responses. It never contacts a provider, launches compute or changes a release.

## Reproduce the sample

Use Python 3.11 or later. The commands below fetch the public test data into an ignored directory.
The [Schema-Guided Dialogue dataset](https://github.com/google-research-datasets/dstc8-schema-guided-dialogue)
is distributed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
Keep the source attribution and applicable license with any exported data you share.

```sh
mkdir -p .faraday/sgd
git init -q .faraday/sgd/source
git -C .faraday/sgd/source fetch --depth=1 \
  https://github.com/google-research-datasets/dstc8-schema-guided-dialogue.git \
  e852981ae34990f4358979625854259302feaa78
git -C .faraday/sgd/source checkout FETCH_HEAD -- test
python examples/structured_extraction.py .faraday/sgd/source/test \
  --export .faraday/sgd/prompts.jsonl
```

The script checks the schema, prompt and answer hashes. It takes 250 conversations from the
4,201 test dialogues using Python's seeded sample on sorted dialogue IDs. Seed 3396 was the
first nonnegative seed matching the target counts of 18 domains and 2,901 user frames. A
frame represents a service at one turn. A message can have multiple frames. Selection used
these counts, without model responses or field values.

## Collect results

Use a separate output file per model. Send just the prompt from each input row to your approved
runner. The service list is supplied as context. Keep the same text for every candidate.
Record the exact model revision, provider, reasoning mode, output limit, batch size and
timing separately. Choose settings and an accuracy floor before seeing test scores.
Development work belongs on a separate split.

Write one JSON object per line. Copy the input ID and prompt hash. Save the model's original
text in `result`, including any syntax errors. For example, a successful return might look
like this with the real ID and hash substituted.

```json
{"id":"sample","prompt_sha256":"replace-with-exported-hash","complete":true,"result":"{\"Shipping\":{\"city\":\"Salem\"}}","cost_usd":"0.00008"}
```

A failed or truncated response needs a row too. Use `complete: false` and supply an empty
string if there is no output. Put the combined cost of all attempts for that case in
`cost_usd` as a decimal string, or use null for unknown charges. Allocate the cost of
a shared batch once across its requests and document the allocation. Do not replace missing
costs with zero or mix active GPU timing with end-to-end bills.

```sh
python examples/structured_extraction.py .faraday/sgd/source/test \
  --score .faraday/sgd/results.jsonl
```

## Interpret the report

The task uses one request per conversation through its final user message. For each service,
the last user frame defines the reference. The raw score requires every service and every
slot to match, without extra fields. A value may match any listed reference alias after
case folding and whitespace normalization. Numbers must be strings. Malformed JSON, duplicate
keys, missing services and incomplete responses fail. A missing, duplicate or mismatched
request invalidates the comparison.

The second score applies a fixed filter to the same output, retaining only known services,
their input fields and valid categorical choices or explicit indifference. It removes nulls.
It never reads the expected answer. Check the number of records fixed and broken before
considering a filter for an actual use case. This is an offline experiment. Unexpected
fields in live workflows may need human review.

For each arm, cost per 1,000 correct records equals 1,000 times the complete inference spend
divided by the number of correct records. Zero correct records or any unknown charge leaves
this metric unavailable. The score excludes any unreported review, hosting and retry expenses.
Use it alongside accuracy and critical errors. A lower cost per success alone cannot establish
production readiness.

The sample size was informed by [Interlock's structured extraction study](https://getinterlock.ai/case-studies/structured-extraction).
Their exact sample and full protocol are unavailable here. This independent final-record
metric differs from the official per-turn state-tracking evaluation. Scores on different
sets or costs per turn and per conversation cannot be used to claim a head-to-head win.
