# aws-marketplace-oe-patterns-cdk-common

## Usage notes

### ElastiCache endpoint in user data

Don't use `${RedisCluster.RedisEndpoint.Address}` / `.Port` (or
`ConfigurationEndpoint` for Memcached) in ASG user data. CloudFormation can
create the launch template while the cluster is still being created, before
it has an endpoint, and those attributes then resolve to empty strings.
Look the endpoint up at boot instead:

```python
redis = ElasticacheRedis(self, "Redis", vpc=vpc)

with open("myapp/user_data.sh") as f:
    user_data_contents = f.read()
assert "# REDIS_ENDPOINT_WAIT\n" in user_data_contents
user_data_contents = user_data_contents.replace(
    "# REDIS_ENDPOINT_WAIT\n", redis.wait_for_endpoint_user_data()
)
asg = Asg(
    self,
    "Asg",
    additional_iam_role_policies=[redis.describe_policy()],
    create_and_update_timeout_minutes=25,
    user_data_contents=user_data_contents,
    ...
)
Util.add_sg_ingress(redis, asg.sg)
```

```bash
# myapp/user_data.sh -- put the snippet before the app config is written
# REDIS_ENDPOINT_WAIT

cat <<EOF > /opt/myapp/.env
REDIS_HOST=$REDIS_HOST
REDIS_PORT=$REDIS_PORT
EOF
```

The snippet waits up to `timeout_seconds` (default 300) for the cluster to be
`available`, then exports `REDIS_HOST` and `REDIS_PORT`. If it times out it
runs `cfn-signal --exit-code 1` for `signal_resource` (default `Asg`) and
exits 1. `var_prefix` changes the variable names (Memcached defaults to
`MEMCACHED_HOST`/`MEMCACHED_PORT`).

**Timeout budget:** the wait counts against the ASG's creation timeout. Add
`timeout_seconds` to your ASG's `create_and_update_timeout_minutes`
(Pixelfed uses 25).

**Migrating a pattern:**

* Replace any hand-written `elasticache:DescribeCacheClusters` policy (e.g.
  `AllowDescribeRedisCluster`) with `describe_policy()` rather than adding
  both. `Asg` raises `ValueError` on duplicate policy names.
* Patterns that pass the endpoint through `user_data_variables` (e.g.
  `"RedisHost": ...attr_redis_endpoint_address`) should drop that variable
  and use `$REDIS_HOST` in the script.
* Pattern tests that assert the old GetAtt (e.g. `RedisEndpoint.Address` in
  the user data) must be flipped to assert it is gone.
* Add a pattern unit test that checks the launch template user data contains
  `describe-cache-clusters` (and not `RedisEndpoint`), so the placeholder
  can't silently stop matching:

  ```python
  lt = template.find_resources("AWS::EC2::LaunchTemplate")["AsgLaunchTemplate"]
  body = lt["Properties"]["LaunchTemplateData"]["UserData"]["Fn::Base64"]["Fn::Sub"][0]
  assert "describe-cache-clusters" in body
  assert "RedisEndpoint" not in body
  ```

### Valkey (Redis 7.2+)

ElastiCache offers Redis 7.2+ only as Valkey, and only as a replication
group. `ElasticacheValkey` is a drop-in replacement for `ElasticacheRedis`:
keep the same construct id and an existing stack upgrades in place, keeping
its data.

```python
redis = ElasticacheValkey(self, "Redis", vpc=vpc, custom_parameters={...})
user_data = user_data.replace("# REDIS_ENDPOINT_WAIT\n", redis.wait_for_endpoint_user_data())
asg = Asg(..., additional_iam_role_policies=[redis.describe_policy()],
          create_and_update_timeout_minutes=<boot minutes> + 30)
```

It keeps the Redis OSS `<id>Cluster` as it was. Its `<id>ReplicationGroup`
custom resource wraps the cluster in a single-node replication group and
upgrades that to Valkey: ElastiCache replicates the data to Valkey nodes and
fails over, and writes pause for a few seconds. The endpoint wait polls the
replication group until it is available *and* runs Valkey (default timeout 30
minutes), and still exports `REDIS_HOST`/`REDIS_PORT`. Update pattern tests
that look for `describe-cache-clusters` to look for
`describe-replication-groups`.

