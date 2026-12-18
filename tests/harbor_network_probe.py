"""Run the reference worker with connection checks installed before the first import."""

import runpy
import sys

if __name__ == "__main__":
    attempts = []

    def block_network(event, args):
        if event in {"socket.connect", "socket.getaddrinfo"}:
            attempts.append(event)
            raise AssertionError("Unexpected connection in a reference worker")

    sys.addaudithook(block_network)
    # Exercise pricing even on platforms where Harbor imports LiteLLM lazily.
    # Its native client bypasses socket hooks. The source distinguishes offline
    # startup from a failed or pending download that also uses the bundled file.
    from litellm.litellm_core_utils.get_model_cost_map import get_model_cost_map_source_info

    runpy.run_module("faraday_compute.harbor_worker", run_name="__main__")
    info = get_model_cost_map_source_info()
    assert info["source"] == "local" and info["is_env_forced"] and info["url"] is None
    assert not attempts, attempts
