#!/usr/bin/env python3
"""Offline checks for the customer access-key CloudFormation template."""

import json
import unittest
from pathlib import Path

import yaml



def deploy_role_policies():
    """Every policy on the deploy role: (logical ID, type, policy document)."""
    for logical_id, resource in RESOURCES.items():
        props = resource.get("Properties", {})
        if resource["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy") and "UnionDeployRole" in props.get("Roles", []):
            yield logical_id, resource["Type"], props["PolicyDocument"]


def policy_size(document):
    """IAM counts a policy's characters without whitespace; substitute realistic values for !Sub."""
    text = json.dumps(document, separators=(",", ":"), default=str)
    for var, value in (("${AWS::Partition}", "aws-us-gov"), ("${AWS::Region}", "us-gov-west-1"), ("${AWS::AccountId}", "022598396763")):
        text = text.replace(var, value)
    return len(text)

class Loader(yaml.SafeLoader):
    pass


for tag in ("!Ref", "!Sub", "!GetAtt"):
    Loader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node)
                           if isinstance(node, yaml.ScalarNode)
                           else loader.construct_sequence(node, deep=True))
for tag in ("!If", "!Not", "!Equals", "!Join"):
    Loader.add_constructor(tag, lambda loader, node: loader.construct_sequence(node, deep=True))

TEMPLATE = (
    Path(__file__).resolve().parents[1]
    / "union-ai-admin/aws/union-access-keys.template.yaml"
)
DOCUMENT = yaml.load(TEMPLATE.read_text(), Loader=Loader)
RESOURCES = DOCUMENT["Resources"]
STS_ACTIONS = ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"]


def trust(logical_id):
    return RESOURCES[logical_id]["Properties"]["AssumeRolePolicyDocument"]["Statement"]


def user_statements(logical_id):
    return RESOURCES[logical_id]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]


