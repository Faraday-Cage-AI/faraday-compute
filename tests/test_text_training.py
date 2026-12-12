import pytest

from faraday_compute.text_training import supervised_rows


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
