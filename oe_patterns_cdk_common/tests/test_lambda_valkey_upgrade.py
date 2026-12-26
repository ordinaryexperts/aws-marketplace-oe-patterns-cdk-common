import importlib.util
import os
import sys
import types

import pytest

LAMBDA = os.path.join(os.path.dirname(__file__), "..", "lambda_valkey_upgrade.py")


class NotFound(Exception):
  pass


class ClusterNotFound(Exception):
  pass


class FakeElastiCache:
  """Replays replication group states (status, engine, version, parameter_group),
  one per DescribeReplicationGroups call; status None means the group doesn't exist."""
  def __init__(self, states, cluster_group=None):
    self.states = list(states)
    self.i = 0
    self.calls = []
    self.node_type = "cache.t3.micro"
    self.cluster_group = cluster_group
    self.exceptions = types.SimpleNamespace(ReplicationGroupNotFoundFault=NotFound, CacheClusterNotFoundFault=ClusterNotFound)
    self.cluster_gone_after = None  # describe_cache_clusters calls after the group is gone

  def _current(self):
    return self.states[min(max(self.i - 1, 0), len(self.states) - 1)]

  def describe_replication_groups(self, ReplicationGroupId):
    state = self.states[min(self.i, len(self.states) - 1)]
    self.i += 1
    if state[0] is None:
      raise NotFound()
    return {"ReplicationGroups": [{"Status": state[0], "MemberClusters": ["oe-re-1"], "CacheNodeType": self.node_type}]}

  def describe_cache_clusters(self, CacheClusterId):
    if self._current()[0] is None:
      self.cluster_lookups_after_group = getattr(self, "cluster_lookups_after_group", 0) + 1
      if self.cluster_gone_after is None or self.cluster_lookups_after_group > self.cluster_gone_after:
        raise ClusterNotFound()
      return {"CacheClusters": [{}]}
    _, engine, version, pg = self._current()
    cluster = {"Engine": engine, "EngineVersion": version, "CacheParameterGroup": {"CacheParameterGroupName": pg}}
    if self.cluster_group:
      cluster["ReplicationGroupId"] = self.cluster_group
    return {"CacheClusters": [cluster]}

  def create_replication_group(self, **kwargs):
    self.calls.append(("create", kwargs))

  def modify_replication_group(self, **kwargs):
    self.calls.append(("modify", kwargs))

  def delete_replication_group(self, **kwargs):
    self.calls.append(("delete", kwargs))


def _load(monkeypatch, client, stack_status="UPDATE_COMPLETE"):
  sent = []
  cfnresponse = types.ModuleType("cfnresponse")
  cfnresponse.SUCCESS = "SUCCESS"
  cfnresponse.FAILED = "FAILED"
  def send(event, context, status, data, physical_id=None, noEcho=False, reason=None):
    sent.append({"status": status, "data": data, "physical_id": physical_id, "reason": reason})
  cfnresponse.send = send
  boto3 = types.ModuleType("boto3")
  cfn = types.SimpleNamespace(describe_stacks=lambda StackName: {"Stacks": [{"StackStatus": stack_status}]})
  boto3.client = lambda name: cfn if name == "cloudformation" else client
  monkeypatch.setitem(sys.modules, "cfnresponse", cfnresponse)
  monkeypatch.setitem(sys.modules, "boto3", boto3)
  spec = importlib.util.spec_from_file_location("lambda_valkey_upgrade_under_test", LAMBDA)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  module.POLL_SECONDS = 0
  return module, sent


def _event(request_type="Create", physical_id="oe-re-1-rg", **overrides):
  props = {
    "ReplicationGroupId": "oe-re-1-rg",
    "PrimaryClusterId": "oe-re-1",
    "Description": "Redis replication group",
    "EngineVersion": "8.2",
    "CacheParameterGroupName": "valkey-pg",
    "CacheNodeType": "cache.t3.micro"
  }
  props.update(overrides)
  event = {"RequestType": request_type, "ResourceProperties": props, "StackId": "arn:stack/test"}
  if request_type != "Create":
    event["PhysicalResourceId"] = physical_id
  return event


