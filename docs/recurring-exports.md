# Check a recurring export locally

When a workflow always uses the same arithmetic, try a reviewed mapping as a
baseline alongside a model. This example runs offline on a CPU. It infers which
columns fill each role for one of four fixed rules.

| Workflow | Calculation | Yes when |
| --- | --- | --- |
| repair | required − completed | more work remains |
| shipment | ordered − shipped cartons × units per carton | units are still due |
| inspection | flags − overturned flags | remaining flags exceed the permitted count |
| parts | max(0, required − available − usable returns) | there is a shortage |

Split the data before calibration. Use reviewed examples from one schema and
reserve different records for evaluation. Include several distinct examples,
zero and nonzero answers, and varied distractor values. Three rows is the
minimum. An ambiguous mapping requires more evidence.

Save the following example as `reviewed.jsonl`.

```jsonl
{"id":"A","fields":{"done":3,"order":8,"line":7},"units":5,"yes":true}
{"id":"B","fields":{"done":4,"order":4,"line":7},"units":0,"yes":false}
{"id":"C","fields":{"done":9,"order":21,"line":7},"units":12,"yes":true}
```

Run `python examples/learn_export_mapping.py repair reviewed.jsonl`.
Review the proposed columns, ignored fields, units and formula with the process
owner. Check that the columns keep the same meaning across files. The digest
binds a proposal to the exact calibration file and rule. It cannot verify
business meaning or authenticate a reviewer.

Save new records as `new.jsonl`.

```jsonl
{"id":"D","fields":{"order":9,"line":99,"done":5}}
```

After review, use the printed digest.

```sh
python examples/learn_export_mapping.py repair reviewed.jsonl \
  --apply new.jsonl --approved-digest "REPLACE_WITH_REVIEWED_DIGEST"
```

The result for D is four units and a yes decision. Column order can change.
Missing, extra or repeated fields, inconsistent quantities, and overlapping
identifiers stop the whole file. The example expects two to sixteen named,
nonnegative integer quantity fields per record. It holds the file in memory.
Use modest sample files. A change to units or field meaning under the same
names can pass this check. Revalidate on fresh labeled examples after every
source change.

Compare exact outcomes on the reserved cases and include the time spent
reviewing and maintaining the mapping in the cost per correct result.
A successful mapping applies only to the reviewed export. Free-form records
and unseen schemas need independent evaluation.
