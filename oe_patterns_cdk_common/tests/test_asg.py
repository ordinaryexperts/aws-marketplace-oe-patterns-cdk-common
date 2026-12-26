import json

import pytest

from aws_cdk import (
  assertions,
  Aws,
  aws_iam,
  CfnCondition,
  Fn,
  Stack
)

from oe_patterns_cdk_common.vpc import Vpc
from oe_patterns_cdk_common.asg import Asg
from . import print_resource

def test_asg():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    user_data_contents='#!/bin/bash\necho ${MYVAR}\n',
    user_data_variables={ 'MYVAR': 'Ref: MyParam' },
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print_resource(template, 'AWS::AutoScaling::AutoScalingGroup')
  template.has_resource('AWS::AutoScaling::AutoScalingGroup', {
    'UpdatePolicy': {'AutoScalingReplacingUpdate': assertions.Match.any_value()}
  })

def test_singleton_asg():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    singleton=True,
    user_data_contents='#!/bin/bash\necho ${MYVAR}\n',
    user_data_variables={ 'MYVAR': 'Ref: MyParam' },
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print_resource(template, 'AWS::AutoScaling::AutoScalingGroup')
  template.has_resource('AWS::AutoScaling::AutoScalingGroup', {
    'UpdatePolicy': {'AutoScalingRollingUpdate': assertions.Match.any_value()}
  })

def test_data_asg():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    use_data_volume=True,
    user_data_contents='#!/bin/bash\necho ${MYVAR}\n',
    user_data_variables={ 'MYVAR': 'Ref: MyParam' },
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  template.resource_count_is("AWS::EC2::Volume", 1)

def test_rolling_deploy_asg():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    deployment_rolling_update=True,
    user_data_contents='#!/bin/bash\necho ${MYVAR}\n',
    user_data_variables={ 'MYVAR': 'Ref: MyParam' },
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  template.has_resource('AWS::AutoScaling::AutoScalingGroup', {
    'UpdatePolicy': {'AutoScalingRollingUpdate': assertions.Match.any_value()}
  })

