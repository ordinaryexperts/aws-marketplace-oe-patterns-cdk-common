from aws_cdk import (
  assertions,
  Stack
)

from oe_patterns_cdk_common.ses import Ses

def test_ses():
  stack = Stack()
  Ses(stack, "TestSes", hosted_zone_name="test.patterns.ordinaryexperts.com")
  template = assertions.Template.from_stack(stack)
  # import json; print(json.dumps(template.to_json(), indent=4, sort_keys=True))

  template.resource_count_is("AWS::SES::EmailIdentity", 1)


def _ses_template():
  stack = Stack()
  Ses(stack, "Ses", hosted_zone_name="test.patterns.ordinaryexperts.com")
  return assertions.Template.from_stack(stack).to_json()["Resources"]


def test_ses_secret_is_still_created_by_the_custom_resource():
  # existing stacks already have <stack>/instance/credentials; a CloudFormation
  # managed secret of the same name would fail their update
  resources = _ses_template()
  assert not [r for r in resources.values() if r["Type"] == "AWS::SecretsManager::Secret"]
  assert resources["SesGenerateSMTPPasswordCustomResource"]["Type"] == "AWS::CloudFormation::CustomResource"


def test_ses_lambda_can_delete_and_restore_its_secret_and_read_its_stack():
  statements = _ses_template()["SesInstanceUserCreateSecretPolicy"]["Properties"]["PolicyDocument"]["Statement"]
  secret_statement = next(s for s in statements if "secretsmanager:DeleteSecret" in s["Action"])
  assert sorted(secret_statement["Action"]) == [
    "secretsmanager:DeleteSecret",
    "secretsmanager:GetSecretValue",
    "secretsmanager:RestoreSecret",
    "secretsmanager:UpdateSecret"
  ]
  assert "instance/credentials-*" in str(secret_statement["Resource"])
  stack_statement = next(s for s in statements if s["Action"] == "cloudformation:DescribeStacks")
  assert stack_statement["Resource"] == {"Ref": "AWS::StackId"}


def test_ses_custom_resource_is_deleted_before_its_policy():
  depends_on = _ses_template()["SesGenerateSMTPPasswordCustomResource"].get("DependsOn", [])
  assert "SesInstanceUserCreateSecretPolicy" in depends_on