The replication group is a custom resource, not a native
`AWS::ElastiCache::ReplicationGroup`, because deleting a native one deletes
its member clusters. A rolled-back update would then destroy the stack's
original cluster. The custom resource never deletes the cluster outside a
stack deletion:

* A Redis OSS group is deleted with `RetainPrimaryCluster`.
* A Valkey group is left in place when an update rolls back. ElastiCache
  can't retain a Valkey primary, and the next update adopts the group.

The wrapped cluster can't be modified any more, so its node type is pinned
(`<id>ClusterNodeTypePin`), and changes to the node type parameter are
applied to the replication group. Don't change the node type parameter in
the update that adds `ElasticacheValkey`.

## Common Processes

*Release a new version*

1. Create release branch

```
$ git flow release start 1.0.0
$ vim CHANGELOG.md
$ git add CHANGELOG.md
```

2. Build AMI in oe-patterns-prod AWS account:

```
$ export TEMPLATE_VERSION=x.y.z
$ AWS_PROFILE=oe-patterns-prod make TEMPLATE_VERSION=$TEMPLATE_VERSION ami-ec2-build
$ export AMI_ID=[ami_id_from_above]
```

3. Update CDK with AMI ID, synth, and test:

```
$ vim cdk/[app]/[app]_stack.py # update AMI id and name
$ make synth-to-file
$ avl oe-patterns-prod-dylan
(take dist/template.yaml and test it manually in console of OE Patterns Prod account)
$ git add cdk
$ git ci -m "Updated AMI"
```

4. Scan AMI in AWS Marketplace Portal

```
$ xdg-open https://aws.amazon.com/marketplace/management/manage-products/#/share
(go to Assets -> Amazon Machine Image, then select the latest AMI and click 'Share')
Role: arn:aws:iam::879777583535:role/AWSMarketplaceAMIScanning
(monitor the result of the scan and make fixes, repeat as necessary)
```

5. Generate Product Load Form for AWS Marketplace

If this is the first version to be submitted:

```
$ wget https://s3.amazonaws.com/awsmp-loadforms/ProductDataLoad-Current.xlsx
```

If the product is already published, go to 'Products -> Server', then select the product, and click the `Download product load form` button. Copy the downloaded xlsx file to `plf.xlsx` in the root folder.

Then:

```
$ ave oe-patterns-prod-dylan make TEMPLATE_VERSION=$TEMPLATE_VERSION AMI_ID=$AMI_ID plf
(this may take a while to complete due to the AWS pricing calculations...)
```

The above will generate a `plf-[version]--[datetime].xlsx`, which we will upload in step 7.

6. Publish template to s3 bucket (in OE Patterns dev account)

```
$ ave oe-patterns-dev make TEMPLATE_VERSION=$TEMPLATE_VERSION publish
```

7. Upload Excel file to AWS Management Portal

```
$ xdg-open https://aws.amazon.com/marketplace/management/product-load
```


8. Wait for AWS to update product / make requested changes on release branch

9. Finish release branch

```
$ git ci -m "$TEMPLATE_VERSION updates"
$ git flow release finish $TEMPLATE_VERSION
$ git checkout main
$ git push
$ git push --tags
$ git checkout develop
```

10. Generate and copy dev AMI for taskcat tests

```
$ ave oe-patterns-dev make ami-ec2-build
$ ave oe-patterns-dev make AMI_ID=ami-xxxxxxxxxxxxxxxxx ami-ec2-copy
$ git add .
$ git commit -m "Updated AMI for taskcat testing post $TEMPLATE_VERSION release"
$ git push
```

*Create new product*

1. Create github repo

2. Clone locally

3. Create CDK project, and rename base folder to `cdk` for consistency among patterns.

```
$ mkdir [projectname]
$ cd [projectname]
$ cdk init app --language python
$ cd ..
$ mv [projectname] cdk
```

4. Copy in the `Dockerfile`, `docker-compose.yml`, `Makefile`, `.gitignore` and `packer` directories from another pattern

5. Tweak the `cdk/app.py` file to match other patterns

6. Create an empty CHANGELOG.md


## Areas we can reuse

* packer/setup.sh - the beginning and end of that script should be the some for all patterns using the same OS
* scripts/* - all these scripts could be shared
