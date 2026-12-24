#!/usr/bin/env python3
"""Offline checks for the customer Roles Anywhere CloudFormation template."""

import json
import unittest
from pathlib import Path

import yaml


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!Ref", lambda loader, node: loader.construct_scalar(node))
Loader.add_constructor("!Sub", lambda loader, node: loader.construct_scalar(node))
Loader.add_constructor("!GetAtt", lambda loader, node: loader.construct_scalar(node))
Loader.add_constructor("!If", lambda loader, node: loader.construct_sequence(node, deep=True))
Loader.add_constructor("!Not", lambda loader, node: loader.construct_sequence(node, deep=True))
Loader.add_constructor("!Equals", lambda loader, node: loader.construct_sequence(node, deep=True))
Loader.add_constructor("!Join", lambda loader, node: loader.construct_sequence(node, deep=True))
TEMPLATE = (
    Path(__file__).resolve().parents[1]
    / "union-ai-admin/aws/union-roles-anywhere.template.yaml"
)
DOCUMENT = yaml.load(TEMPLATE.read_text(), Loader=Loader)
RESOURCES = DOCUMENT["Resources"]


def deploy_role_policies():
    """Every policy on the deploy role: (logical ID, type, policy document)."""
    for logical_id, resource in RESOURCES.items():
        props = resource.get("Properties", {})
        if resource["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy") and "UnionDeployRole" in props.get("Roles", []):
            yield logical_id, resource["Type"], props["PolicyDocument"]


def deploy_role_statements():
    return [s for _, _, doc in deploy_role_policies() for s in doc["Statement"]]


def as_list(value):
    return value if isinstance(value, list) else [value]


def statements_of(logical_id):
    return RESOURCES[logical_id]["Properties"]["PolicyDocument"]["Statement"]


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)


def policy_size(document):
    """IAM counts a policy's characters without whitespace; substitute realistic values for !Sub."""
    text = json.dumps(document, separators=(",", ":"), default=str)
    for var, value in (("${AWS::Partition}", "aws-us-gov"), ("${AWS::Region}", "us-gov-west-1"), ("${AWS::AccountId}", "022598396763")):
        text = text.replace(var, value)
    return len(text)


