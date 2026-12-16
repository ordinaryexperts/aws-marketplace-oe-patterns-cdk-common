from aws_cdk import (
  assertions,
  Stack
)

from oe_patterns_cdk_common.vpc import Vpc
from oe_patterns_cdk_common.elasticache_cluster import ElasticacheRedis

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

import os
import re
import stat
import subprocess
import tempfile

from aws_cdk import Fn

from oe_patterns_cdk_common.asg import Asg
from oe_patterns_cdk_common.elasticache_cluster import ElasticacheMemcached


def _redis_stack():
  stack = Stack()
  vpc = Vpc(stack, "TestVpc")
  redis = ElasticacheRedis(stack, "Redis", vpc=vpc)
  return stack, vpc, redis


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


def test_wait_for_endpoint_user_data_custom_prefix_and_signal_resource():
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data(var_prefix="CACHE", signal_resource="AppAsg")

  assert "export CACHE_HOST CACHE_PORT" in snippet
  assert "REDIS_" not in snippet
  assert "--resource AppAsg " in snippet


def test_wait_for_endpoint_user_data_rejects_bad_prefix():
  _, _, redis = _redis_stack()
  for bad in ["", "redis", "1REDIS", "RE-DIS", "RE DIS"]:
    try:
      redis.wait_for_endpoint_user_data(var_prefix=bad)
    except ValueError:
      continue
    assert False, f"var_prefix {bad!r} should be rejected"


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
  assert "${RedisCluster}" in body
  # RedisCluster is resolved by Fn::Sub as an implicit Ref, not a variable.
  assert "RedisCluster" not in sub[1]


def test_memcached_wait_for_endpoint_uses_configuration_endpoint():
  stack = Stack()
  vpc = Vpc(stack, "TestVpc")
  memcached = ElasticacheMemcached(stack, "ElastiCache", vpc=vpc)
  snippet = memcached.wait_for_endpoint_user_data()

  assert "ConfigurationEndpoint.Address" in snippet
  assert "--cache-cluster-id ${ElastiCacheCluster}" in snippet
  assert "export MEMCACHED_HOST MEMCACHED_PORT" in snippet

  policy = memcached.describe_policy()
  assert policy.policy_name == "AllowDescribeElastiCacheCluster"


# --- run the snippet against a stub aws CLI --------------------------------

def _fn_sub(snippet, values):
  # Minimal stand-in for CloudFormation's Fn::Sub.
  def repl(match):
    name = match.group(1)
    assert name in values, f"unresolved Fn::Sub name {name}"
    return values[name]
  return re.sub(r"\$\{([^}!]*)\}", repl, snippet)


def _write_exe(path, body):
  with open(path, "w") as f:
    f.write(body)
  os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def _run_snippet(snippet, responses):
  """Run snippet with a stub `aws` that prints `responses` in turn (repeating
  the last one) and a stub `cfn-signal` that records its arguments."""
  tmp = tempfile.mkdtemp()
  responses_file = os.path.join(tmp, "responses")
  with open(responses_file, "w") as f:
    f.write("\n".join(responses) + "\n")
  _write_exe(os.path.join(tmp, "aws"), f"""#!/bin/bash
echo "$*" >> {tmp}/aws.calls
n=$(wc -l < {tmp}/aws.calls)
total=$(wc -l < {responses_file})
[ "$n" -gt "$total" ] && n=$total
line=$(sed -n "${{n}}p" {responses_file})
[ "$line" = "ERROR" ] && {{ echo "An error occurred (AccessDenied)" >&2; exit 254; }}
printf '%s\\n' "$line" | tr ' ' '\\t'
""")
  _write_exe(os.path.join(tmp, "cfn-signal"), f"""#!/bin/bash
echo "$*" >> {tmp}/cfn-signal.calls
""")
  script = _fn_sub(snippet, {
    "RedisCluster": "oe-redis-abc123",
    "AWS::Region": "us-east-1",
    "AWS::StackName": "test-stack",
  })
  # Run the way cloud-init runs pattern user data: errexit on.
  script = "set -o errexit\n" + script + '\nenv | grep "^REDIS_" | sort\n'
  result = subprocess.run(
    ["bash", "-c", script],
    capture_output=True,
    text=True,
    env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"},
    timeout=60
  )
  def read(name):
    p = os.path.join(tmp, name)
    return open(p).read().splitlines() if os.path.exists(p) else []
  return result, read("aws.calls"), read("cfn-signal.calls")


def test_wait_for_endpoint_user_data_waits_then_exports():
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data(poll_interval_seconds=0)
  result, aws_calls, signals = _run_snippet(snippet, [
    "creating None None",
    "ERROR",
    "creating None None",
    "available host.example 6379",
  ])
  print(result.stdout, result.stderr)

  assert result.returncode == 0
  assert "REDIS_HOST=host.example" in result.stdout.splitlines()
  assert "REDIS_PORT=6379" in result.stdout.splitlines()
  assert len(aws_calls) == 4
  assert "elasticache describe-cache-clusters" in aws_calls[0]
  assert "--cache-cluster-id oe-redis-abc123" in aws_calls[0]
  assert "--region us-east-1" in aws_calls[0]
  assert signals == []


def test_wait_for_endpoint_user_data_times_out_and_signals_failure():
  _, _, redis = _redis_stack()
  snippet = redis.wait_for_endpoint_user_data(timeout_seconds=2, poll_interval_seconds=1)
  result, aws_calls, signals = _run_snippet(snippet, ["creating None None"])
  print(result.stdout, result.stderr)

  assert result.returncode == 1
  assert "REDIS_HOST=" not in result.stdout
  assert "oe-redis-abc123" in result.stdout + result.stderr
  assert "last status: creating" in result.stdout + result.stderr
  assert signals == ["--exit-code 1 --stack test-stack --resource Asg --region us-east-1"]
  assert len(aws_calls) >= 2
