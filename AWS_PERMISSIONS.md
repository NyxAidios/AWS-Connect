# AWS Permissions

This guide maps AWS Connect features to the permissions and infrastructure they
need. Signing in and being allowed to use a resource are separate decisions.
The app does not create IAM policies, permission sets, roles, EKS access entries,
or security-group rules for you.

Saving, renaming, removing, or reordering a bookmark requires no AWS permissions.
**Go To** uses the saved AWS profile and region and needs the same permissions
as the destination listing, including the child listing it opens for ECS and
EKS resources above the container level. Restoring a saved filter requires no
extra AWS permissions. **Connect** uses the normal connection permissions
without listing resources first. EKS connections still use `get` on the named
pod to check its identity, in addition to `pods/exec`.

[Overview](README.md) | [Configuration](CONFIGURATION.md) | [AWS Permissions](AWS_PERMISSIONS.md) | [License](LICENSE.md)

## Contents

- [Where To Grant Access](#choose-where-to-grant-access)
- [Login And Profiles](#login-and-profile-settings)
- [Feature Permission Matrix](#feature-permission-matrix)
- [Read-Only Browsing](#read-only-browsing)
- [EC2 And RDS Lifecycle](#ec2-and-rds-lifecycle)
- [SSM Shells And Tunnels](#ssm-shells-and-tunnels)
- [ECS Exec](#ecs-exec)
- [EKS And Kubernetes](#eks-and-kubernetes)
- [S3 Data Access](#s3-data-access)
- [Verification And Troubleshooting](#verify-access)
- [References](#references)

## Choose Where To Grant Access

| Identity or component | Where permissions belong |
| --- | --- |
| IAM Identity Center user | The permission set assigned to that user or group in each target AWS account. Manage the permission set rather than editing its generated IAM role. |
| IAM user using console login | The IAM user's policies, group policies, and applicable session restrictions. Console login itself needs the Sign-in policy below. |
| Assumed role | Resource permissions on the target role; permission to assume it on the source identity; a trust policy on the target role. |
| EC2 instance reached through SSM | A separate instance profile or administrator-configured Systems Manager host-management role. This is not the operator's IAM role. |
| ECS container reached through ECS Exec | The ECS task role, separate from both the operator and the task execution role. |
| EKS namespace or pod | An EKS identity mapping plus Kubernetes RBAC or an appropriate EKS access policy, in addition to AWS discovery permissions. |
| Encrypted resource or cross-account S3 object | The relevant KMS key policy/grant or S3 bucket policy as well as the caller's permissions. |

Apply only the sections needed by your operators. Do not attach every example
as a single unrestricted policy. Replace example account IDs, regions, instance
IDs, bucket names, key IDs, cluster names, role names, and namespaces before use.
Examples use the commercial AWS partition (`arn:aws`); adjust partition and
service endpoints for AWS GovCloud or China regions.

An Allow is still constrained by service control policies, permissions
boundaries, session policies, resource policies, VPC endpoint policies, and
explicit Deny statements. A permission that works for the source login identity
does not automatically carry over to an assumed target role.

## Login And Profile Settings

### IAM Identity Center

Use `aws configure sso --profile development`, with your assigned SSO start URL,
SSO region, AWS account, and permission set. [Configuration](CONFIGURATION.md#initial-aws-setup)
contains a complete multi-profile example. The SSO region is the region hosting
Identity Center; the profile's ordinary `region` selects resource APIs and can
be different.

The administrator must enable the target account assignment and put the
resource permissions from this guide in its permission set. SSO browser login
and role-credential retrieval use the Identity Center authorization flow; end
users do not need Identity Center administration permissions such as
`sso:CreateAccountAssignment` or IAM role-creation permissions. Console-login
`signin:*` permissions are not required for `aws sso login`.

SSO synchronization uses the SDK's SSO role-credential and token-refresh
providers with the configured account assignments. It does not discover IAM
roles or require `iam:GetRole`. Profiles for other assignments can fail to sync
without invalidating a successful login to the selected account.

### Console Login

For a profile without `sso_*` settings, AWS Connect runs `aws login`. This needs
AWS CLI 2.32.0 or later, console sign-in access, and the AWS-managed policy
`arn:aws:iam::aws:policy/SignInLocalDevelopmentAccess` on the authenticating IAM
identity. Its relevant permissions are equivalent to this identity policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ConsoleLoginForLocalDevelopment",
      "Effect": "Allow",
      "Action": [
        "signin:AuthorizeOAuth2Access",
        "signin:CreateOAuth2Token"
      ],
      "Resource": "arn:aws:signin:*:*:oauth2/public-client/*"
    }
  ]
}
```

This permits login, not EC2, ECS, RDS, EKS, or S3 usage. Add the needed resource
policies separately. Prefer a role or Identity Center permission set over
long-lived access keys, and do not use the AWS root user for routine operation.
The app never deletes existing keys to convert a profile to console login.

The CLI manages `login_session` and its credential cache. Native boto3 login
support or the app's refreshable CLI fallback uses the same profile permissions;
neither bypasses IAM nor needs a separate IAM permission for
`configure export-credentials`.

### Assume A Role

Authenticate the source profile first, then select the target role profile in
the app. For example, after configuring `iam-user` as described in
[Configuration](CONFIGURATION.md#iam-user-console-login):

```ini
[profile development-role]
role_arn = arn:aws:iam::111122223333:role/AwsConnectOperator
source_profile = iam-user
role_session_name = aws-connect
region = us-east-1
```

The source can instead be a configured SSO profile. The app's AWS Login button
targets the selected profile; it does not rewrite a role profile or recursively
log in its source. If the CLI rejects the role profile's provider configuration,
log in the source explicitly and reselect or refresh the target profile. Profiles
requiring interactive credential/MFA prompts need a credential flow that can
complete outside the app; the app does not supply arbitrary CLI prompt answers.

For cross-account role assumption, both sides must allow the relationship.
Attach this identity policy to the source user/role or its permission set:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AssumeApplicationOperatorRole",
      "Effect": "Allow",
      "Action": "sts:AssumeRole",
      "Resource": "arn:aws:iam::111122223333:role/AwsConnectOperator"
    }
  ]
}
```

Put this trust policy on `AwsConnectOperator` in the destination account. Replace
the source role with the actual permanent IAM role ARN, not an STS
`assumed-role/...` session ARN:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "TrustTheApprovedSourceRole",
      "Effect": "Allow",
      "Principal": {
        "AWS": "arn:aws:iam::444455556666:role/SourceDeveloperRole"
      },
      "Action": "sts:AssumeRole"
    }
  ]
}
```

Attach the browsing and action policies below to the destination role, not just
the source role. For an Identity Center source, use the complete generated IAM
role ARN, including its path, in the trust relationship. Apply your
organization's external-ID, MFA, or session-tag requirements where appropriate;
their condition keys must match the chosen authentication method. The examples
do not grant `iam:PassRole`, which normal use of this app does not require.

## Feature Permission Matrix

These are caller permissions. The connection sections also describe separate
target-side roles and network prerequisites. Refresh and bulk actions use the
same permissions as their individual operations, applied to every affected
resource.

| App action | Required permission or authorization | Scope or qualification |
| --- | --- | --- |
| Discover regions | `ec2:DescribeRegions` | `Resource: "*"`; also used when working with other service tabs. |
| Verify credentials/account identity | STS `GetCallerIdentity` | Valid credentials and connectivity are required; this API does not require a separate `sts:GetCallerIdentity` Allow. |
| Browse/filter EC2 and poll Start/Stop results | `ec2:DescribeInstances` | Regional discovery; instance tags arrive in this response, so `ec2:DescribeTags` is not needed for the current table. |
| Start or stop EC2 | `ec2:StartInstances`, `ec2:StopInstances` | Grant only the action(s) needed on approved instance ARNs. |
| Connect to EC2 | `ssm:StartSession`, `ssmmessages:OpenDataChannel`; session cleanup with `ssm:TerminateSession` | Target instance, session document, and caller's session resources; SSM must be configured on the instance. |
| SSH or SFTP over Session Manager to EC2 | Same SSM actions as EC2 Connect, with `AWS-StartSSHSession` as the session document | The instance must run `sshd` and accept the credentials. SFTP also needs the SFTP subsystem and filesystem access. |
| Port-forward to EC2 or a remote host | EC2 Connect's SSM permissions; optional `ssm:DescribeSessions` for recovery cleanup | Also authorize the corresponding AWS port-forwarding document. Normal cleanup uses the recorded session ID; optional discovery needs `Resource: "*"`. |
| Browse RDS and poll Start/Stop results | `rds:DescribeDBInstances` | DB-instance discovery, not database query access. |
| Display RDS tags | `rds:ListTagsForResource` | DB-instance ARNs; denied tag reads can leave tags absent without hiding the row. |
| Start or stop RDS | `rds:StartDBInstance`, `rds:StopDBInstance` | Approved DB-instance ARNs; not Aurora/cluster lifecycle actions. |
| Port-forward to RDS | RDS/EC2 discovery plus the SSM remote-host permissions | The SSM target is a reachable EC2 instance; no RDS session or database authentication is performed by the app. |
| Browse ECS clusters/services/tasks/containers | `ecs:ListClusters`, `ecs:ListServices`, `ecs:ListTasks`, `ecs:DescribeTasks` | Add `ecs:ListTagsForResource` for displayed tags. |
| Execute a copied ECS cluster/service describe command | `ecs:DescribeClusters`, `ecs:DescribeServices` | Additional read permissions for those CLI commands; task describe uses `ecs:DescribeTasks`. |
| Connect to an ECS container | `ecs:ExecuteCommand` | Approved cluster/task ARNs; ECS Exec, the task role, and its managed agent must be configured. |
| Browse EKS clusters / build the isolated kubeconfig | `eks:ListClusters`, `eks:DescribeCluster` | Discovery is distinct from in-cluster Kubernetes authorization. |
| Browse EKS namespaces/deployments/pods/containers | Kubernetes `get`/`list` on namespaces, deployments, and pods | Cluster-level namespace enumeration plus namespace-scoped workload access. |
| Connect to an EKS container | Kubernetes access to `pods/exec` | Granted through RBAC or an EKS access policy; not `ecs:ExecuteCommand` or `ssm:StartSession`. |
| Execute copied `kubectl describe` commands | Kubernetes reads for the resource and related events/replica sets/namespace limits | These commands can need more reads than the app's normal lists. |
| Browse S3 buckets | `s3:ListAllMyBuckets`, `s3:GetBucketLocation` | Account bucket discovery and region resolution; older SDKs may resolve each returned bucket locally. |
| Browse S3 folders/objects or resolve a pasted object address | `s3:ListBucket` | Bucket ARN, not an object ARN. |
| Download, open, or drag S3 objects to the desktop | `s3:GetObject` | Object ARNs; folders also need `s3:ListBucket`; KMS can add requirements. |
| Upload or create an S3 folder | `s3:PutObject` | Object ARNs; folder creation writes a zero-byte key ending in `/`. |
| Managed multipart upload / failure cleanup | `s3:PutObject`, `s3:AbortMultipartUpload` | Create/upload/complete multipart calls authorize with `PutObject`; these are not separate IAM action names. |
| Delete S3 objects/folders | `s3:DeleteObject` | Folder deletion also enumerates with `s3:ListBucket`. |
| Sync remote to local | `s3:ListBucket`, `s3:GetObject` | Deleting extraneous local files needs local filesystem rights, not `s3:DeleteObject`. |
| Sync local to remote | `s3:ListBucket`, `s3:PutObject`, multipart cleanup permission | Add `s3:DeleteObject` only if deleting extraneous remote objects. |
| Search, cached Info, copy paths/commands | No additional AWS API permission by itself | Loading or refreshing the underlying data and later executing a copied command still need their own permissions. |

## Read-Only Browsing

This convenience policy permits discovery and metadata/tag reads across the
selected account's regional EC2, RDS, ECS, and EKS resources. Remove service
statements for tabs your users do not need. It grants no shell access,
start/stop, S3 object access, or Kubernetes access.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "RegionAndInstanceDiscovery",
      "Effect": "Allow",
      "Action": ["ec2:DescribeRegions", "ec2:DescribeInstances"],
      "Resource": "*"
    },
    {
      "Sid": "DatabaseDiscoveryAndTags",
      "Effect": "Allow",
      "Action": ["rds:DescribeDBInstances", "rds:ListTagsForResource"],
      "Resource": "*"
    },
    {
      "Sid": "ContainerDiscoveryAndDescribeCommands",
      "Effect": "Allow",
      "Action": [
        "ecs:ListClusters", "ecs:ListServices", "ecs:ListTasks",
        "ecs:DescribeTasks", "ecs:ListTagsForResource",
        "ecs:DescribeClusters", "ecs:DescribeServices"
      ],
      "Resource": "*"
    },
    {
      "Sid": "KubernetesClusterDiscovery",
      "Effect": "Allow",
      "Action": ["eks:ListClusters", "eks:DescribeCluster"],
      "Resource": "*"
    }
  ]
}
```

`Resource: "*"` here intentionally permits account-wide browsing; it is not a
claim that every listed action lacks resource-level support. APIs such as
`ec2:DescribeInstances`, `ec2:DescribeRegions`, `ecs:ListClusters`, and
`eks:ListClusters` require wildcard resources. Split the other actions into
separate statements and restrict supported resource ARNs/conditions when you
need narrower access. The app's text filters are not an authorization boundary.

## EC2 And RDS Lifecycle

Add this policy to the operator identity or target role only if Start/Stop is
required. Keep the read policy for selection and polling. This example permits
one EC2 instance and one RDS DB instance:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ManageApprovedInstancePower",
      "Effect": "Allow",
      "Action": ["ec2:StartInstances", "ec2:StopInstances"],
      "Resource": "arn:aws:ec2:us-east-1:111122223333:instance/i-0123456789abcdef0"
    },
    {
      "Sid": "ManageApprovedDatabasePower",
      "Effect": "Allow",
      "Action": ["rds:StartDBInstance", "rds:StopDBInstance"],
      "Resource": "arn:aws:rds:us-east-1:111122223333:db:example-db"
    }
  ]
}
```

Remove Stop permissions for start-only operators, or remove the EC2/RDS
statement entirely if not needed. There is no need for `ec2:TerminateInstances`,
`rds:DeleteDBInstance`, or cluster start/stop permissions for these controls.
Encrypted resources also depend on their configured KMS keys remaining usable;
do not grant unrestricted `kms:*` to troubleshoot a disabled or inaccessible key.

Permission does not override service eligibility. EC2 Start/Stop is limited to
eligible stopped/running EBS-backed instances. RDS Start/Stop is instance-level;
Aurora/cluster-managed instances and other unsupported replication/engine states
remain ineligible. Stopped RDS DB instances can be restarted automatically by
AWS after the service's allowed stop duration.

## SSM Shells And Tunnels

### Operator Policy

By default, EC2 Connect opens an SSM shell. The optional SSH connection uses
`AWS-StartSSHSession`. EC2 port forwarding uses
`AWS-StartPortForwardingSession`. Forwarding to a remote host, including an RDS
endpoint, uses `AWS-StartPortForwardingSessionToRemoteHost` on the chosen EC2
instance. Grant only the document(s) needed for the operator's workflow:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "StartApprovedManagedInstanceSessions",
      "Effect": "Allow",
      "Action": "ssm:StartSession",
      "Resource": [
        "arn:aws:ec2:us-east-1:111122223333:instance/i-0123456789abcdef0",
        "arn:aws:ssm:us-east-1:111122223333:document/SSM-SessionManagerRunShell",
        "arn:aws:ssm:us-east-1::document/AWS-StartSSHSession",
        "arn:aws:ssm:us-east-1::document/AWS-StartPortForwardingSession",
        "arn:aws:ssm:us-east-1::document/AWS-StartPortForwardingSessionToRemoteHost"
      ]
    },
    {
      "Sid": "UseAndCloseOwnSessionChannels",
      "Effect": "Allow",
      "Action": ["ssmmessages:OpenDataChannel", "ssm:TerminateSession"],
      "Resource": "arn:aws:ssm:us-east-1:111122223333:session/${aws:userid}-*"
    }
  ]
}
```

The empty account component in AWS-managed document ARNs is intentional. The
shell preferences document `SSM-SessionManagerRunShell` is account-owned. Adapt
that ARN if your administrator uses a different supported session document.
An SSM StartSession grant must cover both the managed instance and the selected
document. The regular SSM shell (**Connect**, or **SSM** when SSH is primary)
uses the default shell document.
Validate default-document authorization as well when enforcing tunnel-only access.

`${aws:userid}` is an IAM policy variable, not an example value to replace. The
session pattern follows AWS's sample policies. Federated role session IDs and
names require care: verify the actual `SessionId` returned for each login type
and scope channel/cleanup access to that identity's sessions. Do not substitute
`${aws:username}` for federated roles; it is an IAM-user-only context key. Do not
silently broaden this to every user's session to resolve a mismatch.

Port-forward cleanup normally calls `ssm:TerminateSession` with the session ID
recorded when the tunnel was created. `ssm:DescribeSessions` is not required for
normal startup, forwarding, restart, or cleanup. Keep TerminateSession scoped to
the caller's sessions as above.

The app restarts a failed tunnel by starting a new session, not by invoking
`ssm:ResumeSession`. Grant ResumeSession only if operators need it outside the
app. Normal use does not need `ssm:SendCommand`, `ssm:CreateDocument`,
or console-only document-listing permissions. If Session Manager preferences
enable customer-managed KMS session encryption, the caller also needs
`kms:GenerateDataKey` and the managed instance needs `kms:Decrypt` on that key,
with the corresponding key-policy/grant authorization.

#### Optional Cleanup Discovery

If a failed startup leaves the session ID unavailable, the app may try
`ssm:DescribeSessions` to recover a uniquely identified session from that launch.
Discovery is best effort: denial or failure does not prevent local tunnel
cleanup, restart, or application exit. When remote cleanup cannot be confirmed,
the app reports that uncertainty rather than selecting another session by time.

Administrators may add this separate optional policy. DescribeSessions does not
support resource-level permissions, so it requires `Resource: "*"`. It allows
listing session metadata in the account and region; the app's target-instance
filter is not an IAM restriction. Do not broaden TerminateSession permissions.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "OptionalPortForwardCleanupDiscovery",
      "Effect": "Allow",
      "Action": "ssm:DescribeSessions",
      "Resource": "*"
    }
  ]
}
```

### Managed Instance Setup

An administrator must configure the EC2 instance as an online Systems Manager
managed node. A common configuration is an EC2 instance profile with
`arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore` and this role trust policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {"Service": "ec2.amazonaws.com"},
      "Action": "sts:AssumeRole"
    }
  ]
}
```

