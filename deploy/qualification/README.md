# GPU qualification

Run the same synthetic order experiment inside an isolated, single-GPU job. A successful run
confirms the training and reload path. It does not qualify a model to make shipping decisions.

* Stage Qwen/Qwen3-4B at revision `1cfa9a7208912126459214e8b04321603b3df60c` in
  `MODEL_DIR` (default `/opt/ml/input/data/model`). Verify file hashes during staging.
  Use Python 3.12 with the training image's Torch, PEFT and Transformers versions.
* Supply a new, empty `RESULT_DIR` (default `/opt/ml/model`). Give the job one BF16 GPU,
  disable network access during the worker run, and keep credentials in the control plane.
  Check the live rate and reserve the job cost before provisioning. Set a provider-side
  deadline and confirm termination after collecting outputs. The process alarm alone cannot
  release a GPU.
* Run `python deploy/qualification/gpu.py` in the cloud job. It makes no provider calls.
  Training uses 256 examples, four passes and rank 8. The worker selects an epoch on 48
  validation orders, reloads the saved adapter onto a newly loaded base and scores both
  configurations on the same 96 unseen orders. The eight warmup orders are separate.
* Archive the contents of the output directory as gzip-compressed tar. Verify the archive in
  a separate trusted job at the same revision with
  `python -m deploy.qualification.verify model.tar.gz`. Keep the job receipt, input digests
  and archive digest in private storage. The verifier checks consistency. It cannot prove
  who produced a file. Check the provider job and storage identity separately.

The output limit is five tokens including the stop token. A truncated answer counts as
invalid and incorrect. Always report invalid outputs and false releases alongside exact
match. A strict-format failure cannot establish the base model's reasoning quality.
Latency is warm, single-request model time including tokenization and decoding. Separate
queue time, startup, training and shutdown from that figure. No endpoint remains running.