class RolesAnywhereTemplate(unittest.TestCase):
    def test_role_names_are_fixed_per_region(self):
        self.assertEqual(
            {k: RESOURCES[k]["Properties"]["RoleName"] for k in ["UnionDeployRole", "UnionCloudDeployerRole", "UnionBreakGlassRole"]},
            {"UnionDeployRole": "union-deploy-${AWS::Region}", "UnionCloudDeployerRole": "union-cloud-deployer-${AWS::Region}", "UnionBreakGlassRole": "union-break-glass-${AWS::Region}"},
        )
        self.assertFalse({"RoleDeployName", "RoleCloudDeployerName", "RoleBreakGlassName"} & set(DOCUMENT["Parameters"]))

    def test_profiles_have_expected_enablement_and_duration(self):
        deploy = RESOURCES["DeployProfile"]["Properties"]
        break_glass = RESOURCES["BreakGlassProfile"]["Properties"]
        self.assertTrue(deploy["Enabled"])
        self.assertTrue(deploy["AcceptRoleSessionName"])
        self.assertEqual(deploy["DurationSeconds"], "DeploySessionDurationSeconds")
        self.assertFalse(break_glass["Enabled"])
        self.assertEqual(break_glass["DurationSeconds"], 3600)

    def test_deploy_session_duration_defaults_to_three_hours(self):
        parameter = DOCUMENT["Parameters"]["DeploySessionDurationSeconds"]
        self.assertEqual(parameter["Default"], 10800)
        self.assertEqual((parameter["MinValue"], parameter["MaxValue"]), (3600, 43200))
        deploy_role = RESOURCES["UnionDeployRole"]["Properties"]
        self.assertEqual(deploy_role["MaxSessionDuration"], "DeploySessionDurationSeconds")
        self.assertNotIn("MaxSessionDuration", RESOURCES["UnionBreakGlassRole"]["Properties"])

    def test_deploy_profile_holds_both_deployment_roles(self):
        self.assertEqual(
            RESOURCES["DeployProfile"]["Properties"]["RoleArns"],
            ["UnionDeployRole.Arn", "UnionCloudDeployerRole.Arn"],
        )
        self.assertEqual(
            RESOURCES["BreakGlassProfile"]["Properties"]["RoleArns"],
            ["UnionBreakGlassRole.Arn"],
        )

    def test_cloud_deployer_trusts_apps_cert_and_reaches_union_clusters_only(self):
        role = RESOURCES["UnionCloudDeployerRole"]["Properties"]
        self.assertEqual(role["MaxSessionDuration"], "DeploySessionDurationSeconds", "it shares the deploy profile's duration")
        condition = role["AssumeRolePolicyDocument"]["Statement"][0]["Condition"]["StringEquals"]
        self.assertEqual(condition["aws:PrincipalTag/x509Subject/CN"], "union-deploy-apps")
        statement = role["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual(statement, [{
            "Effect": "Allow",
            "Action": ["eks:DescribeCluster", "eks:AccessKubernetesApi"],
            "Resource": "arn:${AWS::Partition}:eks:${AWS::Region}:${AWS::AccountId}:cluster/union-*",
        }])

    def test_outputs_cover_customer_handoff(self):
        self.assertEqual(
            set(DOCUMENT["Outputs"]),
            {
                "TrustAnchorArn", "DeployProfileArn", "DeployProfileId",
                "BreakGlassProfileArn", "BreakGlassProfileId",
                "DeployRoleArn", "CloudDeployerRoleArn", "BreakGlassRoleArn",
                "PermissionsBoundaryArn",
            },
        )

    def test_role_trusts_are_limited_to_anchor_and_expected_subject(self):
        for logical_id, subject in (
            ("UnionDeployRole", {"aws:PrincipalTag/x509Subject/CN": "union-deploy", "aws:PrincipalTag/x509Subject/OU": "union-deploy"}),
            ("UnionCloudDeployerRole", {"aws:PrincipalTag/x509Subject/CN": "union-deploy-apps", "aws:PrincipalTag/x509Subject/OU": "union-deploy"}),
            ("UnionBreakGlassRole", {"aws:PrincipalTag/x509Subject/OU": "union-break-glass"}),
        ):
            statement = RESOURCES[logical_id]["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
            self.assertEqual(statement["Principal"], {"Service": "rolesanywhere.amazonaws.com"})
            self.assertEqual(
                statement["Action"],
                ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
            )
            self.assertEqual(
                statement["Condition"]["StringEquals"],
                {"aws:SourceArn": "TrustAnchor.TrustAnchorArn", **subject},
            )

    def test_break_glass_certificate_cannot_assume_a_deploy_role(self):
        for logical_id in ("UnionDeployRole", "UnionCloudDeployerRole"):
            condition = RESOURCES[logical_id]["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]["Condition"]["StringEquals"]
            self.assertEqual(condition["aws:PrincipalTag/x509Subject/OU"], "union-deploy", logical_id)

    def test_break_glass_has_only_cluster_describe(self):
        policy = RESOURCES["UnionBreakGlassRole"]["Properties"]["Policies"][0]["PolicyDocument"]
        self.assertEqual(policy["Statement"], [{
            "Effect": "Allow",
            "Action": "eks:DescribeCluster",
            "Resource": "arn:${AWS::Partition}:eks:${AWS::Region}:${AWS::AccountId}:cluster/union-*",
        }])

    def test_source_address_limit_covers_deploy_roles_and_defaults_to_union_production(self):
        self.assertEqual(DOCUMENT["Parameters"]["AllowedSourceCidrs"]["Default"], "18.219.169.83/32,3.128.92.181/32,18.119.8.102/32")
        policy = RESOURCES["SourceAddressLimit"]
        self.assertEqual(policy["Condition"], "RestrictSourceIp")
        self.assertEqual(set(policy["Properties"]["Roles"]), {"UnionDeployRole", "UnionCloudDeployerRole"})
        self.assert_denies_outside(policy, "AllowedSourceCidrs")

    def test_break_glass_has_its_own_address_limit_off_by_default(self):
        self.assertEqual(DOCUMENT["Parameters"]["BreakGlassSourceCidrs"]["Default"], "")
        policy = RESOURCES["BreakGlassSourceAddressLimit"]
        self.assertEqual(policy["Condition"], "RestrictBreakGlassSourceIp")
        self.assertEqual(policy["Properties"]["Roles"], ["UnionBreakGlassRole"])
        self.assert_denies_outside(policy, "BreakGlassSourceCidrs")

    def assert_denies_outside(self, policy, parameter):
        [statement] = policy["Properties"]["PolicyDocument"]["Statement"]
        self.assertEqual((statement["Effect"], statement["Action"], statement["Resource"]), ("Deny", "*", "*"))
        self.assertEqual(statement["Condition"]["NotIpAddress"], {"aws:SourceIp": parameter})
        self.assertEqual(statement["Condition"]["Bool"], {"aws:ViaAWSService": "false"})

    def test_clusters_and_access_entries_are_union_only(self):
        [statement] = [s for s in deploy_role_statements() if s.get("Sid") == "UnionClusters"]
        self.assertEqual(statement["Action"], "eks:*")
        self.assertTrue(all(":cluster/union-*" in r or "/union-*/" in r for r in statement["Resource"]))
        self.assertIn("arn:${AWS::Partition}:eks:${AWS::Region}:${AWS::AccountId}:access-entry/union-*/*", statement["Resource"])

    def test_only_union_prefixes(self):
        text = TEMPLATE.read_text()
        for legacy in ("opta-", "unionai-", "Karpenter-", ":Karpenter", "rule/Karpenter"):
            self.assertNotIn(legacy, text)

    def test_every_arn_uses_the_partition(self):
        # A Deny with arn:aws: never matches in GovCloud, so the guardrail would silently do nothing.
        for arn in strings(DOCUMENT):
            if arn.startswith("arn:"):
                self.assertTrue(arn.startswith("arn:${AWS::Partition}:"), arn)

    def test_access_resources_are_protected_by_path(self):
        for logical_id, resource in RESOURCES.items():
            if resource["Type"] in ("AWS::IAM::ManagedPolicy", "AWS::IAM::Role"):
                self.assertEqual(resource["Properties"].get("Path"), "/union-access/", logical_id)
        protected = [
            "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/union-access/*",
            "arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/union-access/*",
        ]
        for logical_id in ("UnionDeployGuardrails", "UnionDataplaneBoundary"):
            [deny] = [s for s in statements_of(logical_id) if s["Sid"] == "DenyChangesToUnionAccess"]
            self.assertEqual(deny["Resource"], protected, logical_id)
        [attach] = [s for s in statements_of("UnionDeployGuardrails") if s["Sid"] == "DenyAttachingAccessPolicies"]
        self.assertEqual(attach["Condition"]["ArnLike"]["iam:PolicyARN"], protected[1])

    def test_new_roles_must_carry_the_boundary(self):
        [deny] = [s for s in statements_of("UnionDeployGuardrails") if s["Sid"] == "DenyRolesWithoutBoundary"]
        self.assertIn("iam:CreateRole", deny["Action"])
        self.assertEqual(
            deny["Condition"]["StringNotEquals"]["iam:PermissionsBoundary"],
            "arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/union-access/"
            + RESOURCES["UnionDataplaneBoundary"]["Properties"]["ManagedPolicyName"],
        )
        self.assertNotIn("Roles", RESOURCES["UnionDataplaneBoundary"]["Properties"])

    def test_creates_never_name_the_resources_they_touch(self):
        # aws:RequestTag applies to every resource in a request: a create statement that
        # also listed the parent (say, a VPC) would let Union create inside a customer's VPC.
        parents = {
            "ec2:CreateSubnet": {"vpc"}, "ec2:CreateRouteTable": {"vpc"},
            "ec2:CreateSecurityGroup": {"vpc"}, "ec2:CreateFlowLogs": {"vpc", "subnet", "natgateway"},
            "ec2:CreateNatGateway": {"vpc", "subnet", "elastic-ip"},
            "ec2:CreateVpcEndpoint": {"vpc", "subnet", "route-table", "security-group"},
        }
        for statement in deploy_role_statements():
            if "aws:RequestTag/union.ai/managed" not in statement.get("Condition", {}).get("StringEquals", {}):
                continue
            types = {r.split(":")[-1].split("/")[0] for r in as_list(statement["Resource"])}
            for action in as_list(statement["Action"]):
                self.assertFalse(parents.get(action, set()) & types, (statement.get("Sid"), action))

    def test_network_changes_need_the_managed_tag(self):
        for statement in statements_of("UnionDeployNetworkPolicy"):
            if statement["Sid"] in ("SecurityGroupRules", "UnionKeyAliases"):
                continue
            condition = json.dumps(statement["Condition"])
            self.assertTrue("union.ai/managed" in condition or "aws:eks:cluster-name" in condition, statement["Sid"])

    def test_account_wide_permissions_are_reads(self):
        allowed = {
            "ec2:Describe*", "eks:ListClusters", "eks:DescribeAddonVersions", "kms:ListAliases",
            "logs:DescribeLogGroups", "iam:ListRoles", "iam:ListPolicies", "sts:GetCallerIdentity",
            "servicequotas:GetServiceQuota", "cloudwatch:GetMetricStatistics", "ecr:GetAuthorizationToken",
            "ec2:DescribeInstances", "ec2:DescribeCapacityReservations",
        }
        for statement in deploy_role_statements():
            if statement["Effect"] == "Allow" and statement["Resource"] == "*" and "Condition" not in statement:
                self.assertLessEqual(set(as_list(statement["Action"])), allowed, statement.get("Sid"))

    def test_dropped_permissions(self):
        actions = {a for s in deploy_role_statements() if s["Effect"] == "Allow" for a in as_list(s["Action"])}
        for dropped in (
            "ec2:EnableEbsEncryptionByDefault", "ec2:DisableEbsEncryptionByDefault",
            "ec2:ModifyEbsDefaultKmsKeyId", "ec2:ResetEbsDefaultKmsKeyId",
            "ec2:GetEbsEncryptionByDefault", "ec2:GetEbsDefaultKmsKeyId",
            "ecr:PutReplicationConfiguration", "ec2:RunInstances",
        ):
            self.assertNotIn(dropped, actions)
        self.assertFalse([a for a in actions if a.startswith(("autoscaling:", "elasticache:", "ecr:Create", "ecr:Delete"))])

    def test_deploy_role_policies_fit_iam_size_limits(self):
        # A role's inline policies share 10,240 characters; each managed policy may have 6,144.
        # Leave room so the next permission doesn't fail a customer's stack update.
        inline = sum(policy_size(doc) for _, kind, doc in deploy_role_policies() if kind == "AWS::IAM::Policy")
        self.assertLess(inline, 10240 - 500, f"inline policies total {inline}")
        for logical_id, resource in RESOURCES.items():
            if resource["Type"] == "AWS::IAM::ManagedPolicy":
                self.assertLess(policy_size(resource["Properties"]["PolicyDocument"]), 6144 - 300, logical_id)


if __name__ == "__main__":
    unittest.main()