Systems Manager Default Host Management Configuration is another
administrator-managed option. The operator does not need permission to attach
an instance profile simply to connect through an already-configured node.

- Install and run a supported SSM Agent. Direct port forwarding needs at least
  version 2.3.672.0; forwarding to a remote host needs at least 3.1.1374.0.
- Allow the node outbound HTTPS to the required regional Systems Manager and
  `ssmmessages` endpoints, through internet/NAT or correctly configured VPC
  endpoints. Older supported agent/region combinations can also use
  `ec2messages`. Endpoint policies, DNS, security groups, and network ACLs matter.
- Install AWS CLI and the Session Manager plugin on the operator's computer.
  SSH over Session Manager requires [the installed OpenSSH client](https://github.com/NyxAidios/AWS-Connect/wiki/Installation#prerequisites),
  SSM Agent 2.3.672.0 or newer, and Session Manager plugin 1.1.23.0 or newer.
  The instance must run `sshd` on the configured port. IAM authorizes the
  tunnel, but `sshd` authenticates the OS account separately. No inbound
  SSH security-group rule is needed.
- For [SFTP file transfers](CONFIGURATION.md#sftp-file-transfers), enable the
  `sftp` subsystem in `sshd` and grant the SSH account access to the relevant
  paths: read for downloads, write for uploads. SFTP uses the same
  `AWS-StartSSHSession` permission as SSH and does not use AWS Transfer
  Family or S3 permissions.
- For a remote-host/RDS tunnel, the EC2 node must resolve and reach the
  destination and its port. Permit that traffic in the destination's security
  group and network rules. The RDS endpoint itself does not run SSM Agent.
- Shell access uses the host's configured Session Manager OS account/Run As
  settings. Database authentication, TLS, and database authorization are
  separate from the tunnel. Port forwarding can expose any destination reachable
  from the node that the allowed document permits; IAM is not a replacement for
  network segmentation or carefully restricted session documents.

Session Manager cannot record SSH or SFTP session contents or tunneled
database/application payloads. Treat tunnel permissions as access to the
underlying service, not just resource metadata access.

### Optional Database IAM Authentication

The app opens a TCP tunnel; it does not authenticate to the database or generate
database authentication tokens. If an external database client uses RDS IAM
authentication, separately enable that feature, configure the database user, and
grant that client identity `rds-db:connect`. For example:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ConnectAsAnApprovedDatabaseUser",
      "Effect": "Allow",
      "Action": "rds-db:connect",
      "Resource": "arn:aws:rds-db:us-east-1:111122223333:dbuser/db-ABCDEFGHIJKLMNOPQRSTU01234/app_user"
    }
  ]
}
```

This ARN uses the database resource ID, not the DB instance identifier or its
ordinary `arn:aws:rds:...:db:...` ARN. Password-based database authentication
does not need this permission. Neither option gives the app permission to read
Secrets Manager secrets; secret retrieval is not an app feature.

## ECS Exec

### Operator Policy

Add this policy to the operator's identity or target role alongside ECS
discovery. It permits Exec into the `app` container in one cluster's tasks:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ExecIntoApprovedContainers",
      "Effect": "Allow",
      "Action": "ecs:ExecuteCommand",
      "Resource": [
        "arn:aws:ecs:us-east-1:111122223333:cluster/example-cluster",
        "arn:aws:ecs:us-east-1:111122223333:task/example-cluster/*"
      ],
      "Condition": {
        "StringEquals": {"ecs:container-name": "app"}
      }
    }
  ]
}
```

