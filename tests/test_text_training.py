import pytest

from faraday_compute.text_training import preference_rows, supervised_rows


class ThinkingTokenizer:
    chat_template = True
    eos_token_id = 9

    def apply_chat_template(self, messages, **kwargs):
        self.options = kwargs
        # A Qwen-style template adds a closing thinking block in non-thinking mode.
        return [1, 2, 3] if kwargs.get("enable_thinking") is False else [1]

    def __call__(self, text, **kwargs):
        return {"input_ids": [7, 8]}


@pytest.mark.parametrize("mode", [None, False, True])
def test_sft_masks_the_full_selected_assistant_prefix(mode):
    tokenizer = ThinkingTokenizer()
    rows = supervised_rows(tokenizer, [{"prompt": "task", "completion": "answer"}], 8, mode)
    prefix = [1, 2, 3] if mode is False else [1]
    assert rows == [{"input_ids": prefix + [7, 8, 9], "labels": [-100] * len(prefix) + [7, 8, 9]}]
    if mode is None:
        assert "enable_thinking" not in tokenizer.options
    else:
        assert tokenizer.options["enable_thinking"] is mode
    with pytest.raises(ValueError, match="without truncation"):
        supervised_rows(tokenizer, [{"prompt": "task", "completion": "answer"}], 3, mode)


def test_thinking_mode_rejects_strings():
    with pytest.raises(ValueError, match="boolean"):
        supervised_rows(
            ThinkingTokenizer(), [{"prompt": "task", "completion": "answer"}], 8, "false"
        )


class PreferenceTokenizer:
    chat_template = True

    def apply_chat_template(self, messages, **options):
        assert messages[0] == {"role": "user", "content": "task"}
        prefix = [1, 2, 3] if options.get("enable_thinking") is False else [1]
        if options.get("add_generation_prompt"):
            return prefix
        assert messages[1]["role"] == "assistant"
        return {
            "yes": prefix + [4, 9],
            "no": prefix + [5, 9],
            "YES": prefix + [4, 9],
            "long": prefix + [4, 4, 9],
            "shift": [7, 8, 9],
            "empty": prefix,
        }[messages[1]["content"]]


@pytest.mark.parametrize("mode", [None, False, True])
def test_dpo_uses_conversations_and_passes_the_serving_mode_to_trl(mode):
    raw = {"prompt": "task", "chosen": "yes", "rejected": "no"}
    (item,) = preference_rows(PreferenceTokenizer(), [raw], 5, mode)
    assert item["prompt"] == [{"role": "user", "content": "task"}]
    for key in ("chosen", "rejected"):
        assert item[key] == [{"role": "assistant", "content": raw[key]}]
    if mode is None:
        assert "chat_template_kwargs" not in item
    else:
        assert item["chat_template_kwargs"] == {"enable_thinking": mode}
    plain = PreferenceTokenizer()
    plain.chat_template = None
    assert preference_rows(plain, [raw], 5, mode) == [raw]


@pytest.mark.parametrize("key", ["chosen", "rejected"])
@pytest.mark.parametrize(
    ("value", "reason"),
    [("shift", "prefix"), ("empty", "answer"), ("long", "limit"), ("YES", "identical")],
)
def test_dpo_rejects_unusable_choices_before_training(key, value, reason):
    pair = {"prompt": "task", "chosen": "yes", "rejected": "yes", key: value}
    with pytest.raises(ValueError, match=reason):
        preference_rows(PreferenceTokenizer(), [pair], 5, False)
