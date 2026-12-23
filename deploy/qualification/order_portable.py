"""Translate the pinned Qwen3 study adapter into Studio's explicit target format.

No implicit extensions to the importer. Bind both the source pair and the
translated config, keep the original tensor bytes, and check the actual base
layout on the isolated worker before doing a merge.
"""

import base64
import hashlib
import json

WEIGHTS = "c9ff4d376f1d7b9b5f017e0c4dd26701ea27a0a2a520553f97d2050912e6177c"
SOURCE_CONFIG = "5a210e03d0d177fc1f762d21cc77835de1d2e4a9704274f1803c9a2bbc53d8a2"
CONFIG = "37342210776ab88b5315f5d1ef50975ab771170fbc55ff0927ae3a4cd228c6c3"
RECEIPT = "c452d96d09d22067325a05b8d8459249244ccb8a8bfc362ee7fa0602f6c926ca"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _expand(config):
    if (
        config["layers_to_transform"] != list(range(28, 36))
        or sorted(config["target_modules"]) != ["q_proj", "v_proj"]
        or config["r"] != 8
        or config["lora_alpha"] != 16
    ):
        raise ValueError("Unexpected adapter layout")
    normalized = config.copy()
    normalized["base_model_name_or_path"] = None
    normalized["target_modules"] = [
        f"model.layers.{layer}.self_attn.{projection}_proj"
        for layer in normalized.pop("layers_to_transform")
        for projection in ("q", "v")
    ]
    return normalized


def portable(blob):
    if _sha(blob) != RECEIPT:
        raise ValueError("Unverified study result")
    fit = json.loads(blob)["training"]["v1"]
    data = base64.b64decode(fit["weights"], validate=True)
    if _sha(data) != WEIGHTS or _sha(fit["config"].encode()) != SOURCE_CONFIG:
        raise ValueError("Unverified study files")
    normalized = _expand(json.loads(fit["config"]))
    raw = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
    if _sha(raw) != CONFIG:
        raise ValueError("Unexpected portable metadata")
    return {"adapter_model.safetensors": data, "adapter_config.json": raw}
