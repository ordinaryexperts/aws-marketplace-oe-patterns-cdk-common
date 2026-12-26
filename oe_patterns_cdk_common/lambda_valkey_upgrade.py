import re
import time
import traceback

import boto3
import cfnresponse

# ElasticacheValkey's replication group custom resource. See
# elasticache_cluster.py for why this isn't AWS::ElastiCache::ReplicationGroup.
#
# Create: wrap the existing Redis OSS cluster in a single-node replication
#   group, then converge (below).
# Update: converge: upgrade the group to Valkey in place, then apply node type
#   changes. The engine upgrade can outlast the Lambda; the endpoint wait in
#   user data covers the rest.
# Delete (stack deletion, or the rollback of the update that created it):
#   delete the group but keep its primary cluster, which is the stack's
#   original cluster. A rollback then leaves the stack's cluster in place
#   with its data, and stack deletion removes it through its own resource.

# Leave a margin under the Lambda timeout (900 s) to send the response.
WAIT_SECONDS = 780
POLL_SECONDS = 15


def describe(client, replication_group_id):
    try:
        return client.describe_replication_groups(
            ReplicationGroupId=replication_group_id
        )["ReplicationGroups"][0]
    except client.exceptions.ReplicationGroupNotFoundFault:
        return None


def member_state(client, group):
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
        if group is None or group["Status"] == "available" or time.time() >= deadline:
            return group
        print(f"replication group {replication_group_id} status: {group['Status']}")
        time.sleep(POLL_SECONDS)


def create(client, props, deadline):
    cluster_id = props["PrimaryClusterId"]
    cluster = client.describe_cache_clusters(CacheClusterId=cluster_id)["CacheClusters"][0]
    replication_group_id = cluster.get("ReplicationGroupId")
    if replication_group_id:
        print(f"cluster {cluster_id} is already in replication group {replication_group_id}; adopting it")
        return replication_group_id
    replication_group_id = props["ReplicationGroupId"]
    print(f"wrapping cluster {cluster_id} in replication group {replication_group_id}")
    client.create_replication_group(
        ReplicationGroupId=replication_group_id,
        ReplicationGroupDescription=props["Description"],
        PrimaryClusterId=cluster_id,
        AutomaticFailoverEnabled=False
    )
    time.sleep(POLL_SECONDS)
    return replication_group_id


def converge(client, replication_group_id, props, deadline):
    want_version = props["EngineVersion"]
    want_parameter_group = props["CacheParameterGroupName"]
    want_node_type = props["CacheNodeType"]

    group = wait_available(client, replication_group_id, deadline)
    if group is None:
        raise RuntimeError(f"replication group {replication_group_id} doesn't exist")
    engine, version, parameter_group = member_state(client, group)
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
        time.sleep(POLL_SECONDS)
        group = wait_available(client, replication_group_id, deadline)
        engine, version, parameter_group = member_state(client, group)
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

    return {"Engine": engine, "EngineVersion": version, "Status": group["Status"]}


def delete(client, replication_group_id, deadline):
    group = wait_available(client, replication_group_id, deadline)
    if group is None:
        print(f"replication group {replication_group_id} is already gone")
        return
    print(f"deleting replication group {replication_group_id}, keeping its primary cluster")
    client.delete_replication_group(
        ReplicationGroupId=replication_group_id,
        RetainPrimaryCluster=True
    )
    # the cluster can only be deleted (stack deletion) once it has left the group
    while describe(client, replication_group_id) is not None:
        if time.time() >= deadline:
            raise RuntimeError(f"replication group {replication_group_id} is still being deleted")
        time.sleep(POLL_SECONDS)


def handler(event, context):
    physical_id = event.get("PhysicalResourceId")
    try:
        client = boto3.client("elasticache")
        deadline = time.time() + WAIT_SECONDS
        props = event["ResourceProperties"]
        if event["RequestType"] == "Delete":
            # after a Create that failed before the group existed, the physical
            # id is a log stream name, not a replication group id
            if physical_id and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", physical_id):
                delete(client, physical_id, deadline)
            cfnresponse.send(event, context, cfnresponse.SUCCESS, {}, physical_id)
            return
        if event["RequestType"] == "Create":
            physical_id = create(client, props, deadline)
        data = converge(client, physical_id, props, deadline)
        cfnresponse.send(event, context, cfnresponse.SUCCESS, data, physical_id)
    except Exception as e:
        traceback.print_exc()
        # keep the physical id on a failed update so CloudFormation doesn't see a replacement
        cfnresponse.send(event, context, cfnresponse.FAILED, {}, physical_id, reason=str(e))
