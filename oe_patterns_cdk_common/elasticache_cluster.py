import re

from aws_cdk import (
    Aws,
    aws_ec2,
    aws_elasticache,
    aws_iam,
    CfnParameter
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
