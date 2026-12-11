"""Request-scoped identity context.

The HTTP middleware stores the authenticated caller's uid here so the logging
layer (session / observe / report / llm / web-access writers) can stamp each row
with its owner without threading a ``uid`` argument through every call site.
Anonymous/guest requests have no uid (``None``).

The caller's uid is the REAL caller (e.g. an admin who reopened another user's
session is stamped as the admin). The session writers additionally consult
``current_is_admin`` so an admin may continue another user's conversation without
rewriting its owner.

contextvars propagate into the streaming generators and into threadpool hops
performed via ``run_in_threadpool`` / ``anyio.to_thread`` (the same mechanism the
existing session/model context relies on).
"""

import contextvars

_current_uid = contextvars.ContextVar("current_uid", default=None)
_current_is_admin = contextvars.ContextVar("current_is_admin", default=False)


def set_current_uid(uid):
    _current_uid.set(uid)


def get_current_uid():
    return _current_uid.get()


def set_current_is_admin(is_admin):
    _current_is_admin.set(bool(is_admin))


def get_current_is_admin():
    return _current_is_admin.get()