class AccessKeysTemplate(unittest.TestCase):
    def test_role_names_are_fixed_per_region(self):
        self.assertEqual(
            {k: RESOURCES[k]["Properties"]["RoleName"] for k in ["UnionDeployRole", "UnionCloudDeployerRole", "UnionBreakGlassRole"]},
            {"UnionDeployRole": "union-deploy-${AWS::Region}", "UnionCloudDeployerRole": "union-cloud-deployer-${AWS::Region}", "UnionBreakGlassRole": "union-break-glass-${AWS::Region}"},
        )
        self.assertFalse({"RoleDeployName", "RoleCloudDeployerName", "RoleBreakGlassName"} & set(DOCUMENT["Parameters"]))

    def test_user_names_end_in_the_stack_region(self):
        self.assertEqual(RESOURCES["UnionAccessUser"]["Properties"]["UserName"], "${AccessUserName}-${AWS::Region}")
        self.assertEqual(RESOURCES["UnionBreakGlassUser"]["Properties"]["UserName"], "${BreakGlassUserName}-${AWS::Region}")

    def test_no_roles_anywhere_resources(self):
        types = {resource["Type"] for resource in RESOURCES.values()}
        self.assertFalse(any(t.startswith("AWS::RolesAnywhere::") for t in types))

    def test_deploy_roles_trust_only_the_access_user(self):
        for logical_id in ("UnionDeployRole", "UnionCloudDeployerRole"):
            statements = trust(logical_id)
            self.assertEqual(len(statements), 1)
            self.assertEqual(statements[0]["Principal"], {"AWS": "UnionAccessUser.Arn"})
            self.assertEqual(statements[0]["Action"], STS_ACTIONS)

    def test_deploy_role_requires_run_session_name(self):
        condition = trust("UnionDeployRole")[0]["Condition"]
        self.assertEqual(condition, {"StringLike": {"sts:RoleSessionName": "union-deploy-*"}})

    def test_break_glass_role_trusts_only_the_break_glass_user(self):
        statement = trust("UnionBreakGlassRole")[0]
        self.assertEqual(statement["Principal"], {"AWS": "UnionBreakGlassUser.Arn"})
        self.assertEqual(
            statement["Condition"],
            {"StringLike": {"sts:RoleSessionName": "union-break-glass-*"}},
        )
        policy = RESOURCES["UnionBreakGlassRole"]["Properties"]["Policies"][0]["PolicyDocument"]
        self.assertEqual(policy["Statement"], [{
            "Effect": "Allow",
            "Action": "eks:DescribeCluster",
            "Resource": "arn:${AWS::Partition}:eks:${AWS::Region}:${AWS::AccountId}:cluster/*",
        }])

    def test_users_can_only_assume_their_roles(self):
        access = user_statements("UnionAccessUser")[0]
        self.assertEqual(access["Effect"], "Allow")
        self.assertEqual(access["Action"], STS_ACTIONS)
        self.assertEqual(access["Resource"], [
            "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/union-deploy-${AWS::Region}",
            "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/union-cloud-deployer-${AWS::Region}",
        ])
        break_glass = user_statements("UnionBreakGlassUser")[0]
        self.assertEqual(
            break_glass["Resource"],
            "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/union-break-glass-${AWS::Region}",
        )

    def test_source_ip_deny_is_conditional_on_both_users(self):
        for logical_id in ("UnionAccessUser", "UnionBreakGlassUser"):
            condition, deny, otherwise = user_statements(logical_id)[1]
            self.assertEqual(condition, "RestrictSourceIp")
            self.assertEqual(deny["Effect"], "Deny")
            self.assertEqual(deny["Condition"], {"NotIpAddress": {"aws:SourceIp": "AllowedSourceCidrs"}})
            self.assertEqual(otherwise, "AWS::NoValue")

    def test_access_key_and_secret_only_when_requested(self):
        self.assertEqual(DOCUMENT["Parameters"]["CreateAccessKeyInStack"]["Default"], "false")
        self.assertEqual(RESOURCES["UnionAccessKey"]["Condition"], "KeyInStack")
        self.assertEqual(RESOURCES["UnionAccessKeySecret"]["Condition"], "KeyInStack")
        self.assertEqual(RESOURCES["UnionAccessKey"]["Properties"]["UserName"], "UnionAccessUser")
        self.assertNotIn("AWS::IAM::AccessKey", {
            RESOURCES[r]["Type"] for r in RESOURCES if r != "UnionAccessKey"
        })

    def test_secret_value_never_in_outputs(self):
        for name, output in DOCUMENT["Outputs"].items():
            self.assertNotIn("SecretAccessKey", str(output["Value"]), name)
        self.assertEqual(DOCUMENT["Outputs"]["AccessKeySecretArn"]["Condition"], "KeyInStack")

    def test_session_durations(self):
        parameter = DOCUMENT["Parameters"]["DeploySessionDurationSeconds"]
        self.assertEqual(parameter["Default"], 10800)
        self.assertEqual(
            RESOURCES["UnionDeployRole"]["Properties"]["MaxSessionDuration"],
            "DeploySessionDurationSeconds",
        )
        self.assertEqual(RESOURCES["UnionCloudDeployerRole"]["Properties"]["MaxSessionDuration"], 3600)

    def test_deploy_policy_grants_no_user_or_key_actions(self):
        text = TEMPLATE.read_text()
        policy_section = text[text.index("  EKSUpgradeReadPolicy:"):text.index("Outputs:")]
        for action in ("iam:CreateUser", "iam:CreateAccessKey", "iam:UpdateAccessKey", "iam:*"):
            self.assertNotIn(action, policy_section)


    def test_source_address_limit_covers_every_role_and_defaults_to_union_production(self):
        self.assertEqual(DOCUMENT["Parameters"]["AllowedSourceCidrs"]["Default"], "18.219.169.83/32,3.128.92.181/32,18.119.8.102/32")
        policy = RESOURCES["SourceAddressLimit"]
        self.assertEqual(policy["Condition"], "RestrictSourceIp")
        self.assertEqual(
            set(policy["Properties"]["Roles"]),
            {"UnionDeployRole", "UnionCloudDeployerRole", "UnionBreakGlassRole"},
        )
        [statement] = policy["Properties"]["PolicyDocument"]["Statement"]
        self.assertEqual((statement["Effect"], statement["Action"], statement["Resource"]), ("Deny", "*", "*"))
        self.assertEqual(statement["Condition"]["NotIpAddress"], {"aws:SourceIp": "AllowedSourceCidrs"})
        self.assertEqual(statement["Condition"]["Bool"], {"aws:ViaAWSService": "false"})


    def test_access_entry_actions_are_scoped_to_their_resource_types(self):
        by_action = {}
        for statement in [st for _, _, doc in deploy_role_policies() for st in doc["Statement"]]:
            actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
            resources = statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
            for action in actions:
                by_action.setdefault(action, []).extend(resources)
        cluster = "arn:${AWS::Partition}:eks:${AWS::Region}:${AWS::AccountId}:cluster/opta-*"
        entry = "arn:${AWS::Partition}:eks:${AWS::Region}:${AWS::AccountId}:access-entry/opta-*/*"
        for action in ("eks:CreateAccessEntry", "eks:ListAccessEntries"):
            self.assertIn(cluster, by_action[action])
        for action in ("eks:DescribeAccessEntry", "eks:UpdateAccessEntry", "eks:DeleteAccessEntry",
                       "eks:AssociateAccessPolicy", "eks:DisassociateAccessPolicy", "eks:ListAssociatedAccessPolicies"):
            self.assertEqual(by_action[action], [entry], action)
        # EKS checks tagging on the entry too, when it is created with tags as Terraform does.
        for action in ("eks:TagResource", "eks:UntagResource", "eks:ListTagsForResource"):
            self.assertIn(entry, by_action[action], action)


    def test_deploy_role_policies_fit_iam_size_limits(self):
        inline = sum(policy_size(doc) for _, kind, doc in deploy_role_policies() if kind == "AWS::IAM::Policy")
        self.assertLess(inline, 10240 - 500, f"inline policies total {inline}")
        for logical_id, resource in RESOURCES.items():
            if resource["Type"] == "AWS::IAM::ManagedPolicy":
                self.assertLess(policy_size(resource["Properties"]["PolicyDocument"]), 6144 - 300, logical_id)


if __name__ == "__main__":
    unittest.main()
