import importlib.util
import json
import os
import sys
import types

import pytest
from botocore.exceptions import ClientError

LAMBDA = os.path.join(os.path.dirname(__file__), "..", "lambda_generate_smtp_password.py")
NAME = "mystack/instance/credentials"
ARN = "arn:aws:secretsmanager:us-east-1:111111111111:secret:mystack/instance/credentials-AbCdEf"


def _error(code, message="error"):
  return ClientError({"Error": {"Code": code, "Message": message}}, "op")


class FakeSecretsManager:
  def __init__(self, existing=None, scheduled=False, missing=False, delete_error=None):
    self.existing = existing  # dict stored in the secret, or None
    self.scheduled = scheduled
    self.missing = missing
    self.delete_error = delete_error
    self.calls = []

  def create_secret(self, Name, SecretString):
    self.calls.append(("create", Name))
    if self.scheduled:
      raise _error("InvalidRequestException", "You can't create this secret because a secret with this name is already scheduled for deletion.")
    if self.existing is not None:
      raise _error("ResourceExistsException")
    self.existing = json.loads(SecretString)
    return {"ARN": ARN}

  def list_secrets(self, Filters):
    self.calls.append(("list", Filters))
    # the name filter is a prefix match
    return {"SecretList": [{"Name": NAME + "-other", "ARN": ARN + "x"}, {"Name": NAME, "ARN": ARN}]}

  def restore_secret(self, SecretId):
    self.calls.append(("restore", SecretId))
    self.scheduled = False
    return {"ARN": ARN}

  def get_secret_value(self, SecretId):
    self.calls.append(("get", SecretId))
    return {"SecretString": json.dumps(self.existing)}

  def update_secret(self, SecretId, SecretString):
    self.calls.append(("update", SecretId))
    self.existing = json.loads(SecretString)

  def delete_secret(self, **kwargs):
    self.calls.append(("delete", kwargs))
    if self.delete_error:
      raise self.delete_error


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
  spec = importlib.util.spec_from_file_location("lambda_generate_smtp_password_under_test", LAMBDA)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module, sent


def _event(request_type, physical_id=None):
  event = {
    "RequestType": request_type,
    "StackId": "arn:aws:cloudformation:us-east-1:111111111111:stack/mystack/abc",
    "ResourceProperties": {
      "access_key_id": "AKIAEXAMPLE",
      "aws_region": "us-east-1",
      "secret_access_key": "example-secret-key",
      "stack_name": "mystack"
    }
  }
  if physical_id:
    event["PhysicalResourceId"] = physical_id
  return event


def test_create_new_secret(monkeypatch):
  client = FakeSecretsManager()
  module, sent = _load(monkeypatch, client, "CREATE_IN_PROGRESS")
  module.handler(_event("Create"), None)
  assert sent == [{"status": "SUCCESS", "data": {"arn": ARN}, "physical_id": NAME, "reason": None}]
  assert set(client.existing) == {"access_key_id", "smtp_password", "secret_access_key"}


def test_smtp_password_is_unchanged(monkeypatch):
  # value computed with the 4.11.0 implementation for the same key and region
  module, _ = _load(monkeypatch, FakeSecretsManager())
  assert module.smtp_password("example-secret-key", "us-east-1") == "BDBVflznCMU0yBwu5uK8+0oxF/vOeRRQPjaUd8syZj7W"


def test_create_adopts_existing_secret_and_keeps_instance_keys(monkeypatch):
  client = FakeSecretsManager(existing={"access_key_id": "old", "secret_key": "app-generated"})
  module, sent = _load(monkeypatch, client, "CREATE_IN_PROGRESS")
  module.handler(_event("Create"), None)
  assert sent[0]["status"] == "SUCCESS"
  assert sent[0]["data"] == {"arn": ARN}
  assert ("update", ARN) in client.calls
  assert client.existing["secret_key"] == "app-generated"
  assert client.existing["access_key_id"] == "AKIAEXAMPLE"


def test_create_restores_secret_scheduled_for_deletion(monkeypatch):
  client = FakeSecretsManager(existing={"secret_key": "app-generated"}, scheduled=True)
  module, sent = _load(monkeypatch, client, "CREATE_IN_PROGRESS")
  module.handler(_event("Create"), None)
  assert sent[0]["status"] == "SUCCESS"
  assert ("restore", NAME) in client.calls
  assert client.existing["secret_key"] == "app-generated"
  assert client.existing["access_key_id"] == "AKIAEXAMPLE"


def test_update_keeps_physical_id(monkeypatch):
  client = FakeSecretsManager(existing={"access_key_id": "old"})
  module, sent = _load(monkeypatch, client)
  module.handler(_event("Update", "2026/12/01/[$LATEST]abcdef"), None)
  assert sent[0]["status"] == "SUCCESS"
  assert sent[0]["physical_id"] == "2026/12/01/[$LATEST]abcdef"


def test_update_with_unchanged_values_does_not_write(monkeypatch):
  client = FakeSecretsManager()
  module, _ = _load(monkeypatch, client)
  module.handler(_event("Create"), None)
  client.calls.clear()
  module.handler(_event("Update", NAME), None)
  assert not [c for c in client.calls if c[0] == "update"]


@pytest.mark.parametrize("status", ["DELETE_IN_PROGRESS", "ROLLBACK_IN_PROGRESS"])
def test_delete_with_stack_schedules_secret_deletion(monkeypatch, status):
  client = FakeSecretsManager(existing={})
  module, sent = _load(monkeypatch, client, status)
  module.handler(_event("Delete", "2026/12/01/[$LATEST]abcdef"), None)
  assert ("delete", {"SecretId": NAME, "RecoveryWindowInDays": 7}) in client.calls
  assert sent == [{"status": "SUCCESS", "data": {}, "physical_id": "2026/12/01/[$LATEST]abcdef", "reason": None}]


@pytest.mark.parametrize("status", ["UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", "UPDATE_ROLLBACK_IN_PROGRESS", "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"])
def test_delete_during_update_keeps_secret(monkeypatch, status):
  client = FakeSecretsManager(existing={})
  module, sent = _load(monkeypatch, client, status)
  module.handler(_event("Delete", NAME), None)
  assert not [c for c in client.calls if c[0] == "delete"]
  assert sent[0]["status"] == "SUCCESS"


@pytest.mark.parametrize("error", [
  _error("ResourceNotFoundException"),
  _error("InvalidRequestException", "You can't perform this operation on the secret because it was marked for deletion."),
])
def test_delete_of_missing_or_already_scheduled_secret_succeeds(monkeypatch, error):
  client = FakeSecretsManager(delete_error=error)
  module, sent = _load(monkeypatch, client, "DELETE_IN_PROGRESS")
  module.handler(_event("Delete", NAME), None)
  assert sent[0]["status"] == "SUCCESS"


def test_delete_fails_on_unexpected_error(monkeypatch):
  client = FakeSecretsManager(delete_error=_error("AccessDeniedException"))
  module, sent = _load(monkeypatch, client, "DELETE_IN_PROGRESS")
  module.handler(_event("Delete", NAME), None)
  assert sent[0]["status"] == "FAILED"
  assert sent[0]["physical_id"] == NAME
