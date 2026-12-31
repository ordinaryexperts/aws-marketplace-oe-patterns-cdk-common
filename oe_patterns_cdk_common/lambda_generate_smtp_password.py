import base64
import boto3
import cfnresponse
import hashlib
import hmac
import json
import traceback
from botocore.exceptions import ClientError

# The secret is created here rather than as an AWS::SecretsManager::Secret because
# stacks created before 4.12.0 already have it under this name: a CloudFormation
# create of the same name would fail their update. Instances also store values
# they generate (app keys) in it, so on stack deletion it is scheduled for
# deletion with a recovery window instead of being removed at once.
RECOVERY_WINDOW_DAYS = 7

# Stack statuses in which a Delete means the stack itself is going away:
# a stack deletion, or the rollback of a failed stack create.
STACK_REMOVAL_STATUSES = ("DELETE_IN_PROGRESS", "ROLLBACK_IN_PROGRESS")


def sign(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def smtp_password(secret_access_key, aws_region):
    date     = "11111111"
    service  = "ses"
    message  = "SendRawEmail"
    terminal = "aws4_request"
    version  = 0x04

    signature = sign(("AWS4" + secret_access_key).encode("utf-8"), date)
    signature = sign(signature, aws_region)
    signature = sign(signature, service)
    signature = sign(signature, terminal)
    signature = sign(signature, message)
    signature_and_version = bytes([version]) + signature
    return base64.b64encode(signature_and_version).decode("utf-8")


def secret_name(stack_name):
    return f"{stack_name}/instance/credentials"


def update_existing(client, arn, secret):
    # keep any other keys the instances stored in the secret
    response = client.get_secret_value(SecretId=arn)
    current_secret = json.loads(response["SecretString"])
    if any(current_secret.get(key) != value for key, value in secret.items()):
        current_secret.update(secret)
        client.update_secret(SecretId=arn, SecretString=json.dumps(current_secret))


def put_secret(client, name, secret):
    try:
        return client.create_secret(Name=name, SecretString=json.dumps(secret))["ARN"]
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code == "ResourceExistsException":
            response = client.list_secrets(Filters=[{"Key": "name", "Values": [name]}])
            arn = next(s["ARN"] for s in response["SecretList"] if s["Name"] == name)
        elif code == "InvalidRequestException" and "for deletion" in str(e):
            # left by a deleted stack of the same name within the recovery window
            print(f"restoring {name}, which is scheduled for deletion")
            arn = client.restore_secret(SecretId=name)["ARN"]
        else:
            raise
        update_existing(client, arn, secret)
        return arn


def delete_secret(client, name, stack_status):
    if stack_status not in STACK_REMOVAL_STATUSES:
        # an update replacing this resource, or an update rollback: the stack
        # and its instances still use the secret
        print(f"keeping {name} (stack {stack_status})")
        return
    print(f"scheduling deletion of {name} in {RECOVERY_WINDOW_DAYS} days (stack {stack_status})")
    try:
        client.delete_secret(SecretId=name, RecoveryWindowInDays=RECOVERY_WINDOW_DAYS)
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code == "ResourceNotFoundException":
            print(f"{name} does not exist")
        elif code == "InvalidRequestException" and "for deletion" in str(e):
            print(f"{name} is already scheduled for deletion")
        else:
            raise


def stack_status(stack_id):
    return boto3.client("cloudformation").describe_stacks(StackName=stack_id)["Stacks"][0]["StackStatus"]


def handler(event, context):
    physical_id = event.get("PhysicalResourceId")
    try:
        props = event["ResourceProperties"]
        name = secret_name(props["stack_name"])
        client = boto3.client("secretsmanager")
        if event["RequestType"] == "Delete":
            delete_secret(client, name, stack_status(event["StackId"]))
            cfnresponse.send(event, context, cfnresponse.SUCCESS, {}, physical_id)
            return
        secret = {
            "access_key_id": props["access_key_id"],
            "smtp_password": smtp_password(props["secret_access_key"], props["aws_region"]),
            "secret_access_key": props["secret_access_key"]
        }
        arn = put_secret(client, name, secret)
        # Create: the secret name. Update: keep the existing id (a log stream
        # name on stacks created before 4.12.0) so CloudFormation never sees a
        # replacement and sends no cleanup Delete.
        if event["RequestType"] == "Create":
            physical_id = name
        cfnresponse.send(event, context, cfnresponse.SUCCESS, {"arn": arn}, physical_id)
    except Exception as e:
        traceback.print_exc()
        cfnresponse.send(event, context, cfnresponse.FAILED, {}, physical_id, reason=str(e)[:200])
