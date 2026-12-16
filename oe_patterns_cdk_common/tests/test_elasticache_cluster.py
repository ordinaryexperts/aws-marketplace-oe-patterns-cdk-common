import os
import re
import stat
import subprocess

import pytest

from aws_cdk import (
  assertions,
  Stack
)

from oe_patterns_cdk_common.asg import Asg
from oe_patterns_cdk_common.vpc import Vpc
from oe_patterns_cdk_common.elasticache_cluster import (
  ElasticacheMemcached,
  ElasticacheRedis
)

def test_elasticache_cluster():
  stack = Stack()
  vpc = Vpc(stack, "TestVpc")
  ElasticacheRedis(stack, "TestRedis", vpc=vpc)
  template = assertions.Template.from_stack(stack)
  # import json; print(json.dumps(template.to_json(), indent=4, sort_keys=True))

  template.resource_count_is("AWS::ElastiCache::CacheCluster", 1)

def test_elasticache_cluster_custom_parameters():
  stack = Stack()
  vpc = Vpc(stack, "TestVpc")
  custom_params = {
    'test': 'value'
  }
  ElasticacheRedis(stack, "TestRedis", vpc=vpc, custom_parameters=custom_params)
  template = assertions.Template.from_stack(stack)
  # import json; print(json.dumps(template.to_json(), indent=4, sort_keys=True))

  group = template.find_resources("AWS::ElastiCache::ParameterGroup")
  assert group['TestRedisParameterGroup']['Properties']['Properties']['test'] == 'value'


# --- endpoint wait helpers -------------------------------------------------
#
# CloudFormation lets resources that depend on an AWS::ElastiCache::CacheCluster
# start at the cluster's CONFIGURATION_COMPLETE event, before the node has an
# endpoint, so Fn::GetAtt <Cluster>.RedisEndpoint.* can resolve to "". These
# helpers look the endpoint up at boot instead.

def _redis_stack():
  stack = Stack()
  vpc = Vpc(stack, "TestVpc")
  redis = ElasticacheRedis(stack, "Redis", vpc=vpc)
  return stack, vpc, redis


def _memcached_stack():
  stack = Stack()
  vpc = Vpc(stack, "TestVpc")
  memcached = ElasticacheMemcached(stack, "ElastiCache", vpc=vpc)
  return stack, vpc, memcached


def test_describe_policy_is_scoped_to_the_cluster():
  stack, vpc, redis = _redis_stack()
  policy = redis.describe_policy()
  Asg(
    stack,
    "Asg",
    ami_id="test",
    additional_iam_role_policies=[policy],
    user_data_contents="#!/bin/bash\n",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)

  role = template.find_resources("AWS::IAM::Role")["AsgInstanceRole"]
  policies = {p["PolicyName"]: p for p in role["Properties"]["Policies"]}
  assert "AllowDescribeRedisCluster" in policies
  statements = policies["AllowDescribeRedisCluster"]["PolicyDocument"]["Statement"]
  assert len(statements) == 1
  statement = statements[0]
  assert statement["Effect"] == "Allow"
  assert statement["Action"] == "elasticache:DescribeCacheClusters"
  assert statement["Resource"] == {
    "Fn::Join": ["", [
      "arn:", {"Ref": "AWS::Partition"},
      ":elasticache:", {"Ref": "AWS::Region"},
      ":", {"Ref": "AWS::AccountId"},
      ":cluster:", {"Ref": "RedisCluster"}
    ]]
  }


def test_wait_for_endpoint_user_data_references_logical_id():
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data()

  assert "RedisEndpoint" not in snippet
  assert "--cache-cluster-id ${RedisCluster}" in snippet
  assert "export REDIS_HOST REDIS_PORT" in snippet
  assert "cfn-signal --exit-code 1 --stack ${AWS::StackName} --resource Asg --region ${AWS::Region}" in snippet


def test_wait_for_endpoint_user_data_bounds_each_aws_call():
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data()
  assert "--cli-connect-timeout 10" in snippet
  assert "--cli-read-timeout 20" in snippet


def test_wait_for_endpoint_user_data_sets_ifs_for_the_parse():
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data()
  assert r"IFS=$' \t\n' read -r REDIS_STATUS REDIS_HOST REDIS_PORT <<< " in snippet


