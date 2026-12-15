"""Optional local encoder evidence for a single file of column suggestions."""

import math
import re
from dataclasses import dataclass


def _words(label):
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", label)
    return " ".join(spaced.replace("_", " ").replace("-", " ").lower().split())


@dataclass(frozen=True, slots=True)
class HeaderSimilarity:
    """Add a fixed semantic score to every candidate in an authorized file.

    Supply a trusted local mean-pooling encoder in eval mode and its matching
    right-padding tokenizer. Weight is in decoder logit units per cosine.
    The caller serializes access and is responsible for validating the weight
    against independent examples for the deployed model and task.
    """

    encoder: object
    tokenizer: object
    weight: float

    def __post_init__(self):
        if type(self.weight) not in (int, float) or not 0 < self.weight <= 100:
            raise ValueError("Expected a similarity weight in (0, 100]")

    def _encode(self, labels):
        import torch

        if self.encoder.training or self.tokenizer.padding_side != "right":
            raise ValueError("Use an encoder in eval mode and right padding")
        encoded = self.tokenizer(labels, padding=True, truncation=False, return_tensors="pt")
        mask = encoded["attention_mask"]
        if (
            mask.ndim != 2
            or mask.shape[0] != len(labels)
            or not 1 <= mask.shape[1] <= 128
            or encoded["input_ids"].shape != mask.shape
            or not ((mask == 0) | (mask == 1)).all()
            or not mask[:, 0].all()
        ):
            raise ValueError("Invalid or oversized tokenized header")
        # Bound total work with the file limits before building a padded batch.
        tokens = {k: v.to(self.encoder.device) for k, v in encoded.items()}
        hidden = self.encoder(**tokens).last_hidden_state
        if hidden.ndim != 3 or hidden.shape[:2] != mask.shape or hidden.shape[2] == 0:
            raise ValueError("Unexpected header embedding dimensions")
        pooled = (hidden.float() * tokens["attention_mask"].unsqueeze(-1)).sum(dim=1)
        norms = pooled.norm(dim=-1, keepdim=True)
        if not (torch.isfinite(norms) & (norms > 0)).all():
            raise ValueError("Invalid header embedding")
        return pooled / norms

    def _adjust(self, groups, scores):
        import torch

        # Keep names and positions for each task separate, even if spellings
        # coincide. No parsed prompts, row values, cross-file cache or routing.
        texts = []
        for targets, examples, names in groups:
            texts.extend(targets)
            texts.extend(examples)
            texts.extend(_words(n) for n in names)
        output = []
        with torch.inference_mode():
            vectors = self._encode(texts)
            start = 0
            for (targets, _, names), source in zip(groups, scores, strict=True):
                width = len(targets)
                middle = start + width
                end = middle + width
                refs = (vectors[start:middle] + vectors[middle:end]) / 2
                start = end + len(names)
                similarity = (vectors[end:start] @ refs.T).tolist()
                combined = {}
                for name, row in zip(names, similarity, strict=True):
                    original = source[name]
                    if not all(math.isfinite(x) for x in row):
                        raise ValueError("Invalid header similarity")
                    combined[name] = [
                        value + self.weight * delta
                        for value, delta in zip(original[:-1], row, strict=True)
                    ] + [original[-1]]
                output.append(combined)
        return output
