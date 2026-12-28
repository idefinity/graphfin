"""Deterministic deadline tests for ha_util.cypher_on_leader() and HAHandle.rpc().

No server or cluster is started: fake handles and a fake
liblgraph_client_python module simulate refused connections, slow client
construction and results observed after the deadline.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ha_util

DEFAULT_TIMEOUT_MS = 3600000


class _FakeClient:
    def __init__(self, result):
        self.result = result
        self.logged_out = False

    def callCypher(self, script, graph="default", timeout=0):
        return self.result

    def logout(self):
        self.logged_out = True


class _FakeHandle:
    def __init__(self, mode):
        self.mode = mode
        self.rpc_calls = 0

    def rpc(self, node_id=0, retries=30, deadline=None):
        self.rpc_calls += 1
        if self.mode == "raise":
            raise RuntimeError("node %d down" % node_id)
        return _FakeClient((True, "[]"))


def _install_fake_binding(monkeypatch, ok=True, construction_delay=0.0):
    """Install a fake liblgraph_client_python module and return its state."""
    state = {"timeout": DEFAULT_TIMEOUT_MS, "set_calls": [], "validate": [],
             "logouts": []}

    class FakeClient:
        def __init__(self, host, user, password):
            time.sleep(construction_delay)

        def callCypher(self, script, graph="default", timeout=0):
            state["validate"].append((timeout, state["timeout"]))
            return ok, "[]"

        def logout(self):
            state["logouts"].append(state["timeout"])

    class FakeModule:
        client = FakeClient

        @staticmethod
        def set_rpc_timeout_ms(ms):
            previous = state["timeout"]
            state["timeout"] = ms
            state["set_calls"].append(ms)
            return previous

        @staticmethod
        def get_rpc_timeout_ms():
            return state["timeout"]

    monkeypatch.setitem(sys.modules, "liblgraph_client_python", FakeModule)
    return state, FakeClient


def test_cypher_on_leader_reports_ok_within_deadline():
    handle = _FakeHandle("ok")
    ok, result = ha_util.cypher_on_leader(
        handle, "RETURN 1", deadline=time.monotonic() + 5.0)
    assert ok is True
    assert result == "[]"
    assert handle.rpc_calls == 1


def test_cypher_on_leader_stops_at_deadline_when_nodes_are_down():
    handle = _FakeHandle("raise")
    started = time.monotonic()
    ok, _ = ha_util.cypher_on_leader(handle, "RETURN 1", leader_timeout=0.4)
    elapsed = time.monotonic() - started
    assert ok is False
    assert elapsed < 3.0
    assert handle.rpc_calls >= 1


def test_cypher_on_leader_rejects_result_observed_after_deadline():
    class SlowClient(_FakeClient):
        def callCypher(self, script, graph="default", timeout=0):
            time.sleep(0.3)
            return True, "[]"

    class SlowHandle(_FakeHandle):
        def rpc(self, node_id=0, retries=30, deadline=None):
            self.rpc_calls += 1
            return SlowClient((True, "[]"))

    handle = SlowHandle("ok")
    ok, result = ha_util.cypher_on_leader(
        handle, "RETURN 1", deadline=time.monotonic() + 0.05)
    assert ok is False
    assert result == "deadline exceeded"


def test_set_rpc_timeout_ms_uses_binding_when_present(monkeypatch):
    class OldModule:
        pass

    monkeypatch.setitem(sys.modules, "liblgraph_client_python", OldModule)
    assert ha_util._set_rpc_timeout_ms(1000) is None
    assert ha_util._get_rpc_timeout_ms() is None

    applied = []

    class NewModule:
        current = DEFAULT_TIMEOUT_MS

        @classmethod
        def set_rpc_timeout_ms(cls, ms):
            applied.append(ms)
            previous = cls.current
            cls.current = ms
            return previous

        @classmethod
        def get_rpc_timeout_ms(cls):
            return cls.current

    monkeypatch.setitem(sys.modules, "liblgraph_client_python", NewModule)
    assert ha_util._set_rpc_timeout_ms(1000) == DEFAULT_TIMEOUT_MS
    assert applied == [1000]
    assert ha_util._get_rpc_timeout_ms() == 1000


def test_handle_rpc_bounds_transport_timeout_by_deadline(tmp_path, monkeypatch):
    state, _ = _install_fake_binding(monkeypatch)
    handle = ha_util.HAHandle(str(tmp_path / "ha"))
    client = handle.rpc(0, retries=1, deadline=time.monotonic() + 10.0)
    assert client is not None
    # The flag is scoped to the call and restored afterwards.
    assert state["timeout"] == DEFAULT_TIMEOUT_MS
    assert len(state["set_calls"]) >= 2
    assert all(0 < ms <= 10000 for ms in state["set_calls"][:-1])
    assert state["set_calls"][-1] == DEFAULT_TIMEOUT_MS
    assert state["validate"] and 0 < state["validate"][0][0] <= 5.0


def test_handle_rpc_recomputes_remaining_after_construction(tmp_path, monkeypatch):
    state, _ = _install_fake_binding(monkeypatch, construction_delay=0.15)
    handle = ha_util.HAHandle(str(tmp_path / "ha"))
    deadline = time.monotonic() + 0.35
    assert handle.rpc(0, retries=1, deadline=deadline) is not None
    # Validation timeout must reflect the time left after construction.
    assert state["validate"] and state["validate"][0][0] < 0.3
    assert state["timeout"] == DEFAULT_TIMEOUT_MS


def test_handle_rpc_bounds_logout_when_construction_exhausts_deadline(tmp_path, monkeypatch):
    state, _ = _install_fake_binding(monkeypatch, construction_delay=0.2)
    handle = ha_util.HAHandle(str(tmp_path / "ha"))
    try:
        handle.rpc(0, retries=1, deadline=time.monotonic() + 0.05)
        raise AssertionError("rpc unexpectedly succeeded")
    except RuntimeError as err:
        assert "deadline" in str(err).lower()
    # Timeout is restored globally, and logout ran with a tiny bounded budget
    # instead of the pre-construction timeout.
    assert state["timeout"] == DEFAULT_TIMEOUT_MS
    assert state["logouts"] and state["logouts"][0] <= 10


def test_handle_rpc_failed_validation_bounds_logout(tmp_path, monkeypatch):
    state, _ = _install_fake_binding(monkeypatch, ok=False)
    handle = ha_util.HAHandle(str(tmp_path / "ha"))
    try:
        handle.rpc(0, retries=1, deadline=time.monotonic() + 0.5)
        raise AssertionError("rpc unexpectedly succeeded")
    except RuntimeError:
        pass
    assert state["timeout"] == DEFAULT_TIMEOUT_MS
    assert state["validate"] and state["validate"][0][0] <= 0.5
    assert state["logouts"] and state["logouts"][0] <= 500


def test_cypher_on_leader_bounds_logout_and_restores_timeout(monkeypatch):
    state, FakeClient = _install_fake_binding(monkeypatch)

    class BindingHandle:
        def rpc(self, node_id=0, retries=30, deadline=None):
            return FakeClient("127.0.0.1:1", "admin", "pw")

    ok, result = ha_util.cypher_on_leader(
        BindingHandle(), "RETURN 1", deadline=time.monotonic() + 5.0)
    assert ok is True and result == "[]"
    # The transport timeout was bounded during the query and during logout,
    # and the process-global value is back to its original setting.
    assert state["validate"] and state["validate"][0][1] <= 5000
    assert state["logouts"] and state["logouts"][0] <= 5000
    assert state["timeout"] == DEFAULT_TIMEOUT_MS


def test_setup_sentinel_respects_budget_when_nodes_are_down(monkeypatch):
    monkeypatch.setattr(ha_util, "SENTINEL_SETUP_MIN_SECONDS", 0.2)
    handle = _FakeHandle("raise")
    started = time.monotonic()
    try:
        ha_util.setup_sentinel(handle, timeout=0.2)
        raise AssertionError("setup_sentinel unexpectedly succeeded")
    except RuntimeError as err:
        assert "not visible" in str(err)
    assert time.monotonic() - started < 3.0
