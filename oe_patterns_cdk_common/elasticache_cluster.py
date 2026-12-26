import os
import re

from aws_cdk import (
    Aws,
    aws_ec2,
    aws_elasticache,
    aws_iam,
    aws_lambda,
    CfnParameter,
    CustomResource,
    Duration,
    Fn
)

from constructs import Construct
from oe_patterns_cdk_common.vpc import Vpc

class ElasticacheCluster(Construct):
    def __init__(
            self,
            scope: Construct,
            id: str,
            vpc: Vpc,
            allowed_instance_types: 'list[str]' = [],
            custom_parameters: dict = {},
            default_instance_type: str = 'cache.t4g.micro',
            **props):
        super().__init__(scope, id, **props)

        self.id = id
        self.allowed_instance_types = allowed_instance_types
        self.default_instance_type = default_instance_type
        self.default_allowed_instance_types = [
            "cache.m6g.large",
            "cache.m6g.xlarge",
            "cache.m6g.2xlarge",
            "cache.m6g.4xlarge",
            "cache.m6g.8xlarge",
            "cache.m6g.12xlarge",
            "cache.m6g.16xlarge",
            "cache.m5.large",
            "cache.m5.xlarge",
            "cache.m5.2xlarge",
            "cache.m5.4xlarge",
            "cache.m5.12xlarge",
            "cache.m5.24xlarge",
            "cache.m4.large",
            "cache.m4.xlarge",
            "cache.m4.2xlarge",
            "cache.m4.4xlarge",
            "cache.m4.10xlarge",
            "cache.t4g.micro",
            "cache.t4g.small",
            "cache.t4g.medium",
            "cache.t3.micro",
            "cache.t3.small",
            "cache.t3.medium",
            "cache.r6g.large",
            "cache.r6g.xlarge",
            "cache.r6g.2xlarge",
            "cache.r6g.4xlarge",
            "cache.r6g.8xlarge",
            "cache.r6g.12xlarge",
            "cache.r6g.16xlarge",
            "cache.r5.large",
            "cache.r5.xlarge",
            "cache.r5.2xlarge",
            "cache.r5.4xlarge",
            "cache.r5.12xlarge",
            "cache.r5.24xlarge",
            "cache.r4.large",
            "cache.r4.xlarge",
            "cache.r4.2xlarge",
            "cache.r4.4xlarge",
            "cache.r4.8xlarge",
            "cache.r4.16xlarge"
        ]

        self.elasticache_cluster_cache_node_type_param = CfnParameter(
            self,
            "ElastiCacheClusterCacheNodeType",
            allowed_values=self.allowed_instance_types if self.allowed_instance_types else self.default_allowed_instance_types,
            default=self.default_instance_type,
            description="Required: Instance type for the cluster nodes."
        )
        self.elasticache_cluster_cache_node_type_param.override_logical_id(f"{id}ClusterCacheNodeType")
        self.elasticache_cluster_num_cache_nodes_param = CfnParameter(
            self,
            "ElastiCacheClusterNumCacheNodes",
            default=1,
            description="Required: The number of cache nodes in the cluster.",
            min_value=1,
            max_value=20,
            type="Number"
        )
        self.elasticache_cluster_num_cache_nodes_param.override_logical_id(f"{id}ClusterNumCacheNodes")
        self.sg = aws_ec2.CfnSecurityGroup(
            self,
            "ElastiCacheSg",
            group_description="ElastiCache SG",
            security_group_egress=[
                aws_ec2.CfnSecurityGroup.EgressProperty(
                    ip_protocol="-1",
                    cidr_ip="0.0.0.0/0",
                    description="all IPv4 egress traffic allowed"
                )
            ],
            vpc_id=vpc.id()
        )
        self.sg.override_logical_id(f"{id}Sg")
        self.elasticache_subnet_group = aws_elasticache.CfnSubnetGroup(
            self,
            "ElastiCacheSubnetGroup",
            description="ElastiCache subnet group",
            subnet_ids=vpc.private_subnet_ids()
        )
        self.elasticache_subnet_group.override_logical_id(f"{id}SubnetGroup")

        self.elasticache_parameter_group = aws_elasticache.CfnParameterGroup(
            self,
            "ElastiCacheParameterGroup",
            cache_parameter_group_family=self.parameter_group_family,
            description="ElastiCache parameter group",
            properties=custom_parameters
        )
        self.elasticache_parameter_group.override_logical_id(f"{id}ParameterGroup")

        if self.engine == "redis":
            az_mode = Aws.NO_VALUE
        else:
            az_mode = "cross-az" # TODO fix for memcached case of single node
        self.elasticache_cluster = aws_elasticache.CfnCacheCluster(
            self,
            "ElastiCacheCluster",
            az_mode=az_mode,
            cache_node_type=self.elasticache_cluster_cache_node_type_param.value_as_string,
            cache_parameter_group_name=self.elasticache_parameter_group.ref,
            cache_subnet_group_name=self.elasticache_subnet_group.ref,
            engine=self.engine,
            engine_version=self.engine_version,
            num_cache_nodes=self.elasticache_cluster_num_cache_nodes_param.value_as_number,
            vpc_security_group_ids=[ self.sg.ref ]
        )
        self.cluster_logical_id = f"{id}Cluster"
        self.elasticache_cluster.override_logical_id(self.cluster_logical_id)

    # Fn::GetAtt <Cluster>.RedisEndpoint.* (or .ConfigurationEndpoint.* for
    # Memcached) is not safe to use in ASG user data. CloudFormation lets
    # resources that depend on an AWS::ElastiCache::CacheCluster start at the
    # cluster's CONFIGURATION_COMPLETE event, about a second after creation
    # begins and before the node has an endpoint. If the launch template is
    # created in that window the attributes resolve to empty strings and first
    # boot breaks. describe_policy() and wait_for_endpoint_user_data() look the
    # endpoint up at boot instead:
    #
    #   redis = ElasticacheRedis(self, "Redis", vpc=vpc)
    #   asg = Asg(
    #       self, "Asg",
    #       additional_iam_role_policies=[redis.describe_policy()],
    #       user_data_contents=user_data_contents,  # see below
    #       ...)
    #
    # and in the pattern's user_data.sh, before the app config is written,
    # paste the snippet in (e.g. with a placeholder line that the stack
    # replaces with redis.wait_for_endpoint_user_data()), then use
    # $REDIS_HOST / $REDIS_PORT instead of ${RedisCluster.RedisEndpoint.*}.

    def describe_policy(self):
        """IAM role policy allowing elasticache:DescribeCacheClusters on this
        cluster only. Pass it to Asg(additional_iam_role_policies=[...]); the
        snippet from wait_for_endpoint_user_data() needs it."""
        return aws_iam.CfnRole.PolicyProperty(
            policy_document=aws_iam.PolicyDocument(
                statements=[
                    aws_iam.PolicyStatement(
                        effect=aws_iam.Effect.ALLOW,
                        actions=[
                            "elasticache:DescribeCacheClusters"
                        ],
                        resources=[
                            f"arn:{Aws.PARTITION}:elasticache:{Aws.REGION}:{Aws.ACCOUNT_ID}:cluster:{self.elasticache_cluster.ref}"
                        ]
                    )
                ]
            ),
            policy_name=f"AllowDescribe{self.cluster_logical_id}"
        )

    def wait_for_endpoint_user_data(
            self,
            var_prefix: str = None,
            timeout_seconds: int = 300,
            signal_resource: str = "Asg",
            poll_interval_seconds: int = 10):
        """Bash snippet for Fn::Sub-processed ASG user data (Asg's
        user_data_contents). It polls DescribeCacheClusters until the cluster
        is `available` and has an endpoint, then exports <var_prefix>_HOST and
        <var_prefix>_PORT. If that doesn't happen within timeout_seconds it
        sends cfn-signal FAILURE for signal_resource and exits 1.

        var_prefix defaults to the engine name: REDIS for ElasticacheRedis,
        MEMCACHED for ElasticacheMemcached. The ASG's instance role needs
        describe_policy(). Put the snippet before the app config is written
        and use $REDIS_HOST / $REDIS_PORT in place of
        ${RedisCluster.RedisEndpoint.Address} / .Port.

        Timeout budget: the wait runs inside the ASG's CreationPolicy window,
        so add timeout_seconds to your ASG's create_and_update_timeout_minutes
        (Pixelfed uses 25).

        The cluster is referenced as ${<logical id>} so Fn::Sub resolves it
        as a Ref (the cluster name). The snippet's own shell variables are
        written as brace-free $VAR so Fn::Sub leaves them alone."""
        if var_prefix is None:
            var_prefix = self.engine.upper()
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", var_prefix or ""):
            raise ValueError(f"var_prefix must be an upper-case shell variable name, got {var_prefix!r}")
        if not re.fullmatch(r"[A-Za-z0-9]+", signal_resource or ""):
            raise ValueError(f"signal_resource must be a CloudFormation logical ID, got {signal_resource!r}")
        if timeout_seconds < 1 or poll_interval_seconds < 0:
            raise ValueError("timeout_seconds must be >= 1 and poll_interval_seconds >= 0")

        if self.engine == "redis":
            endpoint = "CacheNodes[0].Endpoint"
        else:
            # Memcached clients use the cluster's configuration endpoint.
            endpoint = "ConfigurationEndpoint"

        p = var_prefix
        cluster = "${" + self.cluster_logical_id + "}"
        return f"""
# {self.cluster_logical_id} endpoint
# Looked up at boot rather than with Fn::GetAtt: CloudFormation can create the
# launch template before the cluster has an endpoint, and the GetAtt then
# resolves to an empty string. Waiting for "available" also means the cache
# accepts connections before the app starts. Generated by oe-patterns-cdk-common.
{p}_HOST=""
{p}_PORT=""
{p}_STATUS="unknown"
{p}_DEADLINE=$(( $(date +%s) + {timeout_seconds} ))
while true; do
  IFS=$' \\t\\n' read -r {p}_STATUS {p}_HOST {p}_PORT <<< "$(aws elasticache describe-cache-clusters \\
      --region ${{AWS::Region}} \\
      --cli-connect-timeout 10 \\
      --cli-read-timeout 20 \\
      --cache-cluster-id {cluster} \\
      --show-cache-node-info \\
      --query 'CacheClusters[0].[CacheClusterStatus,{endpoint}.Address,{endpoint}.Port]' \\
      --output text || true)"
  if [ -z "${p}_STATUS" ]; then
    {p}_STATUS="unknown"
  fi
  if [ "${p}_STATUS" = "available" ] && [ -n "${p}_HOST" ] && [ "${p}_HOST" != "None" ] && [ -n "${p}_PORT" ] && [ "${p}_PORT" != "None" ]; then
    break
  fi
  {p}_HOST=""
  {p}_PORT=""
  if [ "$(date +%s)" -ge "${p}_DEADLINE" ]; then
    echo "ERROR: ElastiCache cluster {cluster} has no endpoint after {timeout_seconds} seconds (last status: ${p}_STATUS)"
    cfn-signal --exit-code 1 --stack ${{AWS::StackName}} --resource {signal_resource} --region ${{AWS::Region}}
    exit 1
  fi
  echo "waiting for ElastiCache cluster {cluster} (status: ${p}_STATUS)"
  sleep {poll_interval_seconds}
done
unset {p}_STATUS {p}_DEADLINE
export {p}_HOST {p}_PORT
echo "ElastiCache cluster {cluster} endpoint: ${p}_HOST:${p}_PORT"
"""

    def metadata_parameter_group(self):
        return [
            {
                "Label": {
                    "default": "ElastiCache Configuration"
                },
                "Parameters": [
                    self.elasticache_cluster_cache_node_type_param.logical_id,
                    self.elasticache_cluster_num_cache_nodes_param.logical_id
                ]
            }
        ]

    def metadata_parameter_labels(self):
        return {
            self.elasticache_cluster_cache_node_type_param.logical_id: {
                "default": "ElastiCache Instance Type"
            },
            self.elasticache_cluster_num_cache_nodes_param.logical_id: {
                "default": "ElastiCache Cache Nodes Number"
            }
        }

