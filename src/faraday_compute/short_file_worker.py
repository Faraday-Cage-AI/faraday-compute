"""Single-device worker for short, repeated text instructions on a trusted local model."""

from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import perf_counter

from .packed_inference import PackedResult, generate_packed

_CONTEXT = 640
_OUTPUT = 32


@dataclass(frozen=True, slots=True)
class FileRun:
    result: PackedResult
    elapsed_seconds: float
    input_tokens: int
    output_tokens: int
    cached_tokens: int | None

    @property
    def uncached_tokens(self) -> int | None:
        if self.cached_tokens is None:
            return None
        return self.input_tokens - self.cached_tokens


class ShortFileWorker:
    """Keep one engine resident for serial calls inside one authorized workload.

    Requires a dedicated, offline vLLM process. Use a trusted, pre-staged local
    snapshot. The caller controls tenancy, GPU lifetime and resource admission.
    """

    def __init__(self, model_path: Path, *, small_blocks: bool = True):
        if type(small_blocks) is not bool:
            raise ValueError("Expected a boolean cache setting")
        if (
            not isinstance(model_path, Path)
            or not model_path.is_absolute()
            or not model_path.is_dir()
        ):
            raise ValueError("Supply an absolute local model directory")
        path = model_path.resolve(strict=True)
        start = perf_counter()
        from vllm import LLM

        self._engine = LLM(
            model=str(path),
            tensor_parallel_size=1,
            trust_remote_code=False,
            max_model_len=_CONTEXT,
            max_num_seqs=96,
            max_num_batched_tokens=8192,
            language_model_only=True,
            enable_prefix_caching=True,
            enforce_eager=True,
            disable_log_stats=True,
            gpu_memory_utilization=0.92,
            seed=1729,
            **({"block_size": 16} if small_blocks else {}),
        )
        self.startup_seconds = perf_counter() - start
        self._lock = Lock()

    def run(self, conversations: list[list[dict[str, str]]]) -> FileRun:
        """Generate one file. Inspect every finish status and validate answers before use.

        Elapsed time excludes time waiting for the engine lock. A fresh cache salt
        is chosen for each call by generate_packed, even on a warm engine.
        """
        with self._lock:
            start = perf_counter()
            result = generate_packed(
                self._engine,
                conversations,
                context_limit=_CONTEXT,
                max_tokens=_OUTPUT,
                width=128,
            )
            elapsed = perf_counter() - start
        cached = 0
        complete = True
        for row in result.rows:
            count = row.cached_tokens
            if count is None:
                complete = False
            elif type(count) is not int or not 0 <= count <= row.input_tokens:
                raise ValueError("Invalid prefix cache accounting")
            else:
                cached += count
        return FileRun(
            result=result,
            elapsed_seconds=elapsed,
            input_tokens=sum(r.input_tokens for r in result.rows),
            output_tokens=sum(r.output_tokens for r in result.rows),
            cached_tokens=cached if complete else None,
        )