def _calls(client, kind):
  return [kwargs for k, kwargs in client.calls if k == kind]


def test_create_wraps_the_cluster_then_upgrades_it(monkeypatch):
  client = FakeElastiCache([
    ("creating", "redis", "7.0.7", "redis-pg"),
    ("available", "redis", "7.0.7", "redis-pg"),
    ("modifying", "redis", "7.0.7", "redis-pg"),
    ("available", "valkey", "8.2.0", "valkey-pg"),
  ])
  module, sent = _load(monkeypatch, client)
  module.handler(_event(), None)
  assert _calls(client, "create") == [{
    "ReplicationGroupId": "oe-re-1-rg",
    "ReplicationGroupDescription": "Redis replication group",
    "PrimaryClusterId": "oe-re-1",
    "AutomaticFailoverEnabled": False
  }]
  assert _calls(client, "modify") == [{
    "ReplicationGroupId": "oe-re-1-rg",
    "Engine": "valkey",
    "EngineVersion": "8.2",
    "CacheParameterGroupName": "valkey-pg",
    "ApplyImmediately": True
  }]
  assert _calls(client, "delete") == []
  assert sent == [{"status": "SUCCESS", "physical_id": "oe-re-1-rg", "reason": None,
                   "data": {"Engine": "valkey", "EngineVersion": "8.2.0", "Status": "available"}}]


def test_create_adopts_a_group_the_cluster_is_already_in(monkeypatch):
  client = FakeElastiCache([("available", "valkey", "8.2.0", "valkey-pg")], cluster_group="older-rg")
  module, sent = _load(monkeypatch, client)
  module.handler(_event(), None)
  assert client.calls == []
  assert sent[0]["status"] == "SUCCESS"
  assert sent[0]["physical_id"] == "older-rg"


def test_update_leaves_an_upgraded_group_alone(monkeypatch):
  client = FakeElastiCache([("available", "valkey", "8.2.0", "valkey-pg")])
  module, sent = _load(monkeypatch, client)
  module.handler(_event("Update"), None)
  assert client.calls == []
  assert sent[0]["status"] == "SUCCESS"
  assert sent[0]["physical_id"] == "oe-re-1-rg"


def test_update_applies_node_type_changes_to_the_group(monkeypatch):
  client = FakeElastiCache([("available", "valkey", "8.2.0", "valkey-pg")])
  module, sent = _load(monkeypatch, client)
  module.handler(_event("Update", CacheNodeType="cache.t3.small"), None)
  assert client.calls == [("modify", {
    "ReplicationGroupId": "oe-re-1-rg",
    "CacheNodeType": "cache.t3.small",
    "ApplyImmediately": True
  })]
  assert sent[0]["status"] == "SUCCESS"


def test_succeeds_while_the_engine_upgrade_is_still_running(monkeypatch):
  # the Lambda can't wait past its timeout; the user data wait covers the rest
  client = FakeElastiCache([
    ("available", "redis", "7.0.7", "redis-pg"),
    ("modifying", "redis", "7.0.7", "redis-pg"),
  ])
  module, sent = _load(monkeypatch, client)
  module.WAIT_SECONDS = 0
  module.handler(_event("Update"), None)
  assert len(_calls(client, "modify")) == 1
  assert sent[0]["status"] == "SUCCESS"
  assert sent[0]["data"]["Status"] == "modifying"


def test_refuses_a_node_type_change_while_the_engine_upgrade_runs(monkeypatch):
  client = FakeElastiCache([
    ("available", "redis", "7.0.7", "redis-pg"),
    ("modifying", "redis", "7.0.7", "redis-pg"),
  ])
  module, sent = _load(monkeypatch, client)
  module.WAIT_SECONDS = 0
  module.handler(_event("Update", CacheNodeType="cache.t3.small"), None)
  assert [c["Engine"] for c in _calls(client, "modify")] == ["valkey"]
  assert sent[0]["status"] == "FAILED"
  assert sent[0]["physical_id"] == "oe-re-1-rg"
  assert "separate stack update" in sent[0]["reason"]


