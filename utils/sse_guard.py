"""Terminal-error guard for Server-Sent Events (SSE) generators.

An SSE endpoint must never let an unhandled exception close the stream
silently: the client then sees no state change and waits or retries the same
phase forever. :func:`guarded_stream` wraps a generator function and converts an
unhandled exception into a terminal ``error`` event (``fatal: True``), matching
the per-phase wrappers already used by the think/action/act/observe endpoints.
"""

import json
import traceback


def guarded_stream(phase, impl, *args, on_error=None, **kwargs):
    """Run ``impl(*args, **kwargs)`` as an SSE generator with a terminal-error guard.

    ``phase`` is stamped on the emitted error event. When ``on_error`` is given it
    is called with the error message so the caller can record the failure (e.g.
    in the session log); recording is best-effort and never masks the event.

    ``GeneratorExit`` (a client disconnect) is a ``BaseException`` and is left to
    propagate, so a normal disconnect does not emit a spurious error event.
    """
    try:
        yield from impl(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - surfaced to the client below
        traceback.print_exc()
        message = f"Internal error during `{phase}`: {exc}"
        yield f"data: {json.dumps({'phase': phase, 'type': 'error', 'content': message, 'fatal': True}, ensure_ascii=False)}\n\n"
        if on_error is not None:
            try:
                on_error(message)
            except Exception:
                traceback.print_exc()
