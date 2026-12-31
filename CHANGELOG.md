# Unreleased

* Fix `Ses` leaving the `<stack>/instance/credentials` secret behind when the stack is deleted. The `<id>GenerateSMTPPasswordCustomResource` Lambda creates that secret with the Secrets Manager API (it isn't an `AWS::SecretsManager::Secret`) and its Delete did nothing, so every deleted stack that used `Ses` left one. Its Delete now schedules the secret for deletion with a 7-day recovery window, but only when the stack itself is going away (`DELETE_IN_PROGRESS`, or `ROLLBACK_IN_PROGRESS` after a failed create), read with `cloudformation:DescribeStacks` on its own stack. Deletes sent during updates and update rollbacks keep the secret.
  * It stays a custom resource on purpose: existing stacks already have a secret under that name, so a CloudFormation-managed secret of the same name would fail their update. The fix needs no new resource and doesn't touch the secret on update. The updated Lambda code is what runs when an existing stack is later deleted.
  * The recovery window is there because instances store values they generate in this secret (app keys such as Mastodon's `secret_key_base`/`otp_secret` or Zulip's `secret_key`), which a restore from the database's final snapshot needs. CloudFormation-managed secrets, by contrast, are force-deleted.
  * If a stack is re-created under the same name within the window, the Lambda restores the secret and updates the SES values in it, keeping the instance-generated keys, as it already did for a secret that was left behind.
  * New physical ids are the secret name; updates keep the existing id (a log stream name on older stacks), so CloudFormation never sees a replacement.
  * The adopt path now picks the exact secret name from `ListSecrets` (its name filter matches prefixes).
  * The custom resource now depends on `<id>InstanceUserCreateSecretPolicy`, so the Lambda keeps its permissions until its Delete has run.
  * Patterns using `Ses` need this cdk-common version. Their CHANGELOGs should say that deleting the stack now schedules `<stack>/instance/credentials` for deletion (recoverable for 7 days with `aws secretsmanager restore-secret`).

# 4.11.0

* Fix `ElasticacheValkey` (4.10.0) deleting the stack's original cache cluster when the update that adds it rolls back. A native `AWS::ElastiCache::ReplicationGroup` deletes its member clusters when it is deleted, and in a rolled-back update CloudFormation deletes the new replication group, taking the original Redis OSS cluster and its data with it (seen in the dev account: "Cache cluster deleted", after which CloudFormation treated `<id>Cluster` as gone). `<id>ReplicationGroup` is now a `Custom::ValkeyReplicationGroup` custom resource (`<id>ReplicationGroupLambda`). It wraps the cluster on create and upgrades it to Valkey / applies node type changes on create and update (replacing `<id>ValkeyUpgrade`). Its Delete never removes the cluster outside a stack deletion. A Redis OSS group (the update rolled back before the Valkey upgrade) is deleted with `RetainPrimaryCluster`, leaving the cluster standalone. ElastiCache refuses that for a Valkey group ("Cannot retain primary cache clusters when engine is Valkey", tested), so if the update rolls back after the upgrade, the group is left in place: the data and endpoints stay, the previous template's app works with Valkey, and the next update's Create adopts the group. On stack deletion (`DELETE_IN_PROGRESS`, or `ROLLBACK_IN_PROGRESS` for a failed create) a Valkey group is deleted with its node. The Lambda reads the stack status with `cloudformation:DescribeStacks` on its own stack only. Don't use 4.10.0; no pattern release uses it. Tested in the dev account on a Mastodon stack: an update from the Redis OSS template was forced to fail after the Valkey upgrade had started; the rollback kept the group (and its data) and the previous app ran on it; the retried update adopted the group and completed. A fresh stack created and deleted cleanly.

# 4.10.0

* Add `ElasticacheValkey`, for apps that need Redis 7.2+ (ElastiCache offers that only as Valkey). It is a drop-in replacement for `ElasticacheRedis` with the same construct id, and an existing stack updates to it in place without losing cache data:
  * It keeps every `ElasticacheRedis` resource and parameter unchanged (`<id>Cluster` stays a Redis OSS 7.0 `CacheCluster`), because CloudFormation replaces a `CacheCluster` whose `Engine` changes, and a `CacheCluster` can't run Valkey anyway.
  * It adds `<id>ReplicationGroup`, a single-node replication group with the existing cluster as primary (no data movement; the cluster's node endpoint keeps working), `<id>ValkeyParameterGroup` (the same `custom_parameters` in the `valkey8` family by default), and the `<id>ValkeyUpgrade` custom resource, which runs `ModifyReplicationGroup` to Valkey (`valkey_engine_version`, default `8.2`). `CreateReplicationGroup` rejects engine settings together with `PrimaryClusterId`, which is why this takes a custom resource.
  * ElastiCache upgrades in place: it replicates the data to new Valkey nodes and fails over, keeping the cluster id and both endpoints. Reads work throughout and writes pause for a few seconds at failover. In the dev account a `cache.t3.micro` with data took about 15-20 minutes, with every key (lists, sorted sets) kept and no failed request at 13-second sampling.
  * After the wrap, ElastiCache rejects any change to the cluster itself ("Cannot modify a cache cluster when it's part of a replication group"), and the rollback fails the same way, leaving the stack in `UPDATE_ROLLBACK_FAILED` (found in testing). So the cluster's `CacheNodeType` now comes from `<id>ClusterNodeTypePin`, a custom resource that keeps the value it was created with; it resolves to the same value as the old `Ref`, so CloudFormation doesn't touch the cluster. Later changes to the node type parameter are applied to the replication group by `<id>ValkeyUpgrade`. Don't change the node type in the update that introduces `ElasticacheValkey`.
  * New stacks go through the same steps. In the dev account the Mastodon stack took 24 minutes to create, about 8 minutes longer than with `ElasticacheRedis`.
  * `describe_policy()` and `wait_for_endpoint_user_data()` target the replication group. The wait also waits until the group runs Valkey, with a 30-minute default timeout, so add 30 minutes to the ASG's `create_and_update_timeout_minutes`. Variables stay `REDIS_HOST` / `REDIS_PORT`.
* `ElasticacheRedis` and `ElasticacheMemcached` are unchanged.

# 4.9.0

* Cut the `Asg` system log group's retention from 2 years (731 days) to 90 days. That group holds boot and OS output (cloud-init, syslog, auth.log), so anything sensitive that slips into it no longer persists for years. The app log group keeps 731 days. On stack update CloudFormation changes the existing group's retention in place, and CloudWatch then expires events older than 90 days, so pattern CHANGELOGs should say so.

# 4.8.0

* Add `describe_policy()` and `wait_for_endpoint_user_data()` to `ElasticacheRedis`/`ElasticacheMemcached`, which let ASG user data look the cache endpoint up at boot, because `Fn::GetAtt` on `RedisEndpoint.*` can resolve to empty strings when the launch template is created before the cluster has an endpoint. Add `timeout_seconds` (default 300) to your ASG's `create_and_update_timeout_minutes` (Pixelfed uses 25), and see the README for migration.
* `Asg` now raises `ValueError` when two of its instance role's inline policies share a `policy_name` (IAM would keep only one), for example a hand-written `AllowDescribeRedisCluster` next to `describe_policy()`. No current pattern passes duplicates.

# 4.7.0

* Bump `AuroraMysql` engine from `8.0.mysql_aurora.3.04.2` to `8.0.mysql_aurora.3.10.6` (current LTS). Aurora MySQL 3.04 is past end of standard support, so AWS force-upgrades clusters still running it.
* Bump `AuroraPostgresql` engine from `15.13` to `15.19` (latest 15.x). Aurora PostgreSQL 15.13 reaches end of standard support on 2026-12-31.
* Both are minor-version bumps within the same major and the same default parameter groups. When only `EngineVersion` changes, CloudFormation updates the cluster in place without replacing it. The engine upgrade itself takes the database offline for a few minutes, so pattern CHANGELOGs should tell customers to run the stack update in a maintenance window. Both are at or above the versions AWS auto-upgrades to (MySQL default 3.10.3, PostgreSQL 15.17), so clusters AWS has already auto-upgraded don't hit a downgrade error on stack update. Every instance class in the default allowed list can be ordered on both versions (checked with `DescribeOrderableDBInstanceOptions` on 2026-12-13).

# 4.6.0

* Add `imds_hop_limit` option to `Asg` (default 1, unchanged). Set to 2 when containers on the instance must reach the instance role through IMDSv2.
* Add `engine_version`, `enforce_https`, and `access_principal_arns` options to `OpenSearchService`. Defaults reproduce the previous template (Elasticsearch 7.10, HTTP on port 80, `es:*` to any principal). With `enforce_https=True` the domain enforces HTTPS with the `Policy-Min-TLS-1-2-PFS-2023-10` TLS policy and the construct's `port` becomes 443; with `access_principal_arns` the access policy allows only `es:ESHttp*` to those principals, which is what SigV4-signed clients need.
* Correct the devenv and CDK versions cited in `CLAUDE.md` (devenv 2.8.0, aws-cdk-lib 2.225.0).

# 4.5.2

* Upgrade Lambda functions from Python 3.10 to Python 3.13 (3.10 reaches end of Lambda support 2026-10-31)

# 4.5.1

* Add `generate_string_key` and `secret_string_template` parameters to Secret construct for custom secret templates

# 4.5.0

* Adding CloudWatch Logs start to beginning of user_data

# 4.4.0

* Fixing some lint issues
* Upgrading to CDK 2.225.0
* Upgrading to devenv 2.8.0

# 4.3.0

* Upgrade Aurora Postgresql to 15.13
* Upgrade Elasticache Redis to 7.0

# 4.2.6

* Rename param ami_id_param_name_suffix

# 4.2.5

* Add ami_name_param_suffix construct param

# 4.2.4

* Change EFS ThroughputMode to elastic

# 4.2.3

* Update max tries for ebs attach to 30 (5 minutes)
* Clean up script_attach_ebs.sh

# 4.2.2

* Update max tries for ebs attach to 30 (5 minutes)

# 4.2.1

* Add metadata for AsgAmiId parameter

# 4.2.0

* Add AsgAmiId parameter to support self-service marketplace updates

# 4.1.9

* Fix metadata for new parameters

# 4.1.8

* Add AsgDataVolumeBackupVaultArn param to allow existing AWS Backup Vault
* Change AsgDataVolumeBackupVault deletion policy to RETAIN

# 4.1.7

* Automatically extend EBS volume when size changes
* Add AWS Backup support to EBS volume
* Add CloudWatch alarm support to root and data volumes

# 4.1.6

* Change EBS volume type to gp3
* Add DeletionPolicy: Snapshot to EBS volume
* Add UpdateReplacePolicy: Snapshot to EBS volume
* Encrypt EBS volume

# 4.1.5

* Add add_wildcard param to add_alb in dns.py

# 4.1.4

* Update RabbitMQ engine_version to 3.13

# 4.1.3

* Use OpenSearchServiceEbsVolumeSize during OpenSearch domain creation

# 4.1.2

* Fix IMDSv2 issue with EBS script

# 4.1.1

* Always include SiteUrlOutput in Dns construct

# 4.1.0

* Adding custom_parameters arg to ElastiCache to set custom parameters

# 4.0.1

* Pass IamRole in UserData variables

# 4.0.0

* Make DNS parameters required

# 3.20.3

* Adding KeyName parameter to ASG

# 3.20.2

* Require IMDSv2 in ASG

# 3.20.1

* Revert AppDeployPipeline use of Events - back to polling

# 3.20.0

* Upgrade MySQL Aurora Clusters to 8.0.mysql_aurora.3.04.2
* Upgrade Postgresql Aurora Clusters to 15.4
* Upgrade AppDeployPipeline construct to use Events instead of Polling
* Upgrade asg and ses custom resource lambdas to 3.10
* Add 5m timeout for asg and ses custom resource lambdas

# 3.19.0

* Add allow_update_secret parameter for instance secret updating

# 3.18.1

* Cleanup of AppDeployPipeline construct

# 3.18.0

* Adding AppDeployPipeline construct

# 3.17.8

* Shorten InstanceUser UserName to allow long stack names

# 3.17.7

* Remove obsolete DependsOn SesGenerateSMTPPasswordLambdaRole on SesGenerateSMTPPasswordLambda

# 3.17.6

* Remove incorrect t4g.4xlarge instance type

# 3.17.5

* Fix race condition between public routes and IGW attachment when provisioning VPC
* Fix deprecation warnings on escape characters

# 3.17.4

* Fix issue with ALB when creating new VPC introduced in 3.17.0

# 3.17.3

* adding excluded_instance_families and excluded_instance_sizes to asg
* adding parameter for create_and_update_timeout_minutes for ASG
* Fixing metadata for amazonmq stack

# 3.17.2

* Adding CORS permissions to asset bucket IAM policy

# 3.17.1

* Adding password_length argument to secret class

# 3.17.0

* Adding dependency on VPC internet gateway attachment on ALB when VPC is not given. Fixes #6

# 3.16.0

* add SesInstanceUserAccessKeySerial to allow rotation of InstanceUserAccessKey

# 3.15.0

* make asg instance types available via python

# 3.14.1

* Update descriptions of various CFN parameters
* Upgrade to v2.2.0 of OE devenv

# 3.14.0

* Update graviton instance types in asg

# 3.13.0

* Fix IAM issue with root folders with AssetsBucket
* Add `allow_open_cors` option in assets AssetsBucket
* Add `object_ownership_value` option in AssetsBucket
* Add `remove_public_access_block` option in AssetsBucket

# 3.12.0

* Move from data_volume_size to use_data_volume
* Add AsgDataVolumeSizeParam

# 3.11.0

* Adding AmazonMQ for RabbitMQ

# 3.10.1

* Fixing typo in cache instance types

# 3.10.0

* Default to smallest instance type for asg
* Move to graviton for asg

# 3.9.0

* updating aurora version to 5.7.mysql_aurora.2.11.1

# 3.8.0

* fixing extra test output
* fixing ses secretvalue permissions issue
* allowing dbadmin username to be customized in DbSecret construct
* switch from launch configs to launch templates in Asg construct
* allow customization of asg health check type
* allowing default database to be customized in AuroraCluster construct
* allow customization of size of root volume
* [Apex DNS issue](https://github.com/ordinaryexperts/aws-marketplace-oe-patterns-cdk-common/issues/5)

# 3.7.0

* fixing AssetsBucket when a bucket name is provided
* Adding AuroraMysql construct

# 3.6.2

* updating asg allowed instance types

# 3.6.1

* Fixing KMS for OpenSearch Service

# 3.6.0

* Adding AssetsBucket construct

# 3.5.1

* Updating parameter labels

# 3.5.0

* OpenSearch Service construct

# 3.4.1

* Add option for additional policies on ses user

# 3.4.0

* Remove alb from dns
* SES construct
* Add option for additional policies on asg

# 3.3.0

* Remove unnecessary asg parameter from constructs

# 3.2.0

* Aurora Postgres construct
* allow customization of alb health_check_path
* ElastiCache Cluster construct

# 3.1.0

* ALB: Requiring CIDR range for AlbIngressCidr parameter
* ALB, ASG, EFS: Explicit SG egress rule

# 3.0.2

* Fixing bug with ASG parameters when singleton == True
* Fixing logical id for describe subnets lambda policy

# 3.0.1

* Fixing EFS parameter labels

# 3.0.0

* Upgrading to CDK 2.20.0
* EFS construct
* ALB construct
* DNS construct
* ASG Data Volume support
* ASG Singleton support
* ASG updates / improvements

# 2.1.0

* [PublicSubnet2NATGateway should be on subnet2](https://github.com/ordinaryexperts/aws-marketplace-oe-patterns-cdk-common/pull/4)
* ASG Construct

# 2.0.2

* Allow newer versions of CDK

# 2.0.1

* Fix consistency of labels

# 2.0.0

* Cleanup of output logical ids
* Add parameters for VPC CIDRs
* Upgrade CDK to 1.87.1
* Add NatGatewayPerSubnet parameter

# 1.4.0

* Adding Util class

# 1.3.0

* Removing unused conditions and parameters

# 1.2.0

* Adding VPC outputs
* Adding public_subnet_ids helper
* Adding CIDR Block param and cidr_ip helper

# 1.1.0

* Upgrade CDK to 1.57.0

# 1.0.0

* Initial development
