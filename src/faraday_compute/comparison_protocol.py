"""Keep operator and Harbor worker prompts and grading identical."""

from hashlib import sha256
from pathlib import Path

from .environment_runtime import NativeReplaySession, ReplaySession, parse_action, protocol_metadata


def comparison_contract(protocol):
    contract = protocol_metadata(protocol)
    if protocol == "direct_answer":
        contract.update(
            version="direct-answer-v1",
            adapter_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        )
    return contract


def comparison_session(task, protocol):
    if protocol == "native_tools":
        return NativeReplaySession(task)
    session = ReplaySession(task)
    if protocol == "direct_answer":
        if task["calls"]:
            raise ValueError("Direct answers require tasks without tool calls")
        session.messages = [{"role": "user", "content": task["input"]}]
    return session


def accept_reply(session, protocol, message, finish_reason):
    try:
        if finish_reason in {"length", "content_filter", "error"}:
            raise ValueError("Incomplete response")
        if protocol == "native_tools":
            action = message
        elif protocol == "direct_answer":
            content = message.get("content")
            if not isinstance(content, str) or not content.strip() or message.get("tool_calls"):
                raise ValueError("Expected one complete answer")
            action = {"final": content}
        else:
            action = parse_action(message["content"])
        session.step(action)
    except (ValueError, TypeError, RecursionError):
        session.status = "invalid_action"
