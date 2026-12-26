import importlib.util
import os
import sys
import types

import pytest

LAMBDA = os.path.join(os.path.dirname(__file__), "..", "lambda_valkey_upgrade.py")


class FakeElastiCache:
  """Replays (status, engine, version, parameter_group) states, one per describe."""
  def __init__(self, states):
    self.states = list(states)
    self.i = 0
    self.modify_calls = []

  def _state(self):
    return self.states[min(self.i, len(self.states) - 1)]

  node_type = "cache.t3.micro"

  def describe_replication_groups(self, ReplicationGroupId):
    status = self._state()[0]
    self.i += 1
    return {"ReplicationGroups": [{"Status": status, "MemberClusters": ["oe-re-1"], "CacheNodeType": self.node_type}]}

  def describe_cache_clusters(self, CacheClusterId):
    _, engine, version, pg = self.states[min(max(self.i - 1, 0), len(self.states) - 1)]
    return {"CacheClusters": [{"Engine": engine, "EngineVersion": version,
                               "CacheParameterGroup": {"CacheParameterGroupName": pg}}]}

  def modify_replication_group(self, **kwargs):
    self.modify_calls.append(kwargs)


def _load(monkeypatch, client):
  sent = []
  cfnresponse = types.ModuleType("cfnresponse")
  cfnresponse.SUCCESS = "SUCCESS"
  cfnresponse.FAILED = "FAILED"
  def send(event, context, status, data, physical_id=None, noEcho=False, reason=None):
    sent.append({"status": status, "data": data, "physical_id": physical_id, "reason": reason})
  cfnresponse.send = send
  boto3 = types.ModuleType("boto3")
  boto3.client = lambda name: client
  monkeypatch.setitem(sys.modules, "cfnresponse", cfnresponse)
  monkeypatch.setitem(sys.modules, "boto3", boto3)
  spec = importlib.util.spec_from_file_location("lambda_valkey_upgrade_under_test", LAMBDA)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  module.POLL_SECONDS = 0
  return module, sent


def _event(request_type="Create"):
  return {
    "RequestType": request_type,
    "PhysicalResourceId": "rg-1",
    "ResourceProperties": {
      "ReplicationGroupId": "rg-1",
      "EngineVersion": "8.2",
      "CacheParameterGroupName": "valkey-pg",
      "CacheNodeType": "cache.t3.micro"
    }
  }


def test_upgrades_a_redis_group_and_waits(monkeypatch):
  client = FakeElastiCache([
    ("creating", "redis", "7.0.7", "redis-pg"),
    ("available", "redis", "7.0.7", "redis-pg"),
    ("modifying", "redis", "7.0.7", "redis-pg"),
    ("available", "valkey", "8.2.0", "valkey-pg"),
  ])
  module, sent = _load(monkeypatch, client)
  module.handler(_event(), None)
  assert client.modify_calls == [{
    "ReplicationGroupId": "rg-1",
    "Engine": "valkey",
    "EngineVersion": "8.2",
    "CacheParameterGroupName": "valkey-pg",
    "ApplyImmediately": True
  }]
  assert sent == [{"status": "SUCCESS", "physical_id": "rg-1", "reason": None,
                   "data": {"Engine": "valkey", "EngineVersion": "8.2.0", "Status": "available"}}]


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_leaves_an_upgraded_group_alone(monkeypatch, request_type):
  client = FakeElastiCache([("available", "valkey", "8.2.0", "valkey-pg")])
  module, sent = _load(monkeypatch, client)
  module.handler(_event(request_type), None)
  assert client.modify_calls == []
  assert sent[0]["status"] == "SUCCESS"


def test_delete_touches_nothing(monkeypatch):
  client = FakeElastiCache([("available", "redis", "7.0.7", "redis-pg")])
  module, sent = _load(monkeypatch, client)
  module.handler(_event("Delete"), None)
  assert client.i == 0
  assert client.modify_calls == []
  assert sent == [{"status": "SUCCESS", "data": {}, "physical_id": "rg-1", "reason": None}]


def test_succeeds_while_the_upgrade_is_still_running(monkeypatch):
  # the Lambda can't wait past its timeout; the user data wait covers the rest
  client = FakeElastiCache([
    ("available", "redis", "7.0.7", "redis-pg"),
    ("modifying", "redis", "7.0.7", "redis-pg"),
  ])
  module, sent = _load(monkeypatch, client)
  module.WAIT_SECONDS = 0
  module.handler(_event(), None)
  assert len(client.modify_calls) == 1
  assert sent[0]["status"] == "SUCCESS"
  assert sent[0]["data"]["Status"] == "modifying"


def test_fails_without_modifying_a_group_that_never_becomes_available(monkeypatch):
  client = FakeElastiCache([("modifying", "redis", "7.0.7", "redis-pg")])
  module, sent = _load(monkeypatch, client)
  module.WAIT_SECONDS = 0
  module.handler(_event("Update"), None)
  assert client.modify_calls == []
  assert sent[0]["status"] == "FAILED"
  assert sent[0]["physical_id"] == "rg-1"
  assert "modifying" in sent[0]["reason"]


def test_applies_node_type_changes_to_the_group(monkeypatch):
  client = FakeElastiCache([("available", "valkey", "8.2.0", "valkey-pg")])
  client.node_type = "cache.t3.micro"
  module, sent = _load(monkeypatch, client)
  event = _event("Update")
  event["ResourceProperties"]["CacheNodeType"] = "cache.t3.small"
  module.handler(event, None)
  assert client.modify_calls == [{
    "ReplicationGroupId": "rg-1",
    "CacheNodeType": "cache.t3.small",
    "ApplyImmediately": True
  }]
  assert sent[0]["status"] == "SUCCESS"


def test_refuses_a_node_type_change_while_the_engine_upgrade_runs(monkeypatch):
  client = FakeElastiCache([
    ("available", "redis", "7.0.7", "redis-pg"),
    ("modifying", "redis", "7.0.7", "redis-pg"),
  ])
  module, sent = _load(monkeypatch, client)
  module.WAIT_SECONDS = 0
  event = _event()
  event["ResourceProperties"]["CacheNodeType"] = "cache.t3.small"
  module.handler(event, None)
  assert len(client.modify_calls) == 1
  assert client.modify_calls[0]["Engine"] == "valkey"
  assert sent[0]["status"] == "FAILED"
  assert "separate stack update" in sent[0]["reason"]
