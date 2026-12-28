"""Deterministic deadline tests for ha_util.cypher_on_leader().

No server or cluster is started: a fake handle simulates nodes that refuse
connections or return a result after the deadline, so the retry loop's budget
handling can be checked in under a second.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ha_util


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
    ok, _ = ha_util.cypher_on_leader(
        handle, "RETURN 1", leader_timeout=0.4)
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
    assert ha_util._set_rpc_timeout_ms(1000) is False

    applied = []

    class NewModule:
        @staticmethod
        def set_rpc_timeout_ms(ms):
            applied.append(ms)

    monkeypatch.setitem(sys.modules, "liblgraph_client_python", NewModule)
    assert ha_util._set_rpc_timeout_ms(1000) is True
    assert applied == [1000]


def test_handle_rpc_bounds_transport_timeout_by_deadline(tmp_path, monkeypatch):
    recorded = {"timeouts": [], "validate": []}

    class FakeClient:
        def __init__(self, host, user, password):
            recorded["host"] = host

        def callCypher(self, script, graph="default", timeout=0):
            recorded["validate"].append(timeout)
            return True, "[]"

    class FakeModule:
        client = FakeClient

        @staticmethod
        def set_rpc_timeout_ms(ms):
            recorded["timeouts"].append(ms)

    monkeypatch.setitem(sys.modules, "liblgraph_client_python", FakeModule)
    handle = ha_util.HAHandle(str(tmp_path / "ha"))
    client = handle.rpc(0, retries=1, deadline=time.monotonic() + 10.0)
    assert client is not None
    assert recorded["timeouts"] and 0 < recorded["timeouts"][0] <= 10000
    assert recorded["validate"] and 0 < recorded["validate"][0] <= 5.0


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
