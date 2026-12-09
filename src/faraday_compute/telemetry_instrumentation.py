"""Explicit Python selectors; no monkey patches, automatic introspection or tool retries."""

import functools
import inspect
import os
from contextlib import nullcontext
from uuid import UUID

from .environment_models import RecordedCall
from .trace_context import TraceContext
from .trace_redaction import redact


def _targets(value):
    return (value, value.__call__) if callable(value) else (value,)


def _selector(value):
    if value is not None:
        if not callable(value) or any(
            check(target)
            for target in _targets(value)
            for check in (
                inspect.iscoroutinefunction,
                inspect.isasyncgenfunction,
                inspect.isgeneratorfunction,
            )
        ):
            raise TypeError("Use a synchronous content selector")
    return value


def select(selector, *args, **kwargs):
    value = selector(*args, **kwargs)
    if inspect.isawaitable(value) or inspect.isgenerator(value) or inspect.isasyncgen(value):
        if inspect.iscoroutine(value):
            value.close()  # Do not execute an accidentally returned coroutine or warn at GC.
        raise ValueError("Selectors must return a selected value, not an iterator or awaitable")
    return value


def _function(function):
    if not callable(function):
        raise TypeError("Choose a synchronous or async function")
    if any(
        check(target)
        for target in _targets(function)
        for check in (inspect.isgeneratorfunction, inspect.isasyncgenfunction)
    ):
        raise TypeError("Wrap streaming iterators with stream() or astream()")


def _async(function):
    return any(inspect.iscoroutinefunction(target) for target in _targets(function))


def observe(workload, *, input, output, trace_id, parent):
    _selector(input)
    _selector(output)
    _selector(trace_id)
    _selector(parent)

    def scope_for(args, kwargs):
        try:
            options = {}
            if trace_id is not None:
                value = select(trace_id, *args, **kwargs)
                if type(value) is str and len(value) <= 36:
                    value = UUID(value)
                if not isinstance(value, UUID):
                    raise ValueError("Select a request UUID")
                options["trace_id"] = value
            if parent is not None:
                value = select(parent, *args, **kwargs)
                if value is not None and not isinstance(value, TraceContext):
                    raise ValueError("Select a TraceContext or None")
                options["parent"] = value
            return workload.trace(**options)
        except Exception:
            workload.client._count("dropped")
            return None

    def decorate(function):
        _function(function)

        @functools.wraps(function)
        def call(*args, **kwargs):
            scope = scope_for(args, kwargs)
            token = workload._active.set(scope)
            try:
                with scope if scope is not None else nullcontext():
                    if scope:
                        scope._select("input", input, *args, **kwargs)
                    answer = function(*args, **kwargs)
                    if scope:
                        scope._select("output", output, answer)
                    return answer
            finally:
                workload._active.reset(token)

        @functools.wraps(function)
        async def async_call(*args, **kwargs):
            scope = scope_for(args, kwargs)
            token = workload._active.set(scope)
            try:
                with scope if scope is not None else nullcontext():
                    if scope:
                        scope._select("input", input, *args, **kwargs)
                    answer = await function(*args, **kwargs)
                    if scope:
                        scope._select("output", output, answer)
                    return answer
            finally:
                workload._active.reset(token)

        return async_call if _async(function) else call

    return decorate


def tool(workload, *, name, description, arguments, result):
    _selector(arguments)
    _selector(result)
    if arguments is None or result is None:
        raise TypeError("Select tool arguments and results explicitly")
    metadata = RecordedCall(name=name, description=description, arguments={}, result=None)
    if redact(metadata.model_dump())[1]:
        raise ValueError("Remove secrets from the tool name and description")

    def begin(args, kwargs):
        # A ContextVar inherited across fork must never acquire a parent's scope lock.
        scope = workload._active.get() if workload.client._pid == os.getpid() else None
        token = scope._begin_tool() if scope else None
        if token is None:
            return None
        try:
            # Reuse the bounded JSON snapshot without inspecting unselected values.
            from .telemetry import _bounded_copy

            selected = _bounded_copy(select(arguments, *args, **kwargs))
            call = RecordedCall(
                name=name, description=description, arguments=selected, result=None
            ).model_dump()
            return scope, token, call
        except Exception:
            scope._invalidate()
            return None

    def finish(capture, answer):
        if capture is None:
            return
        scope, token, call = capture
        # A failed/overlapping/finished scope must not evaluate any further selectors.
        with scope._lock:
            if scope._invalid or scope._finished:
                return
        try:
            call["result"] = select(result, answer)
            scope._end_tool(token, call)
        except Exception:
            scope._invalidate()

    def decorate(function):
        _function(function)

        @functools.wraps(function)
        def call(*args, **kwargs):
            capture = begin(args, kwargs)
            try:
                answer = function(*args, **kwargs)
            except BaseException:
                if capture:
                    capture[0]._invalidate()
                raise
            finish(capture, answer)
            return answer

        @functools.wraps(function)
        async def async_call(*args, **kwargs):
            capture = begin(args, kwargs)
            try:
                answer = await function(*args, **kwargs)
            except BaseException:
                if capture:
                    capture[0]._invalidate()
                raise
            finish(capture, answer)
            return answer

        return async_call if _async(function) else call

    return decorate