Replace the container name and resource ARNs. If you use cluster/task tags to
further restrict Exec, ensure the required tags exist on the resources evaluated
by the policy; service tags alone do not necessarily authorize a task.
`ecs:ExecuteCommand` is not the same as `ssm:StartSession`: do not grant direct
SSM access to ECS tasks as a workaround, since it can bypass ECS Exec logging.

### Task Role And Agent

The task must have ECS Exec enabled and its selected container's
`ExecuteCommandAgent` must be running. An administrator must enable Exec for the
service/new tasks and redeploy as necessary; granting IAM permissions does not
enable Exec on already-running tasks. The app does not perform that deployment.

Attach this policy to the **task role** (`taskRoleArn`), not the task execution
role used for image pulls/log-driver setup, and not the operator role:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "EcsExecAgentChannels",
      "Effect": "Allow",
      "Action": [
        "ssmmessages:CreateControlChannel",
        "ssmmessages:CreateDataChannel",
        "ssmmessages:OpenControlChannel",
        "ssmmessages:OpenDataChannel"
      ],
      "Resource": "*"
    }
  ]
}
```

The task role must trust `ecs-tasks.amazonaws.com` for `sts:AssumeRole`; have an
administrator restrict its trust with appropriate source-account/source-ARN
conditions. Use a supported ECS agent/Fargate platform, a writable container
filesystem, and connectivity to `ssmmessages` (plus KMS/logging destinations
when configured). Install the Session Manager plugin locally. The app starts
`/bin/sh`, optionally switching to bash, so target containers need a compatible
shell. ECS Exec commands run as root even if the container otherwise uses a
different user: treat this as privileged workload access, including access to
data and credentials available inside the task.

### Conditional Encryption And Logging

| Configuration | Additional permissions and owner |
| --- | --- |
| Customer-managed KMS encryption of Exec sessions | Caller: `kms:GenerateDataKey`; task role: `kms:Decrypt`, both on the configured key and authorized by its key policy/grants. |
| Exec logging to CloudWatch Logs | Task role: `logs:DescribeLogGroups` on `*`; `logs:CreateLogStream`, `logs:DescribeLogStreams`, `logs:PutLogEvents` on the configured log group/streams. |
| Exec logging to S3 | Task role: `s3:GetBucketLocation`, `s3:GetEncryptionConfiguration` on the log bucket; `s3:PutObject` on its log-object prefix. Add applicable KMS key authorization for encrypted storage. |

The cluster's Exec logging/encryption settings and destination resource policies
must also be configured. The container image needs the tools required by ECS
Exec logging, including `script` and `cat`. These task-side logging permissions
do not need to be granted to the desktop operator merely to open an Exec
session, and the app does not require permission to create log groups or read
their contents.

## EKS And Kubernetes

### AWS Discovery Policy

To replace the broad EKS statement in the browsing example with access to one
cluster's configuration, use:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ListClusterNames",
      "Effect": "Allow",
      "Action": "eks:ListClusters",
      "Resource": "*"
    },
    {
      "Sid": "DescribeTheApprovedCluster",
      "Effect": "Allow",
      "Action": "eks:DescribeCluster",
      "Resource": "arn:aws:eks:us-east-1:111122223333:cluster/example-cluster"
    }
  ]
}
```

