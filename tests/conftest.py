
# tests/conftest.py — runs the REAL application modules (db.py, models.py,
# sales.py, customers.py, treatments.py, baddebt.py ...) against a REAL
# throw-away PostgreSQL server started by `pgserver` (pip install pgserver).
# Only the `streamlit` import is stubbed (st.secrets + st.cache_resource),
# because these tests don't render any UI.
import os
import sys
import tempfile
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_server = None


def _install_streamlit_stub(uri):
    st = types.ModuleType("streamlit")

    def cache_resource(*args, **kwargs):
        def deco(fn):
            cache = {}

            def wrapper(*a, **k):
                if "v" not in cache:
                    cache["v"] = fn(*a, **k)
                return cache["v"]
            wrapper.clear = lambda: cache.clear()
            return wrapper
        if args and callable(args[0]):
            return deco(args[0])
        return deco

    st.cache_resource = cache_resource
    st.secrets = {"SUPABASE_DB_URL": uri}
    class _State(dict):             # like streamlit's session_state: attribute AND item access
        def __getattr__(self, k):
            try:
                return self[k]
            except KeyError:
                raise AttributeError(k)

        def __setattr__(self, k, v):
            self[k] = v

        def __delattr__(self, k):
            try:
                del self[k]
            except KeyError:
                raise AttributeError(k)

    st.session_state = _State()
    st.messages = []                # st.warning / st.error text, so tests can see what a user would be told
    for _name in ("warning", "error", "info", "success"):
        setattr(st, _name, lambda msg="", *a, _n=_name, **k: st.messages.append((_n, str(msg))))
    import contextlib
    st.expander = lambda *a, **k: contextlib.nullcontext()
    st.code = lambda body="", *a, **k: st.messages.append(("code", str(body)))
    sys.modules["streamlit"] = st


def _start():
    global _server
    import pgserver
    d = tempfile.mkdtemp(prefix="br_pg_")
    _server = pgserver.get_server(d)
    _server.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
    # Phase 5D Batch 6: in the TEST database a fault in the activity-history triggers must fail loudly
    # (in production it only logs a warning, so a logging fault can never stop a sale).
    _server.psql("ALTER DATABASE postgres SET app.audit_strict TO 'on';")
    _install_streamlit_stub(_server.get_uri())


# Must happen at import time: test modules import the app (which imports
# streamlit and db) during collection, before any fixture runs.
_start()


@pytest.fixture(scope="session", autouse=True)
def database():
    import models
    models.create_tables()          # exercises every migration on an EMPTY db
    models.create_tables.clear()
    models.create_tables()          # ...and again: all migrations are idempotent
    yield
    _server.cleanup()
