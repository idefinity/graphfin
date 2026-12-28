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