Listing cluster names is account/region-wide; IAM does not filter that list to
the single DescribeCluster ARN. Keep `ec2:DescribeRegions` for region discovery.
`aws eks update-kubeconfig` needs DescribeCluster. There is no `eks:GetToken`
IAM action to add: the CLI creates a token using the AWS identity, and EKS then
authenticates that identity. `eks:AccessKubernetesApi` is not a substitute for
the Kubernetes authorization required by the app's `kubectl` commands.

### Identity Mapping

An administrator must map the operator's IAM role/user into the cluster. For
access entries, the cluster authentication mode must be `API` or
`API_AND_CONFIG_MAP`. One option is a STANDARD access entry with a Kubernetes
group, followed by the RBAC example below. An administrator, not the ordinary
app operator, runs this against an existing cluster:

```bash
aws eks create-access-entry \
  --profile cluster-admin \
  --region us-east-1 \
  --cluster-name example-cluster \
  --principal-arn arn:aws:iam::111122223333:role/AwsConnectOperator \
  --type STANDARD \
  --kubernetes-groups aws-connect-users
```

Use the permanent IAM role ARN, including a path if present, not the temporary
STS session ARN. Older clusters can use administrator-managed `aws-auth`
mappings, subject to that mechanism's role-ARN/path limitations. Prefer access
entries for new configurations. Alternatively, administrators can associate EKS
access policies with appropriate scopes; these are EKS authorization policies,
not ordinary IAM policies attached to the role.

