"""Normalize the observed GPT OSS Bedrock prefix without changing answer text."""


class CompletionText:
    def __init__(self, target=None):
        enabled = (
            target is not None
            and target.provider == "bedrock"
            and target.model
            in {
                "openai.gpt-oss-20b-1:0",
                "openai.gpt-oss-120b-1:0",
            }
        )
        self.phase = "prefix" if enabled else "answer"
        self.pending = ""

    def feed(self, text):
        if self.phase == "answer":
            return text
        text = self.pending + text
        if self.phase == "prefix":
            candidate = text.lstrip()
            if "<reasoning>".startswith(candidate):
                self.pending = text
                return ""
            if not candidate.startswith("<reasoning>"):
                self.phase, self.pending = "answer", ""
                return text
            self.phase = "reasoning"
            text = candidate[len("<reasoning>") :]
        end = text.find("</reasoning>")
        if end >= 0:
            self.phase, self.pending = "answer", ""
            return text[end + len("</reasoning>") :]
        # Discard reasoning immediately; retain only a possible split closing tag.
        self.pending = text[-(len("</reasoning>") - 1) :]
        return ""

    def finish(self):
        if self.phase == "reasoning" or (self.phase == "prefix" and self.pending.strip()):
            raise ValueError("Incomplete Bedrock reasoning prefix")
        text, self.pending = self.pending, ""
        self.phase = "answer"
        return text


def completion_text(target, text):
    normalizer = CompletionText(target)
    return normalizer.feed(text) + normalizer.finish()
