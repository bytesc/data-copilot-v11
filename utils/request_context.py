"""Request-scoped identity context.

The HTTP middleware stores the authenticated caller's uid here so the logging
layer (session / observe / report / llm / web-access writers) can stamp each row
with its owner without threading a ``uid`` argument through every call site.
Anonymous/guest requests have no uid (``None``).

contextvars propagate into the streaming generators and into threadpool hops
performed via ``run_in_threadpool`` / ``anyio.to_thread`` (the same mechanism the
existing session/model context relies on).
"""

import contextvars

_current_uid = contextvars.ContextVar("current_uid", default=None)


def set_current_uid(uid):
    _current_uid.set(uid)


def get_current_uid():
    return _current_uid.get()