Creating entries, changing authentication mode, or associating access policies
can require admin permissions such as `eks:CreateAccessEntry`,
`eks:UpdateClusterConfig`, and `eks:AssociateAccessPolicy`. None is a runtime
requirement for an already-provisioned app user. Applying the following RBAC
objects likewise requires an existing Kubernetes administrator authorized to
create/bind the roles. Do not give app users cluster-admin solely to bypass a
missing mapping.

### Scoped RBAC Example

This example grants namespace-name discovery across the cluster, workload
reads only in the existing `application` namespace, and a separate optional
Exec grant in that namespace. Have an administrator apply the objects to the
intended cluster. Remove the final Role/RoleBinding pair for read-only users.

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: aws-connect-namespace-reader
rules:
  - apiGroups: [""]
    resources: ["namespaces"]
    verbs: ["get", "list"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: aws-connect-namespace-reader
subjects:
  - kind: Group
    name: aws-connect-users
    apiGroup: rbac.authorization.k8s.io
roleRef:
  kind: ClusterRole
  name: aws-connect-namespace-reader
  apiGroup: rbac.authorization.k8s.io
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: aws-connect-workload-reader
  namespace: application
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list"]
  - apiGroups: ["apps"]
    resources: ["deployments"]
    verbs: ["get", "list"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: aws-connect-workload-reader
  namespace: application
subjects:
  - kind: Group
    name: aws-connect-users
    apiGroup: rbac.authorization.k8s.io
roleRef:
  kind: Role
  name: aws-connect-workload-reader
  apiGroup: rbac.authorization.k8s.io
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: aws-connect-container-exec
  namespace: application
rules:
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["get", "create"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: aws-connect-container-exec
  namespace: application
subjects:
  - kind: Group
    name: aws-connect-users
    apiGroup: rbac.authorization.k8s.io
roleRef:
  kind: Role
  name: aws-connect-container-exec
  apiGroup: rbac.authorization.k8s.io
```

The app lists namespaces before drilling into a workload, so a namespace-only
access policy that cannot enumerate namespaces may be insufficient. The
ClusterRole above reveals namespace names/status across the cluster, but does
not grant workload reads in those namespaces. Attempting to open an ungranted
namespace can still return Forbidden. Consider this visibility explicitly when
designing tenant isolation.

`pods/exec` includes `create` for POST-based exec and `get` for clients/transports
that use GET/WebSocket authorization; verify the requirements of your supported
Kubernetes/kubectl versions. Namespace scoping does not isolate containers
inside a pod: Exec can expose the workload's mounted data and credentials.
The target must contain the shell used by the app.

Copied `kubectl describe` commands can additionally read events
(`apiGroups: [""]`, and `events.k8s.io` where used), ReplicaSets
(`apiGroups: ["apps"]`), and namespace ResourceQuotas/LimitRanges. Add scoped
`get`/`list` rules for `events`, `replicasets`, `resourcequotas`, and `limitranges`
only when those command outputs are needed. The app does not require
Secrets reads, pod creation/deletion, deployment updates, node administration,
or `pods/attach` for its normal browsing and Exec controls.

Finally, the operator's computer must reach the cluster API endpoint over HTTPS.
Private-only endpoints require the appropriate VPC/VPN/connected-network
access; a valid IAM policy and access entry do not establish that connection.
Use a `kubectl` version compatible with the cluster and enable EKS in the app's
settings. The app creates its own profile/region kubeconfig; it does not change
your IAM/EKS authorization to match another local kubeconfig context.

## S3 Data Access

### Browse And Download

The S3 root lists general-purpose buckets owned by the selected profile's
account. `s3:ListAllMyBuckets` needs `Resource: "*"` and cannot be narrowed to
one bucket ARN. A cross-account bucket policy does not make that bucket appear
in this root listing. To discover it there, use an appropriate role in its owner
account. To open a known location directly, paste `s3://bucket/prefix/` into the
S3 address bar; the selected profile must already have the required caller and
bucket-policy permissions. Direct navigation does not assume another role or
bypass authorization. Directory buckets and access-point-only discovery are not
covered by these examples or the app's root-listing workflow.

This identity policy permits bucket discovery, browsing one bucket's metadata,
and downloading objects only under its `app-data/` prefix:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DiscoverAccountBuckets",
      "Effect": "Allow",
      "Action": "s3:ListAllMyBuckets",
      "Resource": "*"
    },
    {
      "Sid": "LocateTheApprovedBucket",
      "Effect": "Allow",
      "Action": "s3:GetBucketLocation",
      "Resource": "arn:aws:s3:::example-application-data"
    },
    {
      "Sid": "BrowseApprovedBucketMetadata",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::example-application-data"
    },
    {
      "Sid": "DownloadApprovedPrefix",
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::example-application-data/app-data/*"
    }
  ]
}
```

This intentionally exposes all bucket names in the account and all object
names/listing metadata in the approved bucket, but not other objects' content.
Other buckets can still appear in the root and fail when opened. To permit
downloads from the whole approved bucket, change only the object resource to
`arn:aws:s3:::example-application-data/*`.

Opening a bucket from the bucket list requests its root. If a policy allows
`ListBucket` only when `s3:prefix` is `app-data/*`, enter
`s3://example-application-data/app-data/` directly in the address bar instead.
That listing requests the prefix without first listing the bucket root.
Navigating to a parent outside the permitted prefix can still fail.

A pasted address without a trailing `/` checks for an exact object using a
bounded `ListObjectsV2` request. If found, the whole containing prefix is listed
and the object is selected; otherwise the folder prefix is listed. This needs
`s3:ListBucket` conditions that permit both the object lookup and its containing
prefix. Permission for only the exact key is insufficient to show its siblings.
No object content is downloaded. End a folder address with `/` to skip the
object lookup, especially when listing conditions permit only that
slash-terminated prefix. Downloads still require `s3:GetObject`.

Opening the S3 tab can still attempt account bucket discovery, which requires
`s3:ListAllMyBuckets`; a direct prefix listing uses `s3:ListBucket` instead.
IAM conditions do not filter forbidden keys out of an otherwise successful
listing. Do not use the unrestricted bucket-listing statement in the example
above if listing metadata outside the prefix must remain confidential: restrict
the policy to approved prefixes. Entering a prefix does not narrow permissions
already granted by that policy.

For older SDKs, region filtering may call GetBucketLocation for every bucket
returned by ListBuckets. Buckets without location permission may not be
classified reliably by that fallback. Review that compatibility/visibility
trade-off before broadening GetBucketLocation permissions across the account.

### Upload And Delete

Add this identity policy only for approved writes. Its statements are separate
so Delete can be omitted entirely for upload-only users:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "UploadAndCleanUpMultipartTransfers",
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:AbortMultipartUpload"],
      "Resource": "arn:aws:s3:::example-application-data/app-data/*"
    },
    {
      "Sid": "DeleteApprovedObjects",
      "Effect": "Allow",
      "Action": "s3:DeleteObject",
      "Resource": "arn:aws:s3:::example-application-data/app-data/*"
    }
  ]
}
```

Folder uploads, folder downloads/deletes, and sync also need the browsing/listing
permissions because the app builds a remote object inventory. `HeadObject`, used
by managed downloads, authorizes with `s3:GetObject`; there is no `s3:HeadObject`
IAM action. Multipart create/upload/complete uses `s3:PutObject`, while aborting
an incomplete transfer uses `s3:AbortMultipartUpload`. Normal app uploads do not
list existing multipart uploads or resume uploaded parts; add
`s3:ListBucketMultipartUploads` / `s3:ListMultipartUploadParts` only for separate
tools or SDK paths that actually perform those operations.

Deleting extraneous files during **remote-to-local** sync deletes local files.
Only **local-to-remote** sync with remote deletion enabled needs
`s3:DeleteObject`. The app uses current-object APIs rather than a version-history
browser: deletes in versioned buckets normally create delete markers and do not
purge prior versions. These examples do not grant `s3:DeleteObjectVersion`,
retention bypass, or bucket deletion. Object Lock, retention, and bucket policies
remain effective.

### Encryption And Bucket Policies

SSE-S3 needs no KMS permissions. For a customer-managed SSE-KMS key, downloads
need `kms:Decrypt`; uploads need `kms:GenerateDataKey`, and multipart operations
also need `kms:Decrypt`. Checksum-enabled SDK HEAD/GET paths can have additional
KMS requirements, including GenerateDataKey for applicable requests. For an
operator allowed to read and write with one key through S3, a scoped example is:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "UseTheApprovedS3EncryptionKey",
      "Effect": "Allow",
      "Action": ["kms:Decrypt", "kms:GenerateDataKey"],
      "Resource": "arn:aws:kms:us-east-1:111122223333:key/12345678-1234-1234-1234-123456789012",
      "Condition": {
        "StringEquals": {
          "kms:ViaService": "s3.us-east-1.amazonaws.com",
          "kms:CallerAccount": "111122223333"
        }
      }
    }
  ]
}
```

Adjust key region, caller account, and service endpoint. The key policy must
permit the role or enable the applicable IAM delegation; cross-account KMS use
needs authorization on both sides and a suitable customer-managed key. This
S3-only ViaService condition is not a session-encryption policy for SSM/ECS
callers making direct KMS requests. If you add encryption-context restrictions,
account for S3 Bucket Keys, which can use a bucket rather than an object ARN as
the context.

Bucket policies, endpoint policies, ownership, and explicit Deny statements
must permit the same requests. Cross-account S3 access needs both the caller's
identity policy and the bucket's resource-policy authorization; object/KMS
permissions are separate. No ACL-management permission is needed for normal
app uploads. Prefer bucket-owner-enforced Object Ownership where appropriate.

Uploads use bucket defaults and the transfer client's normal request options;
the app does not offer per-transfer ACL, SSE-C key, explicit KMS-key-header, or
Requester Pays controls. If a bucket policy requires request headers the app
does not send, additional IAM Allows will not fix that requirement. Use a
compatible approved client/workflow rather than weakening security controls.
Archived objects must be restored through an appropriate separate workflow
before download; the app does not initiate Glacier restores.

## Verify Access

Have an administrator review and deploy the selected examples. Test first with
the exact profile, region, and resources that the app will use. The following
are read-only checks; they can still generate API audit records:

```bash
aws sts get-caller-identity --profile development-role
aws ec2 describe-regions --profile development-role --region us-east-1
aws ec2 describe-instances --profile development-role --region us-east-1
aws rds describe-db-instances --profile development-role --region us-east-1
aws ecs list-clusters --profile development-role --region us-east-1
aws eks describe-cluster --name example-cluster --profile development-role --region us-east-1
aws s3api list-buckets --profile development-role
aws s3api list-objects-v2 --bucket example-application-data --prefix app-data/ --max-keys 1 --profile development-role
```

For EKS, test against the same cluster/context and namespace, not an unrelated
default kubeconfig. `kubectl auth can-i` can check the RBAC-backed example above:

```bash
kubectl --context example-cluster-context auth can-i list namespaces
kubectl --context example-cluster-context auth can-i list deployments -n application
kubectl --context example-cluster-context auth can-i get pods -n application
kubectl --context example-cluster-context auth can-i create pods/exec -n application
kubectl --context example-cluster-context auth can-i get pods/exec -n application
```

Replace the context with the actual kubeconfig context; the app uses a cluster
ARN context in its own kubeconfig. EKS access-policy grants are not fully
represented by Kubernetes RBAC introspection; verify the actual read operation
as well when using EKS access policies rather than these RBAC groups. Do not
start/stop resources, open privileged shells, upload/delete objects, or apply
IAM/Kubernetes changes merely to test a policy against production.

| Symptom | Check before adding permissions |
| --- | --- |
| Login succeeds but a tab returns AccessDenied | Effective target role/permission set, exact API action/resource, region, boundaries/SCPs, endpoint/resource policies, and explicit Deny. |
| Resources appear but tags are missing | `rds:ListTagsForResource` or `ecs:ListTagsForResource` on the displayed resource ARNs. |
| EC2/RDS action is disabled | Selection and service state/eligibility; the app does not infer IAM permission from a button's enabled state. |
| SSM reports TargetNotConnected | Managed-node/agent health, node role, region, DNS, and outbound endpoint connectivity; extra operator Allow statements alone do not bring a node online. |
| SSH over SSM reports Permission denied or a host-key error | Verify the target OS account, accepted SSH credential, and server host key. These checks are separate from IAM authorization to start the tunnel. |
| RDS tunnel opens but the client cannot log in | Database user/password or IAM DB authentication, database authorization, TLS/server-name verification, and routing from the managed EC2 node. |
| ECS reports that Exec is unavailable | Exec enabled on the running task, agent status, task role versus execution role, supported platform, writable filesystem, and endpoints. |
| EKS lists clusters but kubectl is Unauthorized/Forbidden | Correct IAM principal mapping and namespace/Exec grants; distinguish failed authentication from an authenticated principal lacking authorization. |
| S3 lists objects but download/upload fails | Object ARN scope, KMS rights/key policy, bucket-policy conditions, retention/storage state, and unsupported required request headers. |

Policy JSON parsing and IAM policy validation cannot prove live access. Use IAM
Access Analyzer policy validation or your organization's review tooling, then
evaluate in a controlled environment with the real identities and resource
policies. Do not grant AdministratorAccess as a troubleshooting shortcut.

## References

- [Console-login managed policy](https://docs.aws.amazon.com/aws-managed-policy/latest/reference/SignInLocalDevelopmentAccess.html)
- [IAM Identity Center permission sets](https://docs.aws.amazon.com/singlesignon/latest/userguide/permissionsetsconcept.html)
- [Cross-account role access](https://docs.aws.amazon.com/IAM/latest/UserGuide/tutorial_cross-account-with-roles.html)
- [STS GetCallerIdentity permissions](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetCallerIdentity.html)
- [Session Manager caller policies](https://docs.aws.amazon.com/systems-manager/latest/userguide/getting-started-restrict-access-quickstart.html)
- [Session Manager shell and port-forward setup](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html)
- [SSH through Session Manager setup and permissions](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-getting-started-enable-ssh-connections.html)
- [ECS Exec permissions, encryption, and logging](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-exec.html)
- [ECS task-role channel permissions](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task-iam-roles.html#ecs-exec-required-iam-permissions)
- [EKS identity access entries](https://docs.aws.amazon.com/eks/latest/userguide/access-entries.html)
- [Kubernetes RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/)
- [S3 API-to-IAM permission mapping](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-with-s3-policy-actions.html)
- [RDS IAM database authentication policy](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.IAMDBAuth.IAMPolicy.html)