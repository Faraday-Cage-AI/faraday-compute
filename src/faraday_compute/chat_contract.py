"""Bounded text and sequential function-call messages. This module executes no tools."""

import json
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, JsonValue, StrictBool, model_validator

from .environment_runtime import parse_action
from .learning_models import Contract, Name

FunctionName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,99}$")]
CallId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class ToolFunction(Contract):
    name: FunctionName
    description: Annotated[str, Field(min_length=1, max_length=2000)]
    parameters: dict[str, JsonValue]

    @model_validator(mode="after")
    def object_schema(self):
        if self.parameters.get("type") != "object":
            raise ValueError("Function parameters must describe an object")
        if len(json.dumps(self.parameters, allow_nan=False)) > 16000:
            raise ValueError("Tool schema exceeds limit")
        return self


class ToolDefinition(Contract):
    type: Literal["function"] = "function"
    function: ToolFunction


class FunctionCall(Contract):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    name: FunctionName
    arguments: Annotated[str, Field(min_length=2, max_length=65536)]

    @model_validator(mode="after")
    def json_object(self):
        try:
            valid = isinstance(parse_action(self.arguments), dict)
        except (ValueError, TypeError, RecursionError):
            valid = False
        if not valid:
            raise ValueError("Tool arguments must be a bounded JSON object")
        return self


class ToolCall(Contract):
    id: CallId
    type: Literal["function"]
    function: FunctionCall


class ChatMessage(Contract):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    role: Literal["system", "user", "assistant", "tool"]
    content: Annotated[str | None, Field(max_length=128000)] = None
    tool_calls: Annotated[list[ToolCall] | None, Field(min_length=1, max_length=1)] = None
    tool_call_id: CallId | None = None

    @model_validator(mode="after")
    def message_shape(self):
        if self.tool_calls is not None and self.role != "assistant":
            raise ValueError("Only assistant messages can request a tool")
        if self.role == "tool":
            if self.tool_call_id is None or self.content is None:
                raise ValueError("Tool results require their call ID and text content")
        elif self.tool_call_id is not None:
            raise ValueError("Only tool results can carry a call ID")
        if self.role != "tool" and not self.tool_calls and not self.content:
            raise ValueError("A message needs content or an assistant tool call")
        return self

    def wire(self):
        body = self.model_dump(exclude_none=True)
        if self.role == "assistant" and self.content is None:
            body["content"] = None
        return body


class StreamOptions(Contract):
    include_usage: StrictBool = False


class ChatRequest(Contract):
    model: Name
    messages: Annotated[list[ChatMessage], Field(min_length=1, max_length=20)]
    max_tokens: Annotated[int | None, Field(ge=1, le=8192)] = None
    stream: StrictBool = False
    stream_options: StreamOptions | None = None
    tools: Annotated[list[ToolDefinition] | None, Field(min_length=1, max_length=16)] = None
    tool_choice: Literal["auto"] | None = None
    parallel_tool_calls: Literal[False] | None = None

    def input_characters(self):
        # Include schemas, arguments and IDs in the same limit as prompt/result text.
        length = sum(len(m.content or "") for m in self.messages)
        for m in self.messages:
            if m.tool_calls:
                length += len(json.dumps([c.model_dump() for c in m.tool_calls]))
            length += len(m.tool_call_id or "")
        if self.tools:
            length += len(json.dumps([t.model_dump() for t in self.tools], allow_nan=False))
        return length

    @model_validator(mode="after")
    def bounded_conversation(self):
        if self.stream_options is not None and not self.stream:
            raise ValueError("Stream options require streaming")
        if self.stream and (
            self.tools or any(m.tool_calls or m.role == "tool" for m in self.messages)
        ):
            raise ValueError("Streaming accepts text conversations; use non-streaming for tools")
        if self.input_characters() > 128000:
            raise ValueError("Start a new conversation or shorten the messages and tools")
        if any(m.role == "system" for m in self.messages[1:]):
            raise ValueError("Put system instructions first")
        names = {t.function.name for t in self.tools or []}
        if len(names) != len(self.tools or []):
            raise ValueError("Tool names must be distinct")
        if not names and (self.tool_choice is not None or self.parallel_tool_calls is not None):
            raise ValueError("Tool options require tool definitions")
        pending, seen = None, set()
        for message in self.messages:
            if pending is not None and message.role != "tool":
                raise ValueError("Return the pending tool result before continuing")
            if message.role == "tool":
                if pending is None or message.tool_call_id != pending:
                    raise ValueError("Tool result does not match a pending call")
                pending = None
            if message.tool_calls:
                call = message.tool_calls[0]
                if call.function.name not in names or call.id in seen:
                    raise ValueError("Tool call is undeclared or its ID was already used")
                pending = call.id
                seen.add(pending)
        if pending is not None or self.messages[-1].role not in ("user", "tool"):
            raise ValueError("End with a user message or the matching tool result")
        return self