def test_additional_iam_role_policies_asg():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  asg_update_secret_policy = aws_iam.CfnRole.PolicyProperty(
    policy_document=aws_iam.PolicyDocument(
      statements=[
        aws_iam.PolicyStatement(
          effect=aws_iam.Effect.ALLOW,
          actions=["secretsmanager:UpdateSecret"],
          resources=["*"]
        )
      ]
    ),
    policy_name="AllowUpdateAllSecrets"
  )

  Asg(
    stack,
    'TestAsg',
    additional_iam_role_policies=[asg_update_secret_policy],
    ami_id="test",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  role = template.find_resources('AWS::IAM::Role')

  assert role['TestAsgInstanceRole']['Properties']['Policies'][-1]['PolicyName'] == 'AllowUpdateAllSecrets'

def test_allow_update_secret_asg():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')

  Asg(
    stack,
    'TestAsg',
    allow_update_secret = True,
    ami_id="test",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  role = template.find_resources('AWS::IAM::Role')

  assert role['TestAsgInstanceRole']['Properties']['Policies'][-1]['PolicyName'] == 'AllowUpdateInstanceSecret'

def test_root_instance_size():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    root_volume_size=100,
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  launch_template = template.find_resources('AWS::EC2::LaunchTemplate')

  assert launch_template['TestAsgLaunchTemplate']['Properties']['LaunchTemplateData']['BlockDeviceMappings'][0]['Ebs']['VolumeSize'] == 100

def test_graviton_default():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    use_graviton=True, # default
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  instance_type_param = template.find_parameters('TestAsgInstanceType')['TestAsgInstanceType']

  assert instance_type_param['Default'] == 't4g.small'

def test_no_graviton_default():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    use_graviton=False,
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  instance_type_param = template.find_parameters('TestAsgInstanceType')['TestAsgInstanceType']

  assert instance_type_param['Default'] == 't3.micro'

def test_excluded_instance_families():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    use_graviton=False,
    excluded_instance_families=['t2','t3'],
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  instance_type_param = template.find_parameters('TestAsgInstanceType')['TestAsgInstanceType']

  assert 'c5.large' in instance_type_param['AllowedValues']
  assert 't3.large' not in instance_type_param['AllowedValues']

def test_excluded_instance_sizes():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    use_graviton=False,
    excluded_instance_sizes=['nano','micro'],
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  instance_type_param = template.find_parameters('TestAsgInstanceType')['TestAsgInstanceType']

  assert 't3.large' in instance_type_param['AllowedValues']
  assert 't3.nano' not in instance_type_param['AllowedValues']

def test_imdsv2():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  launch_template = template.find_resources('AWS::EC2::LaunchTemplate')
  
  assert launch_template['TestAsgLaunchTemplate']['Properties']['LaunchTemplateData']['MetadataOptions']['HttpTokens'] == 'required'

def test_custom_ami_param_name_no_suffix():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  asg_ami_name_params = template.find_parameters('TestAsgAmiId')

  assert asg_ami_name_params['TestAsgAmiId']['Type'] == 'String'

def test_custom_ami_param_name_suffix():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    ami_id_param_name_suffix="custom_suffix",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  # print(json.dumps(template.to_json(), indent=4, sort_keys=True))
  asg_ami_name_params = template.find_parameters('TestAsgAmiIdcustom_suffix')

  assert asg_ami_name_params['TestAsgAmiIdcustom_suffix']['Type'] == 'String'

def test_imds_hop_limit_default_leaves_template_unchanged():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  launch_template = template.find_resources('AWS::EC2::LaunchTemplate')
  metadata_options = launch_template['TestAsgLaunchTemplate']['Properties']['LaunchTemplateData']['MetadataOptions']

  assert metadata_options == {'HttpTokens': 'required'}

def test_imds_hop_limit_explicit():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    imds_hop_limit=2,
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  launch_template = template.find_resources('AWS::EC2::LaunchTemplate')
  metadata_options = launch_template['TestAsgLaunchTemplate']['Properties']['LaunchTemplateData']['MetadataOptions']

  assert metadata_options == {'HttpTokens': 'required', 'HttpPutResponseHopLimit': 2}


def _named_policy(name):
  return aws_iam.CfnRole.PolicyProperty(
    policy_document=aws_iam.PolicyDocument(
      statements=[
        aws_iam.PolicyStatement(
          effect=aws_iam.Effect.ALLOW,
          actions=["s3:ListBucket"],
          resources=["*"]
        )
      ]
    ),
    policy_name=name
  )

def test_duplicate_additional_policy_names_raise():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  with pytest.raises(ValueError, match="AllowDescribeRedisCluster"):
    Asg(
      stack,
      'TestAsg',
      ami_id="test",
      additional_iam_role_policies=[
        _named_policy("AllowDescribeRedisCluster"),
        _named_policy("AllowDescribeRedisCluster")
      ],
      vpc=vpc
    )

def test_additional_policy_name_colliding_with_builtin_raises():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  with pytest.raises(ValueError, match="AllowUpdateInstanceSecret"):
    Asg(
      stack,
      'TestAsg',
      allow_update_secret=True,
      ami_id="test",
      additional_iam_role_policies=[_named_policy("AllowUpdateInstanceSecret")],
      vpc=vpc
    )

def _conditional_policy(stack, condition_id, name):
  # The form Open WebUI passes: Fn::If between a raw policy dict and NoValue.
  condition = CfnCondition(stack, condition_id, expression=Fn.condition_equals("a", "a"))
  return Fn.condition_if(
    condition.logical_id,
    {
      "PolicyDocument": aws_iam.PolicyDocument(statements=[
        aws_iam.PolicyStatement(
          effect=aws_iam.Effect.ALLOW,
          actions=["ssm:GetParameter"],
          resources=["*"])]),
      "PolicyName": name,
    },
    Aws.NO_VALUE
  )

def test_distinct_conditional_policies_are_accepted():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    additional_iam_role_policies=[
      _named_policy("AllowReadSecret"),
      _conditional_policy(stack, "CondA", "AllowReadA"),
      _conditional_policy(stack, "CondB", "AllowReadB")
    ],
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  role = template.find_resources('AWS::IAM::Role')['TestAsgInstanceRole']
  assert len([p for p in role['Properties']['Policies'] if 'Fn::If' in p]) == 2

def test_duplicate_name_inside_conditional_policy_raises():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  with pytest.raises(ValueError, match="AllowReadA"):
    Asg(
      stack,
      'TestAsg',
      ami_id="test",
      additional_iam_role_policies=[
        _named_policy("AllowReadA"),
        _conditional_policy(stack, "CondA", "AllowReadA")
      ],
      vpc=vpc
    )

def test_log_group_retention():
  stack = Stack()
  vpc = Vpc(stack, 'TestVpc')
  Asg(
    stack,
    'TestAsg',
    ami_id="test",
    vpc=vpc
  )
  template = assertions.Template.from_stack(stack)
  log_groups = template.find_resources('AWS::Logs::LogGroup')
  assert log_groups['TestAsgSystemLogGroup']['Properties']['RetentionInDays'] == 90
  assert log_groups['TestAsgAppLogGroup']['Properties']['RetentionInDays'] == 731
