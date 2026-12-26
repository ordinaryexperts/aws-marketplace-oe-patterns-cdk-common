import time
import traceback

import boto3
import cfnresponse

# ElasticacheValkey's custom resource: upgrades the replication group wrapped
# around the original Redis OSS cluster to Valkey in place, and applies node
# type changes to the group (the wrapped cluster can't be modified directly).
# See elasticache_cluster.py. Never deletes or replaces anything; Delete is a
# no-op.

# Leave a margin under the Lambda timeout (900 s) to send the response.
WAIT_SECONDS = 780
POLL_SECONDS = 15


def describe(client, replication_group_id):
    return client.describe_replication_groups(
        ReplicationGroupId=replication_group_id
    )["ReplicationGroups"][0]


def engine_version_of(client, group):
    member = group["MemberClusters"][0]
    cluster = client.describe_cache_clusters(CacheClusterId=member)["CacheClusters"][0]
    return cluster["Engine"], cluster["EngineVersion"], cluster["CacheParameterGroup"]["CacheParameterGroupName"]


def is_target(engine, version, parameter_group, want_version, want_parameter_group):
    return (
        engine == "valkey"
        and (version == want_version or version.startswith(want_version + "."))
        and parameter_group == want_parameter_group
    )


def wait_available(client, replication_group_id, deadline):
    while True:
        group = describe(client, replication_group_id)
        if group["Status"] == "available":
            return group
        if time.time() >= deadline:
            return group
        print(f"replication group {replication_group_id} status: {group['Status']}")
        time.sleep(POLL_SECONDS)


def handler(event, context):
    try:
        if event["RequestType"] == "Delete":
            cfnresponse.send(event, context, cfnresponse.SUCCESS, {}, event.get("PhysicalResourceId"))
            return

        props = event["ResourceProperties"]
        replication_group_id = props["ReplicationGroupId"]
        want_version = props["EngineVersion"]
        want_parameter_group = props["CacheParameterGroupName"]
        want_node_type = props["CacheNodeType"]
        client = boto3.client("elasticache")
        deadline = time.time() + WAIT_SECONDS

        group = wait_available(client, replication_group_id, deadline)
        engine, version, parameter_group = engine_version_of(client, group)
        print(f"replication group {replication_group_id}: {engine} {version}, parameter group {parameter_group}, status {group['Status']}")

        if not is_target(engine, version, parameter_group, want_version, want_parameter_group):
            if group["Status"] != "available":
                raise RuntimeError(f"replication group {replication_group_id} is still {group['Status']}; can't start the Valkey upgrade")
            print(f"modifying {replication_group_id} to valkey {want_version} with parameter group {want_parameter_group}")
            client.modify_replication_group(
                ReplicationGroupId=replication_group_id,
                Engine="valkey",
                EngineVersion=want_version,
                CacheParameterGroupName=want_parameter_group,
                ApplyImmediately=True
            )
            # if it doesn't finish in time, the endpoint wait in user data covers the rest
            time.sleep(POLL_SECONDS)
            group = wait_available(client, replication_group_id, deadline)
            engine, version, parameter_group = engine_version_of(client, group)
            print(f"replication group {replication_group_id} now: {engine} {version}, status {group['Status']}")

        if group["CacheNodeType"] != want_node_type:
            if group["Status"] != "available":
                raise RuntimeError(f"replication group {replication_group_id} is still {group['Status']} after the Valkey upgrade; change the node type in a separate stack update")
            print(f"modifying {replication_group_id} node type {group['CacheNodeType']} -> {want_node_type}")
            client.modify_replication_group(
                ReplicationGroupId=replication_group_id,
                CacheNodeType=want_node_type,
                ApplyImmediately=True
            )
            time.sleep(POLL_SECONDS)
            group = wait_available(client, replication_group_id, deadline)

        cfnresponse.send(event, context, cfnresponse.SUCCESS, {
            "Engine": engine,
            "EngineVersion": version,
            "Status": group["Status"]
        }, replication_group_id)
    except Exception as e:
        traceback.print_exc()
        # keep the physical id on a failed update so CloudFormation doesn't see a replacement
        cfnresponse.send(event, context, cfnresponse.FAILED, {}, event.get("PhysicalResourceId"), reason=str(e))
