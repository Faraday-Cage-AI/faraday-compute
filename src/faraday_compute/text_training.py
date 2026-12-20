"""Keep text completion targets separate from the prompt's token boundary."""


def _thinking_options(enable_thinking):
    if enable_thinking is not None and type(enable_thinking) is not bool:
        raise ValueError("Thinking mode must be a boolean when specified")
    return {"enable_thinking": enable_thinking} if enable_thinking is not None else {}


def prompt_tokens(tokenizer, prompt, enable_thinking=None):
    options = _thinking_options(enable_thinking)
    if tokenizer.chat_template:
        return tokenizer.apply_chat_template(
            [{"role": "user", "content": prompt}],
            add_generation_prompt=True,
            tokenize=True,
            return_dict=False,
            **options,
        )
    return tokenizer(prompt)["input_ids"]


def supervised_rows(tokenizer, rows, max_length, enable_thinking=None):
    prepared = []
    for row in rows:
        prompt = prompt_tokens(tokenizer, row["prompt"], enable_thinking)
        completion = tokenizer(row["completion"], add_special_tokens=False)["input_ids"]
        if tokenizer.eos_token_id is not None and completion[-1:] != [tokenizer.eos_token_id]:
            completion.append(tokenizer.eos_token_id)
        if not prompt or not completion or len(prompt) + len(completion) > max_length:
            raise ValueError("SFT prompt and answer must fit the sequence limit without truncation")
        prepared.append(
            {"input_ids": prompt + completion, "labels": [-100] * len(prompt) + completion}
        )
    return prepared


def preference_rows(tokenizer, rows, max_length, enable_thinking=None):
    """Give TRL conversational pairs with the same assistant prefix as inference."""
    options = _thinking_options(enable_thinking)
    if not tokenizer.chat_template:
        return rows
    prepared = []
    for index, row in enumerate(rows, 1):
        prompt = [{"role": "user", "content": row["prompt"]}]
        item = {"prompt": prompt}
        if options:
            item["chat_template_kwargs"] = options
        prefix = prompt_tokens(tokenizer, row["prompt"], enable_thinking)
        # TRL masks the common prefix of the prompt and both conversations. Reject
        # a template that moves that boundary or truncates either answer.
        answers = []
        for key in ("chosen", "rejected"):
            item[key] = [{"role": "assistant", "content": row[key]}]
            ids = tokenizer.apply_chat_template(
                prompt + item[key], tokenize=True, return_dict=False, **options
            )
            if not prefix or ids[: len(prefix)] != prefix or len(ids) == len(prefix):
                raise ValueError(f"DPO row {index} does not preserve the serving prefix and answer")
            if len(ids) > max_length:
                raise ValueError(f"DPO row {index} exceeds the sequence limit")
            answers.append(ids[len(prefix) :])
        if answers[0] == answers[1]:
            raise ValueError(f"DPO row {index} has identical tokenized answers")
        prepared.append(item)
    return prepared
