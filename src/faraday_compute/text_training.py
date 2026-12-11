"""Keep text completion targets separate from the prompt's token boundary."""


def prompt_tokens(tokenizer, prompt):
    if tokenizer.chat_template:
        return tokenizer.apply_chat_template(
            [{"role": "user", "content": prompt}],
            add_generation_prompt=True,
            tokenize=True,
            return_dict=False,
        )
    return tokenizer(prompt)["input_ids"]


def supervised_rows(tokenizer, rows, max_length):
    prepared = []
    for row in rows:
        prompt = prompt_tokens(tokenizer, row["prompt"])
        completion = tokenizer(row["completion"], add_special_tokens=False)["input_ids"]
        if tokenizer.eos_token_id is not None and completion[-1:] != [tokenizer.eos_token_id]:
            completion.append(tokenizer.eos_token_id)
        if not prompt or not completion or len(prompt) + len(completion) > max_length:
            raise ValueError("SFT prompt and answer must fit the sequence limit without truncation")
        prepared.append(
            {"input_ids": prompt + completion, "labels": [-100] * len(prompt) + completion}
        )
    return prepared