class ElasticacheMemcached(ElasticacheCluster):
    def __init__(
            self,
            scope: Construct,
            id: str,
            vpc: Vpc,
            allowed_instance_types: 'list[str]' = [],
            custom_parameters: dict = {},
            default_instance_type: str = 'cache.t3.micro',
            **props):

        self.engine = "memcached"
        self.engine_version = "1.6.6"
        self.parameter_group_family = "memcached1.6"
        self.port = 11211

        super().__init__(
            scope,
            id,
            vpc=vpc,
            allowed_instance_types=allowed_instance_types,
            custom_parameters=custom_parameters,
            default_instance_type=default_instance_type,
            **props)

class ElasticacheRedis(ElasticacheCluster):
    def __init__(
            self,
            scope: Construct,
            id: str,
            vpc: Vpc,
            allowed_instance_types: 'list[str]' = [],
            custom_parameters: dict = {},
            default_instance_type: str = 'cache.t3.micro',
            **props):

        self.engine = "redis"
        self.engine_version = "7.0"
        self.parameter_group_family = "redis7"
        self.port = 6379

        super().__init__(
            scope,
            id,
            vpc=vpc,
            allowed_instance_types=allowed_instance_types,
            custom_parameters=custom_parameters,
            default_instance_type=default_instance_type,
            **props)