@pytest.mark.parametrize("stack_status", [
  "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS", "DELETE_IN_PROGRESS", "ROLLBACK_IN_PROGRESS"])
def test_delete_of_a_redis_group_keeps_the_primary_cluster(monkeypatch, stack_status):
  # the update rolled back before the Valkey upgrade (or the stack is being
  # deleted): the cluster is the stack's original one
  client = FakeElastiCache([
    ("available", "redis", "7.0.7", "redis-pg"),
    ("deleting", "redis", "7.0.7", "redis-pg"),
    (None, None, None, None),
  ])
  module, sent = _load(monkeypatch, client, stack_status)
  module.handler(_event("Delete"), None)
  assert client.calls == [("delete", {"ReplicationGroupId": "oe-re-1-rg", "RetainPrimaryCluster": True})]
  assert sent == [{"status": "SUCCESS", "data": {}, "physical_id": "oe-re-1-rg", "reason": None}]


@pytest.mark.parametrize("stack_status", [
  "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS", "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", "UPDATE_ROLLBACK_IN_PROGRESS"])
def test_delete_leaves_a_valkey_group_when_the_stack_stays(monkeypatch, stack_status):
  # ElastiCache can't retain a Valkey primary ("Cannot retain primary cache
  # clusters when engine is Valkey"), and deleting the group would delete the
  # stack's cluster and its data
  client = FakeElastiCache([("available", "valkey", "8.2.0", "valkey-pg")])
  module, sent = _load(monkeypatch, client, stack_status)
  module.handler(_event("Delete"), None)
  assert client.calls == []
  assert sent[0]["status"] == "SUCCESS"


@pytest.mark.parametrize("stack_status", ["DELETE_IN_PROGRESS", "ROLLBACK_IN_PROGRESS"])
def test_delete_removes_a_valkey_group_with_the_stack(monkeypatch, stack_status):
  # and waits for the node to be gone too: until then CloudFormation can't
  # delete the parameter group it uses (seen in testing)
  client = FakeElastiCache([
    ("available", "valkey", "8.2.0", "valkey-pg"),
    ("deleting", "valkey", "8.2.0", "valkey-pg"),
    (None, None, None, None),
  ])
  client.cluster_gone_after = 2
  module, sent = _load(monkeypatch, client, stack_status)
  module.handler(_event("Delete"), None)
  assert client.calls == [("delete", {"ReplicationGroupId": "oe-re-1-rg", "RetainPrimaryCluster": False})]
  assert client.cluster_lookups_after_group == 3
  assert sent[0]["status"] == "SUCCESS"


def test_delete_of_a_group_that_is_already_gone(monkeypatch):
  client = FakeElastiCache([(None, None, None, None)])
  module, sent = _load(monkeypatch, client)
  module.handler(_event("Delete"), None)
  assert client.calls == []
  assert sent[0]["status"] == "SUCCESS"


def test_delete_after_a_create_that_never_made_a_group(monkeypatch):
  client = FakeElastiCache([("available", "redis", "7.0.7", "redis-pg")])
  module, sent = _load(monkeypatch, client)
  module.handler(_event("Delete", physical_id="2026/12/26/[$LATEST]abcdef"), None)
  assert client.i == 0
  assert client.calls == []
  assert sent[0]["status"] == "SUCCESS"


def test_delete_fails_rather_than_leave_the_cluster_in_a_group(monkeypatch):
  client = FakeElastiCache([
    ("available", "valkey", "8.2.0", "valkey-pg"),
    ("deleting", "valkey", "8.2.0", "valkey-pg"),
  ])
  module, sent = _load(monkeypatch, client, "DELETE_IN_PROGRESS")
  module.WAIT_SECONDS = 0
  module.handler(_event("Delete"), None)
  assert sent[0]["status"] == "FAILED"
  assert "still being deleted" in sent[0]["reason"]
