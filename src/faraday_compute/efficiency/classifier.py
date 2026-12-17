"""Fixed-depth alternatives for paired, single-token studies only.

Keep the input vocabulary. Project the last state onto the union of the
installed labels and compare exactly two scores for each request.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from time import perf_counter

from .numeric import MixedCalibration, label_ids


@dataclass(frozen=True)
class Head:
    depth: int | str
    ids: tuple[int, ...]

    @classmethod
    def build(cls, request, study, tok):
        if request.classifier_layers is None:
            return None
        if not study.single_token or not request.calibrate or request.distill:
            raise ValueError("Expected a paired single-token classifier")
        ids = sorted({i for spec in study.specs for i in label_ids(tok, spec)})
        return cls(request.classifier_layers, tuple(ids))

    def dimensions(self, total):
        depth = total if self.depth == "all" else self.depth
        if not 1 <= depth <= total:
            raise ValueError("Classifier depth exceeds the model")
        return dict(classifier_layers=depth, total_layers=total, label_count=len(self.ids))

    def metal(self, net):
        import mlx.core as mx
        import mlx.nn as nn

        info = self.dimensions(len(net.model.layers))
        net.model.layers = net.model.layers[: info["classifier_layers"]]
        layer = net.model.embed_tokens if net.args.tie_word_embeddings else net.lm_head
        if getattr(layer, "bias", None) is not None or max(self.ids) >= layer.weight.shape[0]:
            raise ValueError("Expected a compatible label projection")
        small = nn.Linear(layer.weight.shape[1], len(self.ids), bias=False)
        small.weight = mx.take(layer.weight, mx.array(self.ids), axis=0)
        net.lm_head = small
        return info

    def torch(self, net):
        import torch

        info = self.dimensions(len(net.model.layers))
        depth = info["classifier_layers"]
        net.model.layers = net.model.layers[:depth]
        net.config.num_hidden_layers = depth
        if getattr(net.config, "layer_types", None):
            net.config.layer_types = net.config.layer_types[:depth]
        layer = net.get_output_embeddings()
        if layer.bias is not None or max(self.ids) >= layer.weight.shape[0]:
            raise ValueError("Expected a compatible label projection")
        with torch.no_grad():
            small = torch.nn.Linear(
                layer.in_features,
                len(self.ids),
                bias=False,
                device=layer.weight.device,
                dtype=layer.weight.dtype,
            )
            small.weight.copy_(layer.weight[list(self.ids)])
            net.set_output_embeddings(small.eval())
        return info


@dataclass
class Restrict:
    fit: object
    calibrated: bool

    def bind(self, prompts):
        if isinstance(self.fit, MixedCalibration):
            pairs = [self.fit.fits[t].tokens for t in self.fit.tasks]
        else:
            pairs = [self.fit.tokens] * len(prompts)
        if len(pairs) != len(prompts):
            raise ValueError("Missing task labels")
        adjust = self.fit.bind(prompts) if self.calibrated else None

        def select(hidden, scores, indices):
            if adjust is not None:
                scores = adjust(hidden, scores, indices)
            ids = [pairs[i] for i in indices]
            if hasattr(scores, "detach"):
                import torch

                if not torch.isfinite(scores).all().item():
                    raise ValueError("Non-finite classifier scores")
                rows = torch.arange(len(ids), device=scores.device)[:, None]
                cols = torch.tensor(ids, device=scores.device)
                result = torch.full_like(scores, -torch.inf)
            else:
                import mlx.core as mx

                if not mx.isfinite(scores).all().item():
                    raise ValueError("Non-finite classifier scores")
                rows = mx.arange(len(ids))[:, None]
                cols = mx.array(ids)
                result = mx.full(scores.shape, -mx.inf, dtype=scores.dtype)
            result[rows, cols] = scores[rows, cols]
            return result

        return select


def cpu_control(fitted, training, cases):
    """Ablation using only the learned numeric split, with a majority vote per leaf."""
    fits = fitted.fits if isinstance(fitted, MixedCalibration) else {None: fitted}

    def key(row):
        task = row.get("task")
        return task, fits[task].branch(row["input"])

    votes = defaultdict(Counter)
    for row in training:
        votes[key(row)][row["expected"]] += 1
    # Stable lexical tie-break, independent of row order and evaluation answers.
    winners = {leaf: min(counts, key=lambda y: (-counts[y], y)) for leaf, counts in votes.items()}
    start = perf_counter()
    guesses = [winners[key(row)] for row in cases]
    return {"predictions": guesses, "seconds": perf_counter() - start}