# Returns the NodeType it was created with, on every later update too (kept in
# the physical id). ElasticacheValkey's wrapped cluster takes its node type
# from here so that changing the node type parameter never modifies it.
NODE_TYPE_PIN_CODE = '''import cfnresponse

def handler(event, context):
    try:
        if event["RequestType"] == "Create":
            value = event["ResourceProperties"]["NodeType"]
        else:
            value = event["PhysicalResourceId"].split("|", 1)[1]
        cfnresponse.send(event, context, cfnresponse.SUCCESS, {"NodeType": value}, "node-type-pin|" + value)
    except Exception as e:
        cfnresponse.send(event, context, cfnresponse.FAILED, {}, event.get("PhysicalResourceId"), reason=str(e))
'''


class ElasticacheValkey(ElasticacheRedis):
    """Valkey cache that existing ElasticacheRedis stacks can update to in
    place, keeping their data and endpoints.

    CloudFormation can't do this with one resource: AWS::ElastiCache::CacheCluster
    only runs memcached/redis (changing Engine replaces it, losing the data),
    and CreateReplicationGroup rejects Engine/EngineVersion/
    CacheParameterGroupName when given PrimaryClusterId. So this construct
    keeps ElasticacheRedis's resources exactly as they are (same logical IDs:
    <id>Cluster, <id>ParameterGroup, <id>Sg, <id>SubnetGroup and the two
    parameters) and adds:

    * <id>ValkeyParameterGroup: the same custom_parameters in the valkey
      family,
    * <id>ReplicationGroup (Custom::ValkeyReplicationGroup): wraps the
      existing cluster in a single-node replication group (no data movement;
      the cluster's node endpoint keeps working) and runs
      ModifyReplicationGroup to Valkey. ElastiCache does that in place: it
      replicates the data to new Valkey nodes and fails over; reads are
      served throughout and writes pause for a few seconds at failover. It is
      a custom resource because deleting a native ReplicationGroup also
      deletes its member clusters: a rolled-back update would destroy the
      stack's original cluster. This one never deletes the cluster outside a
      stack deletion: a Redis OSS group is deleted with RetainPrimaryCluster,
      and a Valkey group (ElastiCache can't retain a Valkey primary) is left
      in place when an update rolls back and adopted by the next update,
    * <id>ClusterNodeTypePin (see below).

    A new stack goes through the same steps (Redis OSS 7.0 cluster, wrap,
    upgrade), so new and updated stacks end up identical. Swap
    ElasticacheRedis(self, "Redis", ...) for ElasticacheValkey(self, "Redis",
    ...) with the same id to migrate a pattern.

    After the upgrade the CacheCluster resource still says redis/7.0 in the
    template. CloudFormation only acts on it when one of its properties
    changes, and it must not change: ElastiCache rejects modifying a cluster
    that belongs to a replication group, and the rollback fails the same way.
    So its node type comes from <id>ClusterNodeTypePin, which keeps the value
    it was created with, and changes to the node type parameter are applied to
    the replication group by <id>ReplicationGroup. Don't change the node type in
    the stack update that introduces this construct: the cluster is resized
    before it is wrapped, and if that update later rolls back, CloudFormation
    can't resize the now-wrapped cluster back. Use describe_policy() and
    wait_for_endpoint_user_data() (both target the replication group here,
    and the wait also waits for the engine to be Valkey) as with
    ElasticacheRedis."""

    def __init__(
            self,
            scope: Construct,
            id: str,
            vpc: Vpc,
            allowed_instance_types: 'list[str]' = [],
            custom_parameters: dict = {},
            default_instance_type: str = 'cache.t3.micro',
            valkey_engine_version: str = "8.2",
            **props):

        super().__init__(
            scope,
            id,
            vpc=vpc,
            allowed_instance_types=allowed_instance_types,
            custom_parameters=custom_parameters,
            default_instance_type=default_instance_type,
            **props)

        # The wrapped cluster can't be modified any more ("Cannot modify a
        # cache cluster when it's part of a replication group"; the rollback
        # fails the same way, leaving UPDATE_ROLLBACK_FAILED). So its
        # CacheNodeType comes from a pin that captures the parameter once and
        # keeps returning that value; node type changes go to the replication
        # group through <id>ReplicationGroup. Switching from the Ref to the pin
        # resolves to the same value, so CloudFormation leaves the cluster be.
        self.node_type_pin_lambda = aws_lambda.Function(
            self,
            "NodeTypePinLambda",
            runtime=aws_lambda.Runtime.PYTHON_3_13,
            timeout=Duration.seconds(30),
            handler="index.handler",
            code=aws_lambda.Code.from_inline(NODE_TYPE_PIN_CODE)
        )
        self.node_type_pin_lambda.node.default_child.override_logical_id(f"{id}NodeTypePinLambda")
        self.node_type_pin_lambda.role.node.default_child.override_logical_id(f"{id}NodeTypePinLambdaRole")
        self.node_type_pin = CustomResource(
            self,
            "ClusterNodeTypePin",
            service_token=self.node_type_pin_lambda.function_arn,
            properties={
                "NodeType": self.elasticache_cluster_cache_node_type_param.value_as_string
            }
        )
        self.node_type_pin.node.default_child.override_logical_id(f"{id}ClusterNodeTypePin")
        self.elasticache_cluster.cache_node_type = self.node_type_pin.get_att_string("NodeType")

        if not re.fullmatch(r"(7\.2|8\.[0-9]+|9\.[0-9]+)", valkey_engine_version):
            raise ValueError(f"valkey_engine_version must be a Valkey major.minor ElastiCache offers (7.2, 8.x, 9.x), got {valkey_engine_version!r}")
        self.valkey_engine_version = valkey_engine_version
        self.valkey_parameter_group_family = "valkey" + valkey_engine_version.split(".")[0]

        self.valkey_parameter_group = aws_elasticache.CfnParameterGroup(
            self,
            "ValkeyParameterGroup",
            cache_parameter_group_family=self.valkey_parameter_group_family,
            description="ElastiCache Valkey parameter group",
            properties=custom_parameters
        )
        self.valkey_parameter_group.override_logical_id(f"{id}ValkeyParameterGroup")

        # The replication group is a custom resource, not
        # AWS::ElastiCache::ReplicationGroup: deleting a native one also
        # deletes its member clusters, so a rolled-back update would destroy
        # the stack's original cluster and its data (seen in testing). See
        # lambda_valkey_upgrade.py for how Delete keeps the cluster.
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "lambda_valkey_upgrade.py")) as f:
            lambda_code = f.read()
        self.replication_group_lambda = aws_lambda.Function(
            self,
            "ReplicationGroupLambda",
            runtime=aws_lambda.Runtime.PYTHON_3_13,
            timeout=Duration.seconds(900),
            handler="index.handler",
            code=aws_lambda.Code.from_inline(lambda_code)
        )
        self.replication_group_lambda.node.default_child.override_logical_id(f"{id}ReplicationGroupLambda")
        self.replication_group_lambda.role.node.default_child.override_logical_id(f"{id}ReplicationGroupLambdaRole")
        # ElastiCache cluster ids are at most 20 characters here (CloudFormation
        # generated), so this stays under the 40-character group id limit.
        replication_group_id = Fn.join("", [self.elasticache_cluster.ref, "-rg"])
        elasticache_arn = f"arn:{Aws.PARTITION}:elasticache:{Aws.REGION}:{Aws.ACCOUNT_ID}"
        self.replication_group_policy = aws_iam.Policy(
            self,
            "ReplicationGroupPolicy",
            statements=[
                aws_iam.PolicyStatement(
                    actions=[
                        "elasticache:DescribeReplicationGroups",
                        "elasticache:DescribeCacheClusters"
                    ],
                    resources=["*"]
                ),
                # Delete behaves differently for stack deletion and update rollback
                aws_iam.PolicyStatement(
                    actions=["cloudformation:DescribeStacks"],
                    resources=[Aws.STACK_ID]
                ),
                aws_iam.PolicyStatement(
                    actions=[
                        "elasticache:CreateReplicationGroup",
                        "elasticache:ModifyReplicationGroup",
                        "elasticache:DeleteReplicationGroup"
                    ],
                    # Only this stack's group name. ElastiCache also authorizes
                    # these calls against the related resources (Create was
                    # denied on parametergroup:* in testing, and the engine
                    # upgrade replaces the member nodes), so those are allowed
                    # by type.
                    resources=[
                        Fn.join("", [elasticache_arn, ":replicationgroup:", replication_group_id]),
                        f"{elasticache_arn}:cluster:*",
                        f"{elasticache_arn}:parametergroup:*",
                        f"{elasticache_arn}:subnetgroup:*",
                        f"{elasticache_arn}:securitygroup:*",
                        f"{elasticache_arn}:usergroup:*"
                    ]
                )
            ]
        )
        self.replication_group_policy.node.default_child.override_logical_id(f"{id}ReplicationGroupPolicy")
        self.replication_group_lambda.role.attach_inline_policy(self.replication_group_policy)
        self.replication_group = CustomResource(
            self,
            "ReplicationGroup",
            resource_type="Custom::ValkeyReplicationGroup",
            service_token=self.replication_group_lambda.function_arn,
            properties={
                "ReplicationGroupId": replication_group_id,
                "PrimaryClusterId": self.elasticache_cluster.ref,
                "Description": f"{id} replication group",
                "EngineVersion": self.valkey_engine_version,
                "CacheParameterGroupName": self.valkey_parameter_group.ref,
                "CacheNodeType": self.elasticache_cluster_cache_node_type_param.value_as_string
            }
        )
        self.replication_group_logical_id = f"{id}ReplicationGroup"
        self.replication_group.node.default_child.override_logical_id(self.replication_group_logical_id)
        # the policy must exist for Create and still exist for Delete
        self.replication_group.node.add_dependency(self.replication_group_policy)

    def describe_policy(self):
        """IAM role policy allowing elasticache:DescribeReplicationGroups on
        this replication group only; wait_for_endpoint_user_data() needs it."""
        return aws_iam.CfnRole.PolicyProperty(
            policy_document=aws_iam.PolicyDocument(
                statements=[
                    aws_iam.PolicyStatement(
                        effect=aws_iam.Effect.ALLOW,
                        actions=[
                            "elasticache:DescribeReplicationGroups"
                        ],
                        resources=[
                            f"arn:{Aws.PARTITION}:elasticache:{Aws.REGION}:{Aws.ACCOUNT_ID}:replicationgroup:{self.replication_group.ref}"
                        ]
                    )
                ]
            ),
            policy_name=f"AllowDescribe{self.replication_group_logical_id}"
        )

    def wait_for_endpoint_user_data(
            self,
            var_prefix: str = "REDIS",
            timeout_seconds: int = 1800,
            signal_resource: str = "Asg",
            poll_interval_seconds: int = 10):
        """Like ElasticacheRedis.wait_for_endpoint_user_data(), but polls
        DescribeReplicationGroups and waits until the group is `available`
        AND runs Valkey, then exports <var_prefix>_HOST/_PORT (the group's
        primary endpoint). On a new stack, or the update that migrates an
        existing one, the Valkey upgrade can still be running when instances
        boot; the default timeout (30 minutes) covers it, so add it to the
        ASG's create_and_update_timeout_minutes. var_prefix defaults to REDIS
        so apps keep their REDIS_HOST/REDIS_PORT settings."""
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", var_prefix or ""):
            raise ValueError(f"var_prefix must be an upper-case shell variable name, got {var_prefix!r}")
        if not re.fullmatch(r"[A-Za-z0-9]+", signal_resource or ""):
            raise ValueError(f"signal_resource must be a CloudFormation logical ID, got {signal_resource!r}")
        if timeout_seconds < 1 or poll_interval_seconds < 0:
            raise ValueError("timeout_seconds must be >= 1 and poll_interval_seconds >= 0")

        p = var_prefix
        group = "${" + self.replication_group_logical_id + "}"
        return f"""
# {self.replication_group_logical_id} endpoint
# Looked up at boot rather than with Fn::GetAtt, and only once the group is
# available and runs Valkey: on a new stack or the update that migrates from
# Redis OSS, the in-place engine upgrade can still be running. Generated by
# oe-patterns-cdk-common.
{p}_HOST=""
{p}_PORT=""
{p}_STATUS="unknown"
{p}_ENGINE="unknown"
{p}_DEADLINE=$(( $(date +%s) + {timeout_seconds} ))
while true; do
  IFS=$' \\t\\n' read -r {p}_STATUS {p}_ENGINE {p}_HOST {p}_PORT <<< "$(aws elasticache describe-replication-groups \\
      --region ${{AWS::Region}} \\
      --cli-connect-timeout 10 \\
      --cli-read-timeout 20 \\
      --replication-group-id {group} \\
      --query 'ReplicationGroups[0].[Status,Engine,NodeGroups[0].PrimaryEndpoint.Address,NodeGroups[0].PrimaryEndpoint.Port]' \\
      --output text || true)"
  if [ -z "${p}_STATUS" ]; then
    {p}_STATUS="unknown"
  fi
  if [ "${p}_STATUS" = "available" ] && [ "${p}_ENGINE" = "valkey" ] && [ -n "${p}_HOST" ] && [ "${p}_HOST" != "None" ] && [ -n "${p}_PORT" ] && [ "${p}_PORT" != "None" ]; then
    break
  fi
  {p}_HOST=""
  {p}_PORT=""
  if [ "$(date +%s)" -ge "${p}_DEADLINE" ]; then
    echo "ERROR: ElastiCache replication group {group} is not an available Valkey group after {timeout_seconds} seconds (last status: ${p}_STATUS, engine: ${p}_ENGINE)"
    cfn-signal --exit-code 1 --stack ${{AWS::StackName}} --resource {signal_resource} --region ${{AWS::Region}}
    exit 1
  fi
  echo "waiting for ElastiCache replication group {group} (status: ${p}_STATUS, engine: ${p}_ENGINE)"
  sleep {poll_interval_seconds}
done
unset {p}_STATUS {p}_ENGINE {p}_DEADLINE
export {p}_HOST {p}_PORT
echo "ElastiCache replication group {group} endpoint: ${p}_HOST:${p}_PORT"
"""
