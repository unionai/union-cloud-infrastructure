> **Warning**
> This set of CloudFormation templates is currently under active development, and frequent changes are being made. Please be aware that the code, features, and documentation might not be fully completed or entirely functional at this stage.

# Union.ai role Stack for AWS

The Union.ai role Stack for AWS gives you a iam role and few policies. Union ai will use these roles for provisioning, management and debugging purpose.

### unionai-admin-stack
CloudFormation template allows customers to create role for provisioning and managing the UnionAI infrastructure. 

[![Launch Stack](https://s3.amazonaws.com/cloudformation-examples/cloudformation-launch-stack.png)](https://console.aws.amazon.com/cloudformation/home?region=region#/stacks/new?stackName=union-ai-admin&templateURL=https://union-public.s3.amazonaws.com/templates/v0.7/union-ai-admin-role.template.yaml)

#### Resources
- It creates an AWS IAM role `union-ai-admin` with one inline policy and a separate
  managed policy for EKS upgrade reads.

#### AWS CLI Command
To create the stack, use the following AWS CLI command:

```bash
aws cloudformation create-stack \
  --output text \
  --stack-name union-ai-admin \
  --template-url "https://union-public.s3.amazonaws.com/templates/v0.7/union-ai-admin-role.template.yaml" \
  --capabilities CAPABILITY_IAM CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND
```

## Deployment access stacks

For accounts whose roles can't trust Union's AWS account, such as AWS GovCloud (US), Union
deploys through one of two stacks instead of `union-ai-admin`. The customer creates **one stack
per AWS account and region**; role and user names end in the region, so a second region needs
its own stack. The customer chooses the method per account and region in Union's console, under
Settings, Deployment access, which also links the right template.

Both stacks create the same three roles, with the same deploy permissions as `union-ai-admin`.
Because the role names match, the two stacks can't both exist in one account and region:
switching methods means deleting one stack before creating the other, and Union has no access
until the new method is saved in Union's console.

| Role | Used by | Can |
|---|---|---|
| `union-deploy-<region>` | Union's provisioning pipeline | Create and change the data plane |
| `union-cloud-deployer-<region>` | Union's ArgoCD | Describe and reach the API of `opta-*` EKS clusters |
| `union-break-glass-<region>` | A Union engineer during an incident | Describe clusters |

`AllowedSourceCidrs` (both stacks) limits Union's roles, and for access keys the IAM users, to
Union's addresses: they can't make any request from elsewhere, except requests AWS services make
on a role's behalf. It defaults to Union's production addresses, `18.219.169.83/32`,
`3.128.92.181/32` and `18.119.8.102/32`, which both Union's provisioning and its ArgoCD use.
**Keep the default unless Union asks you to change it.** Union announces any change to its
addresses in advance; applying one is a stack update of this parameter only. Setting it empty
turns the limit off, which Union doesn't recommend, and for the access-key stack it would let a
stolen key work from anywhere.

The break-glass role is limited separately. In the Roles Anywhere stack, `BreakGlassSourceCidrs`
is empty by default, so the role works from any address, but only while you enable its profile.
In the access-key stack, the break-glass user holds a long-lived key, so it stays under
`AllowedSourceCidrs`: add Union's support network, `44.241.141.47/32` and `16.59.170.183/32`,
during an incident and remove it afterwards. Union plans to replace these with a dedicated
break-glass address and will announce the new value when it's ready.

### union-roles-anywhere

Union reaches the account with short-lived certificates from a CA Union holds for the
organization and account, exchanged through IAM Roles Anywhere. No long-lived key is held for
the account.

It creates a trust anchor holding Union's CA certificate (`CACertificate`, shown in Union's
console), a deploy profile for the deploy and cloud-deployer roles, a break-glass profile
(created disabled), and the three roles. Each role trusts only certificates from that trust
anchor with its subject: CN `union-deploy` or `union-deploy-apps` with OU `union-deploy` for the
deploy and cloud-deployer roles, and OU `union-break-glass` for break-glass. A break-glass
certificate's CN names the Union engineer, which this account's CloudTrail records as the
session's source identity.

[Launch in us-gov-west-1](https://console.amazonaws-us-gov.com/cloudformation/home?region=us-gov-west-1#/stacks/quickcreate?stackName=union-deployment-roles-anywhere&templateURL=https://union-public.s3.amazonaws.com/templates/deployment-access/v1/union-roles-anywhere.template.yaml)
(change `region=` for another region; the console's link also fills in `CACertificate`).

```bash
aws cloudformation create-stack \
  --region us-gov-west-1 \
  --stack-name union-deployment-roles-anywhere \
  --template-url "https://union-public.s3.amazonaws.com/templates/deployment-access/v1/union-roles-anywhere.template.yaml" \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameters "ParameterKey=CACertificate,ParameterValue=$(cat union-ca.pem)"
```

Then enter the `TrustAnchorArn` and `DeployProfileArn` outputs in Union's console.

- Pause Union's access: `aws rolesanywhere disable-profile --profile-id <DeployProfileId>`.
- Open break-glass for an incident: `aws rolesanywhere enable-profile --profile-id <BreakGlassProfileId>`, and disable it afterwards.

### union-access-keys

Union reaches the account with an access key for an IAM user the stack creates. The user can do
nothing except assume Union's deploy roles in this account and region.

It creates the user `union-access-<region>`, the user `union-access-break-glass-<region>` (no key;
create one for an incident and delete it afterwards), and the three roles, each trusting only its
user. `union-deploy-<region>` requires sessions named `union-deploy-*`, and
`union-break-glass-<region>` sessions named `union-break-glass-*`. Union doesn't use break-glass
with an access key yet: choose the Roles Anywhere stack if you need it.

[Launch in us-gov-east-1](https://console.amazonaws-us-gov.com/cloudformation/home?region=us-gov-east-1#/stacks/quickcreate?stackName=union-deployment-access-key&templateURL=https://union-public.s3.amazonaws.com/templates/deployment-access/v1/union-access-keys.template.yaml)
(change `region=` for another region).

```bash
aws cloudformation create-stack \
  --region us-gov-east-1 \
  --stack-name union-deployment-access-key \
  --template-url "https://union-public.s3.amazonaws.com/templates/deployment-access/v1/union-access-keys.template.yaml" \
  --capabilities CAPABILITY_NAMED_IAM
```

Then create a key for `union-access-<region>` and enter it in Union's console, which checks it
with AWS before saving it:

```bash
aws iam create-access-key --user-name union-access-us-gov-east-1
```

`CreateAccessKeyInStack=true` instead creates the key in the stack and stores it in a Secrets
Manager secret in the account; only the secret's ARN is an output. `AccessKeySerial` replaces it.
Both changes cut Union's access until the new key is entered in Union's console:

- Bumping `AccessKeySerial` deletes the old key when the stack update completes, while Union still
  holds it.
- Setting `CreateAccessKeyInStack` back to `false` deletes both the key and its secret.

- Pause Union's access: `aws iam update-access-key --user-name union-access-<region> --access-key-id <id> --status Inactive`.

## Development
To get started with customizing your own stack, or contributing fixes and features:

```bash
# Generate Cloud Formation Stacks
make generate

# Run Lint
make cf-lint

# Create new stack
AWS_PROFILE="some-profile" make create-stack
```

## Release

### EKS upgrade readiness permissions

The template includes regional read access for EKS upgrade insights and update
history, add-on catalogs, EC2 instances and Capacity Reservations, and public EKS
optimized-AMI parameters. EC2 metadata is visible throughout the deployment region;
SSM access does not include customer parameters. Run
`bash scripts/test_eks_upgrade_permissions.sh` for offline scope, policy-size and
CloudFormation checks. The read statements live in `EKSUpgradeReadPolicy`, attached
to the bootstrap role. A separate managed policy keeps the existing inline policy
within the [IAM role policy-size limit](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html).

Merging this template does not update existing customer roles. The companion
`unionai/cloud` module `aws_eks_upgrade_read_permissions` provides an explicit,
per-deployment backfill. Merge both IAM PRs before an EKS rollout; apply that merged
module and verify effective read access before beginning the upgrade. Do not run a
fleet-wide role update. Keep the four `ReadEKSUpgrade*` / `ReadEKSOptimizedAMIs`
statements identical in the two repos, including region conditions. Existing grants
are preserved, including the redundant resource-scoped add-on catalog entry.

The release command below publishes the template and writes Git history. It is a
separate operator action; tests and the customer backfill do not require running it.

```bash
# Setup aws credential for unionai
# The make release_cloudformation command will create and push the specified tag in the Git repository. Additionally, it will publish the generated CloudFormation template to the designated S3 bucket.
RELEASE_TAG=v5.1.1 make release_cloudformation
```

The deployment access templates are published separately, under
`templates/deployment-access/<version>/`, where Union's console links them:

```bash
DEPLOYMENT_ACCESS_VERSION=v1 make release_deployment_access
```
