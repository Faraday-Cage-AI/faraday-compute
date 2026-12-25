# MCP service map

Run the existing stdio bridge with `FARADAY_URL` set to the Go operator origin,
`FARADAY_API_TOKEN` from that installation and `FARADAY_WORKSPACE` set to the
workspace ID or `home`. Leave `FARADAY_MCP_MAX_HOLD_USD` unset to disable paid
starts. Use the development or MCP dependencies and run
`python -m faraday_compute.mcp`. No second origin or automatic retry of a
write is involved.

The bridge owns tool discovery, input schemas, target selection, session
checks, redaction and one-use approvals. Discovery describes the bridge, so
a listed tool can still require an unavailable service. The table maps each
tool once to its service or remaining dependency. **Go** indicates a wired
HTTP path, **Bridge** indicates local work after authentication, **Partial**
names the supported subset, and **Pending** needs further Go implementation.
The six directory tools use the account bridge. The standalone data preview
server stays offline and the private socket uses its own allowlist.

| Service or dependency | State | Tools |
| --- | --- | --- |
| Session and local projections | Bridge | capabilities inspect_data review_data estimate_serving_cost train_table_model predict_table |
| Local preview, optional workspace policy and media directory | Partial | preview_paste preview_media |
| Workspace directory and membership | Go | list_workspaces list_workspace_members preview_workspace_change apply_workspace_change |
| Workspace budget | Go | preview_workspace_budget apply_workspace_budget |
| Verified datasets, snapshots and environments (MCP summary fields only) | Partial | workspace |
| Synthetic data with bridge-side wording tests | Go | preview_synthetic |
| Traces | Go | list_traces |
| Inference endpoints and receipts | Go | list_endpoints inference_status |
| Single and sequential inference, no packed batches | Partial | quote_inference start_inference |
| Shared and monthly balances, no storage or session details | Partial | list_budgets |
| Target discovery and unconfigured catalog, no active controller | Partial | list_compute_targets training_catalog |
| Guidance depends on the selected workflow | Partial | next_step |
| Managed controller, capacity and admission | Pending | verify_compute_connection quote_training start_training training_status stop_training training_metrics |
| Checkpoint reviews and trained model lookup | Pending | quote_checkpoint_transfer checkpoint_status transfer_checkpoint |
| Model registry, comparisons and serving | Pending | list_models model_status compare_models compare_base quote_recheck quote_serving start_serving start_recheck monitor_release |
| Inference discovery, readiness and monitoring | Pending | find_open_models endpoint_readiness monitor_inference |
| Budget hold pages | Pending | list_compute_holds list_request_holds |
| Inference answer checks | Pending | try_answer_checks preview_answer_checks save_answer_checks |
| Practice data and reviewed uploads | Pending | preview_record_practice save_data check_dataset preview_training_variants save_training_variants preview_follow_ups save_follow_ups |
| CPU trials and revisions | Pending | train_cpu_trial retain_evaluation preview_cpu_revision save_cpu_revision |
| Local adapter jobs | Pending | local_lora_status quote_local_lora start_local_lora stop_local_lora select_local_lora predict_local_lora evaluate_local_lora |
| Inference studies and local classifiers | Pending | compare_inference_runs inference_study quote_local_documents predict_document_batch quote_local_classifier quote_inference_study predict_distilled_batch start_local_documents start_local_classifier start_inference_study |
| Inference study heads and replay | Pending | list_compiled_models predict_compiled_model predict_compiled_batch compare_serving_replay compare_serving_capacity |
| Trace environments and verification | Pending | preview_trace_environment build_trace_environment environment_status verify_environment |
| Benchmark reports and training history | Pending | task_economics cost_plan plan_benchmark benchmark_status compare_results list_runs start_benchmark stop_benchmark preview_regrade save_regrade |
| Prompt comparisons | Pending | list_prompt_reviews compare_saved_reviews |
| Improvement drafts and runs | Pending | preview_improvement_draft save_improvement_draft improvement_drafts preview_improvement improvement_status inspect_improvement_case preview_checkpoint_prediction preview_final_test final_test_status start_improvement predict_checkpoint start_final_test |

With a disposable Postgres URL in `FARADAY_TEST_DATABASE_URL` and the project
environment on PATH, run `go test -race ./cmd/operator -run TestMCP` in
`backend` and `pytest tests/operator_contract.py -k mcp` from the repository
root. The stdio test uses a loopback provider. It verifies synthetic training
data and a refused managed quote on an unconfigured installation. A successful
managed training quote still requires the controller and prepare route.
