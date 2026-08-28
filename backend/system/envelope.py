"""
envelope.py — The standard agent return shape.

Every agent returns:
    {"status": "ok" | "failed", "data": <payload> | None, "error": <str> | None}

A single failed agent must degrade the run (the report notes "risk analysis
unavailable"), never raise out and 500 the whole request discarding work that
already succeeded. Agents therefore never raise; they catch, log structured,
and return status "failed".
"""

import asyncio
import functools
import logging
from typing import Any, Optional, TypedDict

log = logging.getLogger("agents")


class Envelope(TypedDict):
    status: str
    data: Optional[Any]
    error: Optional[str]


def ok(data: Any) -> Envelope:
    return {"status": "ok", "data": data, "error": None}


def failed(error: str) -> Envelope:
    return {"status": "failed", "data": None, "error": error}


def is_ok(env: Any) -> bool:
    return isinstance(env, dict) and env.get("status") == "ok"


def unwrap(env: Any, default: Any = None) -> Any:
    """Payload of a successful envelope, else `default`."""
    return env.get("data") if is_ok(env) else default


def agent_step(name: str):
    """
    Wrap an agent call so it always returns an Envelope.

    Works on both sync and async functions. Anything the wrapped callable
    raises becomes {"status": "failed"} with the exception recorded — the
    caller decides how to degrade.
    """

    def decorator(fn):
        if asyncio.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs) -> Envelope:
                try:
                    result = await fn(*args, **kwargs)
                    return result if _already_wrapped(result) else ok(result)
                except Exception as e:
                    log.exception("agent_failed", extra={"agent": name})
                    return failed(f"{name}: {type(e).__name__}: {e}")

            return async_wrapper

        @functools.wraps(fn)
        def sync_wrapper(*args, **kwargs) -> Envelope:
            try:
                result = fn(*args, **kwargs)
                return result if _already_wrapped(result) else ok(result)
            except Exception as e:
                log.exception("agent_failed", extra={"agent": name})
                return failed(f"{name}: {type(e).__name__}: {e}")

        return sync_wrapper

    return decorator


def _already_wrapped(result: Any) -> bool:
    return isinstance(result, dict) and result.get("status") in ("ok", "failed")