def test_wait_for_endpoint_user_data_custom_prefix_and_signal_resource():
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data(var_prefix="CACHE", signal_resource="AppAsg")

  assert "export CACHE_HOST CACHE_PORT" in snippet
  assert "REDIS_" not in snippet
  assert "--resource AppAsg " in snippet


@pytest.mark.parametrize("bad", ["", "redis", "1REDIS", "RE-DIS", "RE DIS"])
def test_wait_for_endpoint_user_data_rejects_bad_prefix(bad):
  _, _, redis = _redis_stack()
  with pytest.raises(ValueError):
    redis.wait_for_endpoint_user_data(var_prefix=bad)


def test_wait_for_endpoint_user_data_only_subs_cloudformation_names():
  # Every ${...} in the snippet must be a CloudFormation name for Fn::Sub;
  # the snippet's own shell variables must use the brace-free $VAR form.
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data()
  assert set(re.findall(r"\$\{([^}]*)\}", snippet)) == {
    "RedisCluster", "AWS::Region", "AWS::StackName"
  }


def test_wait_for_endpoint_user_data_synthesizes_in_asg():
  stack, vpc, redis = _redis_stack()
  Asg(
    stack,
    "Asg",
    ami_id="test",
    additional_iam_role_policies=[redis.describe_policy()],
    user_data_contents="#!/bin/bash\n" + redis.wait_for_endpoint_user_data() + 'echo "$REDIS_HOST:$REDIS_PORT"\n',
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  lt = template.find_resources("AWS::EC2::LaunchTemplate")["AsgLaunchTemplate"]
  sub = lt["Properties"]["LaunchTemplateData"]["UserData"]["Fn::Base64"]["Fn::Sub"]
  body = sub[0]
  assert "RedisEndpoint" not in body
  assert "describe-cache-clusters" in body
  assert "${RedisCluster}" in body
  # RedisCluster is resolved by Fn::Sub as an implicit Ref, not a variable.
  assert "RedisCluster" not in sub[1]


def test_memcached_wait_for_endpoint_uses_configuration_endpoint():
  _, _, memcached = _memcached_stack()
  snippet = memcached.wait_for_endpoint_user_data()

  assert "ConfigurationEndpoint.Address" in snippet
  assert "--cache-cluster-id ${ElastiCacheCluster}" in snippet
  assert "export MEMCACHED_HOST MEMCACHED_PORT" in snippet

  policy = memcached.describe_policy()
  assert policy.policy_name == "AllowDescribeElastiCacheCluster"


# --- run the snippet against a stub aws CLI --------------------------------

PRELUDES = ["", "set -e", "set -u", "set -euo pipefail"]


def _fn_sub(snippet, values):
  # Minimal stand-in for CloudFormation's Fn::Sub.
  def repl(match):
    name = match.group(1)
    assert name in values, f"unresolved Fn::Sub name {name}"
    return values[name]
  return re.sub(r"\$\{([^}!]*)\}", repl, snippet)


def _write_exe(path, body):
  path.write_text(body)
  path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run_snippet(tmp_path, cluster, snippet, responses, prelude="", prefix="REDIS"):
  """Run snippet with a stub `aws` that prints `responses` in turn (repeating
  the last one; "ERROR" makes it fail) and a stub `cfn-signal` that records
  its arguments. Prints the exported <prefix>_* variables, then the names of
all <prefix>_* shell variables left set (as "SHELLVAR <name>")."""
  responses_file = tmp_path / "responses"
  responses_file.write_text("\n".join(responses) + "\n")
  aws_calls = tmp_path / "aws.calls"
  signal_calls = tmp_path / "cfn-signal.calls"
  _write_exe(tmp_path / "aws", f"""#!/bin/bash
echo "$*" >> {aws_calls}
n=$(wc -l < {aws_calls})
total=$(wc -l < {responses_file})
[ "$n" -gt "$total" ] && n=$total
line=$(sed -n "${{n}}p" {responses_file})
if [ "$line" = "ERROR" ]; then echo "An error occurred (AccessDenied)" >&2; exit 254; fi
printf '%s\\n' "$line" | tr ' ' '\\t'
""")
  _write_exe(tmp_path / "cfn-signal", f"""#!/bin/bash
echo "$*" >> {signal_calls}
""")
  script = _fn_sub(snippet, {
    cluster: "oe-cache-abc123",
    "AWS::Region": "us-east-1",
    "AWS::StackName": "test-stack",
  })
  script = (
    prelude + "\n" + script +
    f'\nenv | grep "^{prefix}_" | sort\n'
    f'compgen -v "{prefix}_" | sed "s/^/SHELLVAR /"\n'
  )
  result = subprocess.run(
    ["bash", "-c", script],
    capture_output=True,
    text=True,
    env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
    timeout=60
  )
  def read(p):
    return p.read_text().splitlines() if p.exists() else []
  return result, read(aws_calls), read(signal_calls)


@pytest.mark.parametrize("prelude", PRELUDES)
def test_wait_for_endpoint_user_data_waits_then_exports(tmp_path, prelude):
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data(poll_interval_seconds=0)
  result, aws_calls, signals = _run_snippet(tmp_path, "RedisCluster", snippet, [
    "creating None None",
    "ERROR",
    "creating None None",
    "available host.example 6379",
  ], prelude=prelude)
  print(result.stdout, result.stderr)

  assert result.returncode == 0
  lines = result.stdout.splitlines()
  assert "REDIS_HOST=host.example" in lines
  assert "REDIS_PORT=6379" in lines
  assert len(aws_calls) == 4
  assert "elasticache describe-cache-clusters" in aws_calls[0]
  assert "--cache-cluster-id oe-cache-abc123" in aws_calls[0]
  assert "--region us-east-1" in aws_calls[0]
  assert signals == []
  # Only the two exported variables are left behind.
  assert sorted(l for l in lines if l.startswith("SHELLVAR ")) == [
    "SHELLVAR REDIS_HOST",
    "SHELLVAR REDIS_PORT",
  ]


def test_wait_for_endpoint_user_data_ignores_caller_ifs(tmp_path):
  # With the caller's IFS=$'\n' a bare `read` would put the whole line in
  # <P>_STATUS and never see "available"; the short timeout makes that fail fast.
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data(timeout_seconds=3, poll_interval_seconds=1)
  result, _, _ = _run_snippet(tmp_path, "RedisCluster", snippet, [
    "available host.example 6379",
  ], prelude="IFS=$'\\n'")
  print(result.stdout, result.stderr)

  assert result.returncode == 0
  lines = result.stdout.splitlines()
  assert "REDIS_HOST=host.example" in lines
  assert "REDIS_PORT=6379" in lines


@pytest.mark.parametrize("prelude", PRELUDES)
def test_memcached_wait_for_endpoint_user_data_exports(tmp_path, prelude):
  _, _, memcached = _memcached_stack()
  snippet = memcached.wait_for_endpoint_user_data(poll_interval_seconds=0)
  result, aws_calls, signals = _run_snippet(tmp_path, "ElastiCacheCluster", snippet, [
    "creating None None",
    "available cfg.host 11211",
  ], prelude=prelude, prefix="MEMCACHED")
  print(result.stdout, result.stderr)

  assert result.returncode == 0
  lines = result.stdout.splitlines()
  assert "MEMCACHED_HOST=cfg.host" in lines
  assert "MEMCACHED_PORT=11211" in lines
  assert len(aws_calls) == 2
  assert signals == []


@pytest.mark.parametrize("prelude", PRELUDES)
def test_wait_for_endpoint_user_data_times_out_and_signals_failure(tmp_path, prelude):
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data(timeout_seconds=2, poll_interval_seconds=1)
  result, aws_calls, signals = _run_snippet(
    tmp_path, "RedisCluster", snippet, ["creating None None"], prelude=prelude)
  print(result.stdout, result.stderr)

  assert result.returncode == 1
  assert "REDIS_HOST=" not in result.stdout
  assert "oe-cache-abc123" in result.stdout + result.stderr
  assert "last status: creating" in result.stdout + result.stderr
  assert signals == ["--exit-code 1 --stack test-stack --resource Asg --region us-east-1"]
  assert len(aws_calls) >= 2
