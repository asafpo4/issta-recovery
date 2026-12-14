# AWS runbook (M3: PR 11 and PR 12)

Run the blocks in order, one at a time. Stop at the first result that differs from "Expected".

## Rules

- The AWS account is **shared**. Region `us-east-1` only.
- Create and change only resources named `asaf-issta-*`. Two exceptions:
  - `asaf-ragflow-sg` and the RAGFlow instance: start and stop it, add one inbound rule (block 6), and change the SSH rule there (port 22) to "My IP" if your home address changed. Nothing else.
  - The SES identity is named by an email address. Tag it. **Never delete an identity that existed before this runbook.**
- This repo is public. Never write an account ID, IP address, key, token or email address into it.
- AWS error messages can contain the account ID. Remove it before you share an error.

## Where to run

| Label | Meaning |
|---|---|
| **Console** | AWS web console, region **N. Virginia** (top right) |
| **Laptop** | WSL Ubuntu terminal |
| **Instance** | SSH session on `asaf-issta-app` |
| **RAGFlow** | SSH session on the RAGFlow instance |

Paste one command block at a time, so that a prompt never swallows the next command.

### Set up each new laptop terminal

**Laptop** (replace `<your-profile>`):

```bash
export AWS_PROFILE=<your-profile>
```

```bash
export AWS_REGION=us-east-1 AWS_PAGER=""
```

## Source of the console steps

Blocks 1 and 4 follow `tutorials/aws_intro.md`, "Launch a virtual machine (EC2 instance)". Block 5 follows `tutorials/github_actions_cd.md`, "Give the instance a fixed address". Everything marked *(own)* is not in a tutorial.

## Differences from `docs/plan.md` and the tutorial

| Here | Source says | Why |
|---|---|---|
| The role may call Nova Pro only | `docs/plan.md`: "Bedrock (2 models)" | No code of ours calls Titan. Embeddings are RAGFlow's job, with RAGFlow's own credentials |
| 30 GiB disk | Tutorial: "set the root volume size to **15 GiB**" | `docs/plan.md`: gp3 30 GB (3 services and Postgres) |

---

## Block 0: preflight (changes nothing)

**Creates:** nothing. **Cost:** $0. **Undo:** nothing to undo. *(own)*

### 0.1 Who am I

**Laptop.** Expected: your own user name.

```bash
aws sts get-caller-identity --query Arn --output text | awk -F/ '{print $NF}'
```

### 0.2 May I create the EC2 resources

**Laptop.** `--dry-run` creates nothing. Expected for each: an error that says `DryRunOperation` ("would have succeeded"). `UnauthorizedOperation` means not allowed.

```bash
aws ec2 create-key-pair --key-name asaf-issta-key --dry-run
```

```bash
aws ec2 create-security-group --group-name asaf-issta-sg --description dry-run --dry-run
```

```bash
aws ec2 run-instances --image-id resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id --instance-type t3.medium --dry-run
```

```bash
aws ec2 allocate-address --dry-run
```

### 0.3 May I create the role, change the rules and use SES

**Laptop.** Expected: every line says `allowed`.

```bash
aws iam simulate-principal-policy --policy-source-arn "$(aws sts get-caller-identity --query Arn --output text)" --resource-arns "arn:aws:iam::$(aws sts get-caller-identity --query Account --output text):role/asaf-issta-ec2-role" --action-names iam:CreateRole iam:PutRolePolicy iam:PassRole --query 'EvaluationResults[].[EvalActionName,EvalDecision]' --output text
```

```bash
aws iam simulate-principal-policy --policy-source-arn "$(aws sts get-caller-identity --query Arn --output text)" --resource-arns "arn:aws:iam::$(aws sts get-caller-identity --query Account --output text):instance-profile/asaf-issta-ec2-role" --action-names iam:CreateInstanceProfile iam:AddRoleToInstanceProfile --query 'EvaluationResults[].[EvalActionName,EvalDecision]' --output text
```

```bash
aws iam simulate-principal-policy --policy-source-arn "$(aws sts get-caller-identity --query Arn --output text)" --action-names ec2:AuthorizeSecurityGroupIngress ec2:AssociateAddress ec2:StartInstances ec2:StopInstances ses:CreateEmailIdentity ses:TagResource --query 'EvaluationResults[].[EvalActionName,EvalDecision]' --output text
```

If the simulate call itself is denied, the IAM permissions stay unknown until block 3.

### 0.4 Are our names free

**Laptop.** Expected: the first three print nothing; the last fails with `NoSuchEntity`.

```bash
aws ec2 describe-key-pairs --filters 'Name=key-name,Values=asaf-issta-*' --query 'KeyPairs[].KeyName' --output text
```

```bash
aws ec2 describe-security-groups --filters 'Name=group-name,Values=asaf-issta-*' --query 'SecurityGroups[].GroupName' --output text
```

```bash
aws ec2 describe-instances --filters 'Name=tag:Name,Values=asaf-issta-*' --query 'Reservations[].Instances[].State.Name' --output text
```

```bash
aws iam get-role --role-name asaf-issta-ec2-role --query Role.RoleName --output text
```

### 0.5 The RAGFlow group

**Laptop.** Expected: exactly **one** instance, yours, `stopped`.

```bash
aws ec2 describe-instances --filters 'Name=instance.group-name,Values=asaf-ragflow-sg' --query 'Reservations[].Instances[].[Tags[?Key==`Name`]|[0].Value,State.Name,InstanceType,VpcId]' --output text
```

**Laptop.** Expected: the same VPC ID as in the line above.

```bash
aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[].VpcId' --output text
```

**Laptop.** Note the current rules, so you can compare after block 6. This shows your own IP: keep it out of the repo.

```bash
aws ec2 describe-security-group-rules --filters "Name=group-id,Values=$(aws ec2 describe-security-groups --filters Name=group-name,Values=asaf-ragflow-sg --query 'SecurityGroups[0].GroupId' --output text)" --query 'SecurityGroupRules[?!IsEgress].[FromPort,CidrIpv4,ReferencedGroupInfo.GroupId]' --output text
```

### If something is denied

Stop. Send the course staff the denied action name (and, for the role, the policy in block 3 with its placeholders). Never put your access keys on the instance instead of a role.

---

## Block 1: key pair `asaf-issta-key`

**Creates:** one SSH key pair. **Cost:** $0.

**Console**

1. Search **EC2** and open it.
2. Left menu, **Network & Security** → **Key Pairs**.
3. Button **Create key pair**.
4. **Name**: `asaf-issta-key`. **Key pair type**: **RSA**. **Private key file format**: **.pem**.
5. Button **Create key pair**. The browser downloads the file. This is the only chance to get it.

**Laptop** (replace `<windows-user>`):

```bash
mkdir -p ~/.ssh
```

```bash
cp -n /mnt/c/Users/<windows-user>/Downloads/asaf-issta-key.pem ~/.ssh/
```

```bash
chmod 400 ~/.ssh/asaf-issta-key.pem
```

Then delete the copy in Windows Downloads.

**Verify (laptop).** Expected: `asaf-issta-key`, then `400`.

```bash
aws ec2 describe-key-pairs --key-names asaf-issta-key --query 'KeyPairs[].KeyName' --output text
```

```bash
stat -c %a ~/.ssh/asaf-issta-key.pem
```

**Undo:** **Key Pairs** → select `asaf-issta-key` → **Actions** → **Delete**. Then `rm -f ~/.ssh/asaf-issta-key.pem`.

---

## Block 2: security group `asaf-issta-sg`

**Creates:** one firewall group. **Cost:** $0.

| Port | Source | Why |
|---|---|---|
| 22 | Anywhere | GitHub Actions has changing addresses and CD uses SSH. Login is by key only |
| 8000 | **My IP only** | The demo page has no `DEMO_KEY` yet (PR 13) |

> **Do not open 8000 to the world before `DEMO_KEY` exists.** The PR 15 Lambda needs port 8000: block 19 opens it to the world, and block 20.2 sets it back to **My IP**.

Ports 8001, 8002 and 5432 are never opened.

**Console** *(own: the tutorial creates the group inside the launch screen)*

1. EC2 → **Network & Security** → **Security Groups** → button **Create security group**.
2. **Security group name**: `asaf-issta-sg`. **Description**: `asaf issta app`. **VPC**: the default VPC.
3. **Inbound rules** → **Add rule**. **Type**: **SSH**. **Source**: **Anywhere-IPv4**.
4. **Add rule**. **Type**: **Custom TCP**. **Port range**: `8000`. **Source**: **My IP**.
5. Leave **Outbound rules** as they are.
6. Button **Create security group**.

**Verify (laptop).** Expected: exactly two lines: port 22 with the "anywhere" range, port 8000 with your IP and `/32`.

```bash
aws ec2 describe-security-groups --filters Name=group-name,Values=asaf-issta-sg --query 'SecurityGroups[].IpPermissions[].[FromPort,IpRanges[0].CidrIp]' --output text
```

**Undo:** **Security Groups** → select `asaf-issta-sg` → **Actions** → **Delete security groups**. First remove block 6's rule and terminate the instance, or AWS refuses.

### When your IP changes (port 8000 stops answering)

1. EC2 → **Security Groups** → `asaf-issta-sg` → tab **Inbound rules** → **Edit inbound rules**.
2. On the row with port `8000`: **Delete**.
3. **Add rule**: **Custom TCP**, `8000`, **My IP**. Button **Save rules**.

Run the verify command of this block again.

---

## Block 3: IAM role `asaf-issta-ec2-role`

**Creates:** one role, its instance profile (same name, made by the console) and one inline policy. **Cost:** $0.

| Allowed | Only on |
|---|---|
| SQS send, receive, delete, get URL, get attributes | `asaf-issta-jobs`, `asaf-issta-jobs-dlq` (created in PR 14) |
| `bedrock:InvokeModel` | Nova Pro |
| `ses:SendEmail` | Your verified address |
| `lambda:UpdateFunctionCode` | `asaf-issta-flight-watcher` (created in PR 15) |

### 3.1 Copy the policy to the clipboard

**Laptop.** Type the email address you will use for SES. It is not saved in any file.

```bash
read -rp 'SES email address: ' SES_ADDRESS
```

```bash
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
```

This fills in the account ID and copies the JSON to the Windows clipboard without printing it.

```bash
clip.exe <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "OurQueues",
      "Effect": "Allow",
      "Action": ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueUrl", "sqs:GetQueueAttributes"],
      "Resource": [
        "arn:aws:sqs:us-east-1:${ACCOUNT}:asaf-issta-jobs",
        "arn:aws:sqs:us-east-1:${ACCOUNT}:asaf-issta-jobs-dlq"
      ]
    },
    {
      "Sid": "NovaProOnly",
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": "arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-pro-v1:0"
    },
    {
      "Sid": "SendFromMyAddress",
      "Effect": "Allow",
      "Action": "ses:SendEmail",
      "Resource": "arn:aws:ses:us-east-1:${ACCOUNT}:identity/${SES_ADDRESS}"
    },
    {
      "Sid": "DeployTheWatcher",
      "Effect": "Allow",
      "Action": "lambda:UpdateFunctionCode",
      "Resource": "arn:aws:lambda:us-east-1:${ACCOUNT}:function:asaf-issta-flight-watcher"
    }
  ]
}
EOF
```

### 3.2 Create the role

**Console** *(own)*

1. Search **IAM** and open it. Left menu **Roles** → button **Create role**.
2. **Trusted entity type**: **AWS service**. **Use case**: **EC2**. Button **Next**.
3. **Add permissions**: select nothing. Button **Next**.
4. **Role name**: `asaf-issta-ec2-role`. Button **Create role**.
5. Open the role → tab **Permissions** → **Add permissions** → **Create inline policy**.
6. Choose **JSON**, delete the text in the editor, paste. Button **Next**.
7. **Policy name**: `asaf-issta-ec2-policy`. Button **Create policy**.

**Verify (laptop).** Expected: `asaf-issta-ec2-policy`.

```bash
aws iam list-role-policies --role-name asaf-issta-ec2-role --query PolicyNames --output text
```

Expected: nothing (no managed policy).

```bash
aws iam list-attached-role-policies --role-name asaf-issta-ec2-role --query 'AttachedPolicies[].PolicyName' --output text
```

Expected: the actions of the table above, and no others.

```bash
aws iam get-role-policy --role-name asaf-issta-ec2-role --policy-name asaf-issta-ec2-policy --query 'PolicyDocument.Statement[].Action' --output text
```

Expected: `asaf-issta-ec2-role`.

```bash
aws iam get-instance-profile --instance-profile-name asaf-issta-ec2-role --query 'InstanceProfile.Roles[].RoleName' --output text
```

**Undo:** detach the role from the instance first (EC2 → instance → **Actions** → **Security** → **Modify IAM role** → **No IAM Role**), then **IAM** → **Roles** → select `asaf-issta-ec2-role` → **Delete**.

---

## Block 4: EC2 instance `asaf-issta-app`

**Creates:** one t3.medium with a 30 GiB gp3 disk. **Cost:** about $0.042 per hour while running; the disk about $0.08 per day, also while stopped.

**Console**

1. EC2 → **Instances** → button **Launch instances**.
2. **Name**: `asaf-issta-app`.
3. **Application and OS Images**: **Quick Start** → **Ubuntu**. AMI: **Ubuntu Server 24.04 LTS**. **Architecture**: **64-bit (x86)**.
4. **Instance type**: `t3.medium`.
5. **Key pair name**: `asaf-issta-key`.
6. **Network settings** → button **Edit**. **VPC**: the default VPC. **Subnet**: no preference. **Auto-assign public IP**: **Enable**. **Firewall (security groups)**: **Select existing security group** → `asaf-issta-sg`.
7. **Configure storage**: `30` GiB, **gp3**.
8. Open **Advanced details**. **IAM instance profile**: `asaf-issta-ec2-role`. **Metadata accessible**: **Enabled**. **Metadata version**: **V2 only (token required)** *(own)*.
9. **Summary**: **Number of instances** `1`. Button **Launch instance**.
10. **View all instances**. Wait until **Instance state** is **Running** and **Status check** has passed.

**Verify (laptop).** Expected: `running`, `t3.medium`, `required`.

```bash
aws ec2 describe-instances --filters Name=tag:Name,Values=asaf-issta-app Name=instance-state-name,Values=running --query 'Reservations[].Instances[].[State.Name,InstanceType,MetadataOptions.HttpTokens]' --output text
```

Expected: `30`, `gp3`.

```bash
aws ec2 describe-volumes --filters "Name=attachment.instance-id,Values=$(aws ec2 describe-instances --filters Name=tag:Name,Values=asaf-issta-app Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].InstanceId' --output text)" --query 'Volumes[].[Size,VolumeType]' --output text
```

Connect. Answer `yes` to the fingerprint question.

```bash
ssh -i ~/.ssh/asaf-issta-key.pem ubuntu@"$(aws ec2 describe-instances --filters Name=tag:Name,Values=asaf-issta-app Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)"
```

**Instance.** The instance sees its role. Expected: `asaf-issta-ec2-role`. (The address is the fixed metadata address of every EC2 instance.)

```bash
TOKEN="$(curl -sS -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')"
```

```bash
curl -sS -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/iam/security-credentials/; echo
```

**Stop:** block 11. **Undo:** **Instances** → select `asaf-issta-app` → **Instance state** → **Terminate (delete) instance**. This deletes the disk and everything on it.

---

## Block 5: Elastic IP `asaf-issta-eip`

**Creates:** one fixed public address. **Cost:** about $0.005 per hour (~$0.12 per day), also while the instance is stopped.

**Console**

1. EC2 → **Network & Security** → **Elastic IPs** → button **Allocate Elastic IP address**.
2. Leave the defaults. Under **Tags** → **Add new tag**: **Key** `Name`, **Value** `asaf-issta-eip` *(own)*. Button **Allocate**.
3. Select the new address → **Actions** → **Associate Elastic IP address**.
4. **Resource type**: **Instance**. **Instance**: `asaf-issta-app`. Button **Associate**.

If AWS answers that the address limit was reached, stop: the limit is shared by the whole course. Do not release anyone's address.

**Verify (laptop).** Expected: `asaf-issta-eip` and an instance ID.

```bash
aws ec2 describe-addresses --filters Name=tag:Name,Values=asaf-issta-eip --query 'Addresses[].[Tags[?Key==`Name`]|[0].Value,InstanceId]' --output text
```

SSH on the fixed address (your old session closes when the address changes). Expected: a shell on the instance.

```bash
ssh -i ~/.ssh/asaf-issta-key.pem ubuntu@"$(aws ec2 describe-addresses --filters Name=tag:Name,Values=asaf-issta-eip --query 'Addresses[0].PublicIp' --output text)"
```

**Undo:** **Elastic IPs** → select it → **Actions** → **Disassociate Elastic IP address**, then **Actions** → **Release Elastic IP addresses**.

---

## Block 6: start RAGFlow and add one rule

**Creates:** one inbound rule on `asaf-ragflow-sg`. **Cost:** the rule $0; the t3.xlarge about $0.17 per hour while running.

> The RAGFlow instance was last stopped on 07-12-2026: start it again **by 22-12-2026**, or the course may terminate it. Each stop starts a new 15 days.
>
> It holds other files of yours. Change nothing else on it. **Never** run the tutorial's `docker compose down -v`: it deletes the data.

### 6.1 Start it

**Console:** EC2 → **Instances** → select the RAGFlow instance → **Instance state** → **Start instance**. Wait for **Running** and a passed status check.

### 6.2 Confirm the API port

Connect to its **new** public address (it changes on each start; copy it from the console), with the key you already use for that machine.

**RAGFlow.** Wait two minutes after the start. Expected: the RAGFlow containers are up, and one shows `9380->9380`. Add `sudo` if Docker asks for it.

```bash
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
```

If the port is not 9380, stop. If no containers run:

```bash
cd ~/ragflow/docker
```

```bash
docker compose -f docker-compose.yml up -d
```

If `es01` keeps restarting (`tutorials/ragflow_intro.md`, Troubleshooting):

```bash
sudo sysctl -w vm.max_map_count=262144
```

**Web UI:** `asaf-ragflow-sg` has no inbound rule for the web UI. It has only SSH (port 22) from one home address. The web UI is expected to be reached through an SSH tunnel (not tested yet; to be confirmed in PR 16).

**When your home address changes:** EC2 → **Security Groups** → `asaf-ragflow-sg` → **Edit inbound rules** → on the SSH row (port 22), set **Source** to **My IP** → **Save rules**. Change no other row. If SSH to this machine is blocked too, stop and decide first.

### 6.3 Add the rule

**Console** *(own)*

1. EC2 → **Security Groups** → `asaf-ragflow-sg` → tab **Inbound rules** → **Edit inbound rules**.
2. **Add rule**. **Type**: **Custom TCP**. **Port range**: `9380`. **Source**: **Custom**, type `asaf-issta-sg` and choose the group from the list. **Description**: `asaf-issta app`.
3. Do not touch the other rows. Button **Save rules**.

**Verify (laptop).** Expected: exactly one line, `9380` and `None` (the source is a group, not an address range).

```bash
aws ec2 describe-security-group-rules --filters "Name=group-id,Values=$(aws ec2 describe-security-groups --filters Name=group-name,Values=asaf-ragflow-sg --query 'SecurityGroups[0].GroupId' --output text)" --query "SecurityGroupRules[?ReferencedGroupInfo.GroupId=='$(aws ec2 describe-security-groups --filters Name=group-name,Values=asaf-issta-sg --query 'SecurityGroups[0].GroupId' --output text)'].[FromPort,CidrIpv4]" --output text
```

**Undo:** **Edit inbound rules** → **Delete** on the `asaf-issta app` row only → **Save rules**. **Stop:** block 11.

---

## Block 7: data.gov.il from the instance

**Creates:** nothing. **Cost:** $0. **Undo:** nothing. *(own)*

**Instance.** The same query the flight watcher sends. Expected: `HTTP 200`.

```bash
curl -sS --max-time 20 -A flight-watcher/1.0 -G https://data.gov.il/api/3/action/datastore_search --data-urlencode resource_id=e83f763b-b7d7-479e-b172-ae981ddc6de5 --data-urlencode 'filters={"CHOPER":"6H"}' --data-urlencode limit=1 -o /tmp/feed.json -w 'HTTP %{http_code}\n'
```

Expected: `True 1`.

```bash
python3 -c 'import json; a=json.load(open("/tmp/feed.json")); print(a["success"], len(a["result"]["records"]))'
```

If it is blocked: the demo uses the airline simulator, and the spec must say so. Success here does not prove it works from Lambda; PR 15 checks again.

---

## Block 8: RAGFlow over the private network

**Creates:** one API key in your RAGFlow account (optional). **Cost:** $0 (RAGFlow is already running). **Undo:** delete that key in the RAGFlow UI. *(own)*

**Laptop.** The private address of RAGFlow. Do not write it into the repo.

```bash
aws ec2 describe-instances --filters 'Name=instance.group-name,Values=asaf-ragflow-sg' --query 'Reservations[].Instances[].PrivateIpAddress' --output text
```

**Instance.**

```bash
read -rp 'RAGFlow private address: ' RAGFLOW_IP
```

Without a key. Expected: a JSON answer that refuses for lack of authorization. This proves the network path. A timeout means the rule or the containers are wrong.

```bash
curl -sS --max-time 10 "http://$RAGFLOW_IP:9380/api/v1/datasets"; echo
```

With a key. In the RAGFlow web UI: your avatar → **API** → create a new key. Then, on the **instance**, paste it at the hidden prompt (nothing appears while you paste):

```bash
read -rsp 'RAGFlow API key: ' RAGFLOW_KEY; echo
```

Expected: `0` and a number of datasets. `0` means success.

```bash
printf 'Authorization: Bearer %s\n' "$RAGFLOW_KEY" | curl -sS --max-time 10 -H @- "http://$RAGFLOW_IP:9380/api/v1/datasets" | python3 -c 'import json,sys; a=json.load(sys.stdin); print(a["code"], len(a.get("data") or []))'
```

```bash
unset RAGFLOW_KEY
```

If the UI is unreachable, the check without a key is enough for PR 11.

---

## Block 9: the role's Bedrock and SQS permissions

**Creates:** the AWS CLI on the instance. **Cost:** under 1 cent (one tiny model call). *(own)*

### 9.1 Install the AWS CLI

**Instance.**

```bash
sudo apt update
```

```bash
sudo apt install -y unzip
```

```bash
curl -sS https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip -o /tmp/awscliv2.zip
```

```bash
unzip -q /tmp/awscliv2.zip -d /tmp
```

```bash
sudo /tmp/aws/install
```

Expected: `aws-cli/2.…`

```bash
aws --version
```

### 9.2 Bedrock

**Instance.** Expected: a short reply such as `OK`.

```bash
aws bedrock-runtime converse --region us-east-1 --model-id amazon.nova-pro-v1:0 --messages '[{"role":"user","content":[{"text":"Reply with OK"}]}]' --inference-config maxTokens=5 --query 'output.message.content[0].text' --output text
```

### 9.3 SQS

The queues do not exist until PR 14, so this only partly proves the permission. The full test is in PR 14.

**Instance.** Expected: an error that the queue **does not exist** (`NonExistentQueue`). `AccessDenied` means the policy is wrong.

```bash
aws sqs get-queue-url --region us-east-1 --queue-name asaf-issta-jobs
```

```bash
aws sqs get-queue-url --region us-east-1 --queue-name asaf-issta-jobs-dlq
```

A name outside the policy. Expected: `AccessDenied`. If it also says "does not exist", SQS does not tell the two cases apart: note it and rely on PR 14.

```bash
aws sqs get-queue-url --region us-east-1 --queue-name asaf-issta-not-allowed
```

**Laptop.** Ask IAM whether the role may send to each queue. Expected: `allowed` for the first queue, then `implicitDeny` for the other. This needs no queue to exist.

```bash
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
for Q in asaf-issta-jobs asaf-issta-not-allowed; do
  aws iam simulate-principal-policy --policy-source-arn "arn:aws:iam::${ACCOUNT}:role/asaf-issta-ec2-role" --action-names sqs:SendMessage --resource-arns "arn:aws:sqs:us-east-1:${ACCOUNT}:$Q" --query 'EvaluationResults[0].EvalDecision' --output text
done
```

**Undo:** `sudo rm -rf /usr/local/aws-cli /usr/local/bin/aws /usr/local/bin/aws_completer` (not needed; CD uses the CLI).

---

## Block 10: SES identity

**Creates:** one verified email identity, tagged `asaf-issta-ses`, unless it already exists. **Cost:** $0. SES is in sandbox mode: it sends only to verified addresses. *(own)*

**Laptop.** The **same** address as in block 3.

```bash
read -rp 'SES email address: ' SES_ADDRESS
```

Look first.

```bash
aws sesv2 get-email-identity --email-identity "$SES_ADDRESS" --query VerificationStatus --output text
```

| Answer | Do |
|---|---|
| `SUCCESS` | It existed before. Create nothing, tag nothing, **never delete it**. Go to the send test |
| `NotFoundException` | Create it with the next command |
| Anything else | It existed before but is not verified. Stop |

Only after `NotFoundException`:

```bash
aws sesv2 create-email-identity --email-identity "$SES_ADDRESS" --tags Key=Name,Value=asaf-issta-ses
```

Open the mail from AWS and click the link.

**Verify (laptop).** Expected: `SUCCESS`.

```bash
aws sesv2 get-email-identity --email-identity "$SES_ADDRESS" --query VerificationStatus --output text
```

**Instance.** Send one mail to yourself, using the role.

```bash
read -rp 'SES email address: ' SES_ADDRESS
```

Expected: a `MessageId`, and the mail arrives (look in spam too).

```bash
aws sesv2 send-email --region us-east-1 --from-email-address "$SES_ADDRESS" --destination "ToAddresses=$SES_ADDRESS" --content '{"Simple":{"Subject":{"Data":"asaf-issta test"},"Body":{"Text":{"Data":"Sent from the instance role."}}}}'
```

**Undo (laptop), only if this block created the identity:**

```bash
aws sesv2 delete-email-identity --email-identity "$SES_ADDRESS"
```

---

## Block 11: end of a work session

**Creates:** nothing. Stops the hourly charges. Still billed while stopped: the Elastic IP and both disks. *(own)*

First, if the watcher's rule is enabled: switch it off and set port 8000 back to **My IP** (block 20.2).

**Laptop.** Stop our instance. Expected: `stopping`.

```bash
aws ec2 stop-instances --instance-ids "$(aws ec2 describe-instances --filters Name=tag:Name,Values=asaf-issta-app Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].InstanceId' --output text)" --query 'StoppingInstances[].CurrentState.Name' --output text
```

Stop RAGFlow. Expected: `stopping`.

```bash
aws ec2 stop-instances --instance-ids "$(aws ec2 describe-instances --filters Name=instance.group-name,Values=asaf-ragflow-sg Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].InstanceId' --output text)" --query 'StoppingInstances[].CurrentState.Name' --output text
```

**Verify.** Wait a minute. Expected: `stopped` twice.

```bash
aws ec2 describe-instances --filters Name=tag:Name,Values=asaf-issta-app --query 'Reservations[].Instances[].State.Name' --output text
```

```bash
aws ec2 describe-instances --filters Name=instance.group-name,Values=asaf-ragflow-sg --query 'Reservations[].Instances[].State.Name' --output text
```

**Undo (next session):** **Console** → **Instances** → select both → **Instance state** → **Start instance**.

Both instances must be started again within **15 days** of a stop.

---

## Block 12: the two SQS queues (PR 13, before the first deploy)

**Creates:** two standard SQS queues. **Cost:** about $0 (a few requests a day). *(own)*

Run this in the next work session, before the first deploy (step 13.5). The queues do not need the instance to be running.

The code never creates these queues on AWS: it only looks them up by name. The dead-letter queue is set up here, by hand, and the code never changes it.

**Console** *(own)*

1. Search **Simple Queue Service** (SQS) and open it. Check that the region is **N. Virginia**.
2. Button **Create queue**.
3. **Type**: **Standard**. **Name**: `asaf-issta-jobs-dlq`.
4. **Message retention period**: `14` days. Leave the other settings as they are.
5. Button **Create queue**.
6. Button **Create queue** again. **Type**: **Standard**. **Name**: `asaf-issta-jobs`.
7. Section **Dead-letter queue**: **Enabled**. **Choose queue**: `asaf-issta-jobs-dlq`. **Maximum receives**: `3`.
8. Leave the other settings as they are. Button **Create queue**.

The visibility timeout is not set here: each receive asks for its own (150 seconds, see `services/agent-service/app/queue.py`).

**Verify (laptop).** Expected: one line for each queue. The URL is thrown away, because it holds the account ID.

```bash
for Q in asaf-issta-jobs asaf-issta-jobs-dlq; do aws sqs get-queue-url --queue-name "$Q" >/dev/null && echo "$Q exists"; done
```

Next, the redrive policy of the jobs queue. Expected: `3 asaf-issta-jobs-dlq`. The script prints only the count and the queue name, never the ARN (it holds the account ID).

```bash
aws sqs get-queue-attributes --queue-url "$(aws sqs get-queue-url --queue-name asaf-issta-jobs --query QueueUrl --output text)" --attribute-names RedrivePolicy --query Attributes.RedrivePolicy --output text | python3 -c 'import json,sys; p=json.load(sys.stdin); print(p["maxReceiveCount"], p["deadLetterTargetArn"].rsplit(":", 1)[-1])'
```

Last, the retention of the dead-letter queue. Expected: `1209600` (14 days in seconds).

```bash
aws sqs get-queue-attributes --queue-url "$(aws sqs get-queue-url --queue-name asaf-issta-jobs-dlq --query QueueUrl --output text)" --attribute-names MessageRetentionPeriod --query Attributes.MessageRetentionPeriod --output text
```

**Undo:** delete the jobs queue first, because it points at the dead-letter queue. **Console** → **Queues** → select `asaf-issta-jobs` → **Delete** → type `delete` → **Delete**. Then select `asaf-issta-jobs-dlq` → **Delete** → type `delete` → **Delete**. A deleted name can be used again only after about 60 seconds.

---

## Block 13: the GitHub secrets (PR 13, before the first deploy)

**Creates:** nothing in AWS. GitHub keeps the values in the repository settings. **Cost:** $0. *(own)*

The repository and its Actions logs are **public**. A value goes only into GitHub's secret box, or from your clipboard into it. Never write a value into a file, a commit, a chat or a terminal command.

Names must match **exactly**: `deploy/write_env.sh` and `deploy/deploy.sh` read them by these names.

**Where:** GitHub → the repository → **Settings** → **Secrets and variables** → **Actions** → button **New repository secret** → **Name**, **Secret**, button **Add secret**.

### The secrets that `write_env.sh` reads

| Name | What the value is | Where you get it |
|---|---|---|
| `EC2_HOST` | The domain name `issta.oz-ai.click`, not the Elastic IP. The name only: no `http://`, no port. The deploy builds the links in the emails from it (`PUBLIC_BASE_URL=http://$EC2_HOST:8000`) | The domain name of the project. Block 5 still gives the Elastic IP of `asaf-issta-eip`, the address the name points to |
| `POSTGRES_PASSWORD` | A random key (see below) | Generate it |
| `WEBHOOK_KEY` | A random key (see below) | Generate it. The Lambda (PR 15) needs the same value |
| `INTERNAL_KEY` | A random key (see below) | Generate it |
| `DEMO_KEY` | A random key (see below) | Generate it. **Save it privately too** (see below) |
| `SES_VERIFIED_TO` | Your verified SES address | The address of blocks 3 and 10 |
| `LANGFUSE_PUBLIC_KEY` | The public key of your Langfuse project | Langfuse, your project → **Settings** → **API Keys** → **Create new API keys** → copy the public key |
| `LANGFUSE_SECRET_KEY` | The secret key of the same pair | The same screen. Langfuse shows it only once: copy it then |
| `LANGFUSE_HOST` | The Langfuse address, `https://us.cloud.langfuse.com` for the US cloud | The same screen. It must start with `https://` and have no path |

Notes:
- The three Langfuse values are optional for the scripts, but **set all three or none**. A partial set stops the deploy.
- `SES_VERIFIED_TO` is optional too. Set it now, so the seeded bookings get your real address (decision 4 in the plan).
- A value with a line break at its end is refused by `write_env.sh` (it names the secret, never the value). Delete any line break in the box before you save.

### The secret that only the workflow reads (step 13.5)

| Name | What the value is | Where you get it |
|---|---|---|
| `EC2_SSH_KEY` | The **whole** key file `asaf-issta-key.pem`, with its `-----BEGIN` and `-----END` lines | Laptop: `clip.exe < ~/.ssh/asaf-issta-key.pem` copies it to the Windows clipboard. Paste it, then clear the clipboard (see below) |

### Generate a random key and copy it to the clipboard

Each key is a **different** value. Run this once for each of `POSTGRES_PASSWORD`, `WEBHOOK_KEY`, `INTERNAL_KEY` and `DEMO_KEY`.

**Laptop.** Expected: nothing is printed. The key is only in the Windows clipboard.

```bash
printf '%s' "$(openssl rand -hex 32)" | clip.exe
```

What it does: `openssl rand -hex 32` makes 64 hex characters and a line break. `$(...)` removes the trailing line break, and `printf '%s'` adds none. `clip.exe` copies the rest to the Windows clipboard.

Then: click the box **Secret** in GitHub, press **Ctrl+V**, check that the cursor is not on a new line, and click **Add secret**.

I have not tested whether `clip.exe` adds a line break by itself. If the pasted value ends with one, `write_env.sh` will refuse it: delete it in the box.

**Clear the clipboard** after the paste (nothing is printed):

```bash
printf '' | clip.exe
```

### Save the demo key privately

GitHub **cannot show a secret again** after you save it. Before you paste `DEMO_KEY`, save its value in your password manager (or another private place outside this repository).

- Do the same for `WEBHOOK_KEY`: the Lambda in PR 15 needs the same value.
- Never save a key in the repository folder, in a chat, or in a commit.
- The demo login is: **any** user name, and the password is `DEMO_KEY` (Basic auth, see `services/trips-service/app/demo.py`).
- If you lose a key: make a new one, save it as the secret (it replaces the old value), and run the deploy again.
- `POSTGRES_PASSWORD` is used only when the database is first created. Do not change it later without a plan: the existing database keeps the old password.

---

## Block 14: read-only AWS access for Claude Code (own, PR 14)

**Purpose:** Claude Code reads AWS through the MCP proxy (`.mcp.json`, server `aws`). It uses a local profile `asaf-issta-mcp` that assumes the read-only role `asaf-issta-mcp-readonly`. The role has one inline policy, `asaf-issta-mcp-policy`, which is narrow: it reads our two queues, the watcher's logs and the instance list, and nothing else. **Cost:** $0.

**Why no `--read-only` flag:** the proxy's `--read-only` flag hides the API tool that the proxy needs, so the limit is in the role instead.

### 14.1 Create the role (only if it is missing)

**Console** → **IAM** → **Roles** → **Create role** → **Custom trust policy**. Trust only your own IAM user (replace `<your-user-arn>`, found under **IAM** → **Users**). Name the role `asaf-issta-mcp-readonly`. Do not attach any managed policy.

**Expected:** the role exists with no permissions yet.

### 14.2 Add the inline policy

**Console** → **IAM** → **Roles** → `asaf-issta-mcp-readonly` → **Add permissions** → **Create inline policy** → **JSON**. Paste the policy below, replacing `<ACCOUNT>` with your account ID (from **IAM** → **Dashboard**). Name it `asaf-issta-mcp-policy`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "SeeInstances", "Effect": "Allow", "Action": ["ec2:DescribeInstances", "ec2:DescribeInstanceStatus"], "Resource": "*"},
    {"Sid": "SeeOurQueues", "Effect": "Allow", "Action": ["sqs:GetQueueUrl", "sqs:GetQueueAttributes"], "Resource": ["arn:aws:sqs:us-east-1:<ACCOUNT>:asaf-issta-jobs", "arn:aws:sqs:us-east-1:<ACCOUNT>:asaf-issta-jobs-dlq"]},
    {"Sid": "ReadWatcherLogs", "Effect": "Allow", "Action": ["logs:DescribeLogStreams", "logs:GetLogEvents", "logs:FilterLogEvents"], "Resource": "arn:aws:logs:us-east-1:<ACCOUNT>:log-group:/aws/lambda/asaf-issta-flight-watcher:*"}
  ]
}
```

**Expected:** the role lists one inline policy. The role has no other policy.

### 14.3 Add the local profile

**Laptop**, in `~/.aws/config` (edit it with your editor, not with a command that prints it). Replace `<your-profile>` with the profile you already use and `<ACCOUNT>` with your account ID:

```ini
[profile asaf-issta-mcp]
role_arn = arn:aws:iam::<ACCOUNT>:role/asaf-issta-mcp-readonly
source_profile = <your-profile>
region = us-east-1
```

### 14.4 Check the profile

**Laptop**. Prints `role ok` only if the profile assumes the role. It prints no account ID:

```bash
aws sts get-caller-identity --profile asaf-issta-mcp --query Arn --output text | grep -q 'asaf-issta-mcp-readonly' && echo "role ok"
```

**Expected:** `role ok`. Anything else: check the trust policy and `source_profile`.

### 14.5 Check the policy without changing anything

**Laptop**, default profile. `simulate-principal-policy` only asks AWS what the role may do. It changes nothing. The account ID stays in a shell variable and is not printed:

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
ROLE="arn:aws:iam::$ACCOUNT:role/asaf-issta-mcp-readonly"
JOBS="arn:aws:sqs:us-east-1:$ACCOUNT:asaf-issta-jobs"
sim() { echo "$1: $(aws iam simulate-principal-policy --policy-source-arn "$ROLE" --action-names "$1" --resource-arns "$2" --query 'EvaluationResults[0].EvalDecision' --output text)"; }
sim sqs:GetQueueAttributes "$JOBS"
sim sqs:SendMessage "$JOBS"
sim ec2:TerminateInstances '*'
```

**Expected:**
- `sqs:GetQueueAttributes: allowed`
- `sqs:SendMessage: implicitDeny`
- `ec2:TerminateInstances: implicitDeny`

Anything else: stop. Do not change the policy by guessing.

### 14.6 Use it

Claude Code reads `.mcp.json` when it starts. The `aws` server uses `AWS_REGION=us-east-1` and this profile, and it needs `uvx` installed. The `github` server needs `gh` installed and logged in (`gh auth login`), because it sends the output of `gh auth token`.

**Undo:** in **IAM** → **Roles** → `asaf-issta-mcp-readonly`, delete the inline policy `asaf-issta-mcp-policy` first, then delete the role. Delete the `[profile asaf-issta-mcp]` block from `~/.aws/config`.

---

## Block 15: the email demo (own, PR 14)

**Needs:** the instance running and the deploy of PR 14 done, with the `SES_VERIFIED_TO` secret set. **Cost:** cents. Email goes only to your verified address; every other traveler's notification is stored only.

1. **Browser**: open `http://<elastic-ip>:8000/demo` (any user name, password `DEMO_KEY`).
2. Cancel **any seeded flight** in the list, but **not 9001** (the hotel scenario, whose bookings do not have your address). The seed gives your address to one booking of every other flight.
3. Check your inbox **and the spam folder** for "Issta: update about your trip". After you choose on the offer page, a second email confirms the choice.
4. **Instance**:

```bash
sudo journalctl -u asaf-issta-trips --since "10 min ago" | grep "email of notification"
```

**Expected:** `INFO app.email: email of notification <number>: SENT`. `RETRY` or `FAILED` come with the error class only.

**To repeat:** cancel another flight. Nothing needs a reset.

The offer link opens only from the IP address that the security group allows on port 8000 (block 2, "When your IP changes").

### Fallbacks (only if no email arrives)

**Instance**, open the database:

```bash
cd /home/ubuntu/issta && sudo docker compose -f deploy/compose.yaml --env-file .env exec postgres psql -U issta -d issta
```

What happened to the last notifications:

```sql
SELECT notification_id, status, attempts, updated_at FROM trips.email_delivery ORDER BY notification_id DESC LIMIT 10;
```

`SKIPPED` = not your booking (or email is off). `SENDING` = the service stopped during a send; it is not sent again.

If the flight you cancelled gave only `SKIPPED`, find a flight that has your address. The prompt keeps the address out of the shell history:

```sql
\prompt 'Your SES address: ' a
SELECT f.flight_number, f.scheduled_time, b.id AS booking
FROM trips.booking b
JOIN trips.segment s ON s.booking_id = b.id AND s.leg = 'outbound' AND s.status = 'confirmed'
JOIN trips.flight f ON f.id = s.flight_id
WHERE lower(b.traveler_email) = lower(:'a') AND b.status = 'ACTIVE' AND f.scheduled_time > now()
  AND NOT EXISTS (SELECT 1 FROM trips.disruption d WHERE d.flight_id = f.id)
ORDER BY f.scheduled_time LIMIT 10;
```

Type `\q` to leave.

## Block 16: the dead-letter queue test (own, PR 14)

**Purpose:** see on real SQS that a job that always fails lands in `asaf-issta-jobs-dlq` after 3 receives. **Needs:** the instance running (agent-service is the receiver). **Cost:** $0.

1. **Console** → **SQS** → **Queues**: `asaf-issta-jobs` and `asaf-issta-jobs-dlq` both show **0** messages available and **0** in flight. If not, stop.
2. Open `asaf-issta-jobs` → **Send and receive messages** → body `asaf-issta dlq test` (not a valid job) → **Send message**.
3. **Do not press "Poll for messages" on this queue**: each poll counts as a receive.
4. Wait about **8 minutes** (3 receives, 150 seconds apart).
5. **Instance**:

```bash
sudo journalctl -u asaf-issta-agent --since "15 min ago" | grep "invalid job"
```

**Expected:** three lines, with `receive 1`, `receive 2` and `receive 3`.

6. **Console** → **Queues** (refresh): `asaf-issta-jobs-dlq` shows **1** message, `asaf-issta-jobs` shows **0**.

**Clean up:** open `asaf-issta-jobs-dlq` → **Send and receive messages** → **Poll for messages** → open the message and check that its body is `asaf-issta dlq test` → select **only** it → **Delete**. **Never use Purge**: it would also delete real failed jobs.

---

## Block 17: IAM role `asaf-issta-lambda-role` (PR 15)

**Creates:** one role that may only write logs. **Cost:** $0. *(own)*

Blocks 17 to 21 use the AWS web console in **N. Virginia**. Button names in the console can differ a little. If you cannot find one, stop.

**Console**

1. **IAM** → **Roles** → **Create role**. → The "Select trusted entity" page opens.
2. **AWS service**, use case **Lambda** → **Next**. → The permissions list opens.
3. Search `AWSLambdaBasicExecutionRole`, tick it → **Next**. → The name page opens.
4. **Role name**: `asaf-issta-lambda-role` → **Create role**. → A green "Role created" message.

**Verify (laptop).** Expected: `AWSLambdaBasicExecutionRole` only.

```bash
aws iam list-attached-role-policies --role-name asaf-issta-lambda-role --query 'AttachedPolicies[].PolicyName' --output text
```

**Undo:** delete the function first (block 18), then **IAM** → **Roles** → `asaf-issta-lambda-role` → **Delete**.

---

## Block 18: the function and the feed check (PR 15)

**Creates:** the function `asaf-issta-flight-watcher` and, at its first run, a log group. **Cost:** cents. **Needs:** block 17. Port 8000 stays at **My IP**. The instance may be stopped. *(own)*

Do this **before** PR 15 is merged: the deploy updates this function and fails if it is missing.

### 18.1 Create it

1. **Laptop**, in the repository folder: copy the code. → Nothing is printed.

```bash
clip.exe < lambdas/flight-watcher/handler.py
```

2. **Console** → **Lambda** → **Create function** → **Author from scratch**. → The form opens.
3. **Function name**: `asaf-issta-flight-watcher`. **Runtime**: **Python 3.12**. → Both are filled in.
4. Open **Change default execution role** → **Use an existing role** → `asaf-issta-lambda-role`. → The role is selected.
5. **Create function**. → The function page opens.

### 18.2 The code

1. Tab **Code**: in the file list, right-click `lambda_function.py` → **Rename** → `handler.py`. → The list shows `handler.py`.
2. Open `handler.py`, select all, paste. → The first line starts with `"""The flight watcher`.
3. **Deploy**. → "Successfully updated the function".
4. Same tab, **Runtime settings** → **Edit** → **Handler**: `handler.lambda_handler` → **Save**. → The new handler is shown.

### 18.3 The settings

1. **Configuration** → **General configuration** → **Edit**. **Memory**: `128` MB. **Timeout**: `1` min `0` sec → **Save**. → Timeout shows 1 min.
2. **Configuration** → **Environment variables** → **Edit** → **Add environment variable**. → An empty row.
3. **Key** `TRIPS_URL`, **Value** `http://<elastic-ip>:8000` (the address of `asaf-issta-eip`, no slash at the end). → The row is filled in.
4. **Add environment variable**. **Key** `WEBHOOK_KEY`. **Value**: type or paste the key you saved in block 13, with no space or line break → **Save**. → Two variables are listed.
5. **Configuration** → **Asynchronous invocation** → **Edit** → **Retry attempts**: `0` → **Save**. → Retry attempts shows 0.

The console shows the key to anyone in the shared account who may read the function. Change the key after the review (block 13: a new `WEBHOOK_KEY` secret, deploy, then this variable). Clear your clipboard if you pasted it (`printf '' | clip.exe`).

### 18.4 Can Lambda reach data.gov.il?

The watcher reads the feed **first** and posts second. Port 8000 is closed to Lambda now, so a post that fails proves the feed was read.

1. Tab **Test** → **Create new event**, name `check`, event JSON `{}` → **Save**. → The event is saved.
2. **Test**. Wait up to 30 seconds. → "Executing function: succeeded".
3. Open **Details**. → The response is:

```json
{"status": "error", "message": "trips-service is not reachable"}
```

| Message | Meaning |
|---|---|
| `trips-service is not reachable` | **Pass**: the feed was read |
| `the feed could not be reached`, `the feed answered status …` | Try again in an hour. Still failing: stop. The demo then uses the airline simulator, no schedule is made, and the spec must say so |
| `TRIPS_URL is not set`, `WEBHOOK_KEY is not set` | Fix 18.3 |
| "Task timed out" | Fix the timeout in 18.3 |

### 18.5 Keep the logs short

1. **CloudWatch** → **Log groups** → `/aws/lambda/asaf-issta-flight-watcher`. → The group exists.
2. **Actions** → **Edit retention setting(s)** → **1 week** → **Save**. → Retention shows 1 week.

**Verify (laptop).** Expected: `python3.12`, `handler.lambda_handler`, `60`, `128`. The query leaves out the variables, so no key is printed.

```bash
aws lambda get-function-configuration --function-name asaf-issta-flight-watcher --query '[Runtime,Handler,Timeout,MemorySize]' --output text
```

**Never** run that command without `--query`: it prints the key.

**Undo:** **Lambda** → select the function → **Actions** → **Delete**. Then delete its log group in CloudWatch. After PR 15 is merged, a missing function makes every deploy fail.

---

## Block 19: open port 8000 and run the watcher end to end (PR 15)

**Creates:** nothing; changes one inbound rule. **Cost:** cents (Bedrock, only if the feed has a disruption on a booked flight). **Needs:** PR 15 merged, its deploy green, the instance running. *(own)*

> From here the internet can reach `trips-service`. What protects it: the webhook and internal keys, the offer tokens and `DEMO_KEY`. There is no HTTPS.

**The first run handles everything already in the feed**: it can open cases, call Bedrock and email you.

1. **Browser**, private window: `http://<elastic-ip>:8000/demo` → **Cancel** the password box. → "Password needed". Anything else: stop, do not open the port.
2. **EC2** → **Security Groups** → `asaf-issta-sg` → **Inbound rules** → **Edit inbound rules**. → The rules are editable.
3. On the `8000` row: **Delete**. **Add rule**: **Custom TCP**, `8000`, **Anywhere-IPv4** → **Save rules**. → The `8000` row shows `0.0.0.0/0`.
4. **Lambda** → the function → tab **Code**. → `handler.py` has the line `logger.setLevel(logging.INFO)` (the deploy put it there).
5. Tab **Test** → event `check` → **Test**. → The response has `"status": "ok"` and the counts.
6. Tab **Monitor** → **View CloudWatch logs** → the newest stream. → A line `[INFO] ... flight-watcher: {'rows': ...`.

| Response | Meaning |
|---|---|
| `trips-service is not reachable` | Instance stopped, wrong `TRIPS_URL`, or step 3 not saved |
| `trips-service answered status 401` | `WEBHOOK_KEY` differs from the one on the instance |
| `trips-service answered status 502` | Look at `sudo journalctl -u asaf-issta-trips` on the instance |

**Undo:** **Edit inbound rules** → delete the `8000` row → **Add rule**: **Custom TCP**, `8000`, **My IP** → **Save rules**.

---

## Block 20: the schedule, off and on (PR 15)

**Creates:** one EventBridge rule, `asaf-issta-every-15m`. **Cost:** about $0. **Needs:** block 19 passed. *(own)*

While the rule is enabled and the instance runs, a **real** disruption on a booked flight creates cases, Bedrock calls and email by itself. With the instance stopped, each run logs one error and does nothing.

### 20.1 Create it

1. **Lambda** → the function → **Add trigger**. → The trigger form opens.
2. Source **EventBridge (CloudWatch Events)** → **Create a new rule**. → The rule fields appear.
3. **Rule name**: `asaf-issta-every-15m`. **Rule type**: **Schedule expression**: `rate(15 minutes)` → **Add**. → The trigger is shown on the function page.
4. Wait 30 minutes. **Monitor** → **View CloudWatch logs**. → Two new runs, each with a `flight-watcher:` line.

**Verify (laptop).** Expected: `ENABLED`, `rate(15 minutes)`.

```bash
aws events describe-rule --name asaf-issta-every-15m --query '[State,ScheduleExpression]' --output text
```

### 20.2 Switch it off

1. **Amazon EventBridge** → **Rules** (event bus `default`) → select `asaf-issta-every-15m`. → The rule is selected.
2. **Disable** → confirm. → State **Disabled**.
3. Set port 8000 back to **My IP** (block 19, Undo). → The `8000` row shows your address with `/32`.

Disabling does not stop jobs that are already in the queue.

### 20.3 Switch it on again

1. Start the instance. → **Running**, status check passed.
2. Set port 8000 to **Anywhere-IPv4** (block 19, steps 2 and 3). → The row shows `0.0.0.0/0`.
3. **EventBridge** → **Rules** → `asaf-issta-every-15m` → **Enable**. → State **Enabled**.

**Undo:** disable it, then select it → **Delete**.

---

## Block 21: the watcher demo, a replay (PR 15)

**Purpose:** show a cancellation arriving through the feed path without waiting for a real one. It runs the watcher's code **on the instance, not in Lambda**: say so in the demo. Show the scheduled runs in CloudWatch next to it. **Needs:** PR 15 deployed, the instance running. Port 8000 may stay at **My IP**. **Cost:** cents. *(own)*

1. **Browser**: `http://<elastic-ip>:8000/demo`. Pick a flight that has no case yet, **not 9001**. Note its number and departure time. → For example a number and `2026-12-15 10:00`.
2. **Instance**: go to the watcher folder. → No output.

```bash
cd /home/ubuntu/issta/lambdas/flight-watcher
```

3. Write the one-row feed file. Replace `NUMBER` and the date and time with the ones from step 1; `D` means it leaves Ben Gurion. → One line that names the file.

```bash
python3 make_replay.py NUMBER D "YYYY-MM-DD HH:MM" /tmp/replay.json
```

4. Send it. The key is read from the `.env` file into this one command: it is not printed, not kept in the shell, and the history holds only the text below, not the value. → `rows=1 skipped=0 flights=1 accepted=1 ...`

```bash
WEBHOOK_KEY="$(sed -n 's/^WEBHOOK_KEY=//p' /home/ubuntu/issta/services/trips-service/.env)" TRIPS_URL=http://127.0.0.1:8000 python3 handler.py --from-file /tmp/replay.json
```

5. **Browser**: refresh the demo page. → New cases for the flight, with offers within a minute or two.
6. Check your inbox and the spam folder. → "Issta: update about your trip".

| Output | Meaning |
|---|---|
| `ignored=1` | No booking on that flight, or the number or time is wrong |
| `duplicate=1` | The flight was already cancelled: pick another |
| `WEBHOOK_KEY is not set` | The `.env` file was not read: check the path |

Do not run `cat` or `grep` on the `.env` file: it would print the keys.

---

## Block 22: the law dataset and the API key in RAGFlow (PR 16)

**Creates:** one dataset, `asaf-issta-law`, and one API key. **Cost:** the t3.xlarge about $0.17 per hour while it runs; the embeddings are a fraction of a cent. **Needs:** PR 16 merged. *(own)*

Your other datasets and the model settings stay as they are. **Open, change or delete nothing else.** If a screen differs from what is written here, stop and tell me.

### 22.1 Make the law files

1. **Laptop** (replace `<windows-user>`). → One line that says 7 files were written.

```bash
cd ~/issta-project/services/agent-service
```

```bash
python3 scripts/make_law_files.py /mnt/c/Users/<windows-user>/Downloads/asaf-issta-law
```

2. Open one file in Windows. → Its first line starts with `SECTION`.

The texts are short paraphrases of the law, not the official wording. Check them against the law before the upload.

### 22.2 Start RAGFlow and open the tunnel

1. **Console**: start the RAGFlow instance (block 6.1). → **Running**, status check passed.
2. Copy its **public** address (new at each start) and note its **private** address (**Private IPv4 addresses**). → Both are on the instance page. Keep them out of the repository.
3. **Laptop** (replace both placeholders). → A shell on the RAGFlow machine. If it is refused, see block 6.2, "When your home address changes".

```bash
ssh -i <your-ragflow-key> -L 8080:localhost:80 ubuntu@<ragflow-public-ip>
```

4. In that shell, wait two minutes, then `docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'`. → The containers are up; one shows `->80`, one `9380->9380`. No containers: block 6.2.
5. **Browser**: `http://localhost:8080`. → The RAGFlow login page. Keep the terminal open.

### 22.3 The dataset

1. Log in. → The home page.
2. **Dataset** → **Create dataset**, name `asaf-issta-law` → confirm. → The new, empty dataset opens.
3. **Configuration**: **Chunking method** **One**; **Embedding model**: the one you already use → **Save**. → A "saved" message.
4. **Add file** → upload the 7 files from `Downloads\asaf-issta-law`. → 7 rows.
5. Select the 7 rows → **Parse**. Wait. → Each row shows success, with 1 chunk.
6. Open each file. → One chunk, and it starts with the `SECTION ...:` line, with the text on the next line.
7. **Retrieval testing**, question `compensation owed after an airline cancellation`. → At least one chunk is returned.
8. Look at the address bar of the dataset page. → It holds the dataset ID, a long code. You need it in block 23.

If step 6 shows the header joined to the text, or missing: stop.

After the passages change in a later PR, replace the 7 files in the dataset: make the files again (block 22.1), delete the 7 old rows, upload the new files, select the 7 rows and **Parse** (steps 4 to 6).

### 22.4 The API key

1. Your avatar → **API**. → The API page. Do not delete an existing key.
2. **Create new key**. → A new key is listed.
3. Keep this tab open and go to block 23: copy the key straight into GitHub. Never into a file, a chat or a terminal.

The key reaches your **whole** RAGFlow account. Delete it after the review.

**Undo:** delete the new key, then delete the dataset `asaf-issta-law` only.

---

## Block 23: the three GitHub secrets and a new deploy (PR 16)

**Creates:** three GitHub secrets. **Cost:** $0. **Needs:** block 22, and the app instance running. *(own)*

**Where:** GitHub → the repository → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.

1. `RAGFLOW_URL` = `http://<ragflow-private-ip>:9380` (the **private** address, no slash at the end). → Listed.
2. `RAGFLOW_API_KEY` = the key of block 22.4. → Listed. Then clear the clipboard (`printf '' | clip.exe`).
3. `RAGFLOW_DATASET_ID` = the ID of block 22.3. → Listed.
4. **Actions** → **deploy** → the newest run → **Re-run all jobs**. → The run is green.

Set all three or none: a partial set stops the deploy before anything changes. The private address stays the same after a stop and start, so you set it once.

**Undo:** delete the three secrets and re-run the deploy. Every case then gets the fixed template.

---

## Block 24: prove the explanation, then stop RAGFlow (PR 16)

**Creates:** nothing. **Cost:** cents. **Needs:** block 23 green, both instances running. *(own)*

### 24.1 What RAGFlow returns

**Instance** (`asaf-issta-app`). → 8 lines, one per case situation, each with at least one section. No key and no address is printed.

```bash
cd /home/ubuntu/issta/services/agent-service
```

```bash
.venv/bin/python -m scripts.check_rag
```

An error, or a line with no section: stop.

### 24.2 A real explanation

1. **Browser**: the demo page → **Cancel** a flight with no case yet, **not 9001**. → New cases, with offers within a minute or two.
2. **Instance**. → A line with `model=1` or more, `template=0` and `rag=ragflow`.

```bash
sudo journalctl -u asaf-issta-agent --since "10 min ago" | grep -E "explanations:|law search"
```

3. **Langfuse** → the newest trace → `plan_explanations`. → `rag: ragflow`, `with_passages` 1 or more.
4. Open the offer link of a new case. → "About your rights" with `(section ...)`, and **without** the sentence "The amounts and flights in this message were calculated by Issta's system from your booking" (that sentence is the fixed template).

`template=1` with `rejected={...}`: the code refused the model's text. Cancel another flight.

### 24.3 The counter-test: RAGFlow stopped

1. **Console**: stop the RAGFlow instance. → **Stopped**. The tunnel closes.
2. **Browser**: cancel another flight. → Offers arrive as before.
3. **Instance**, the command of 24.2 step 2. → `law search stopped: timeout` and `rag=error`, with `model=0`.

### 24.4 End

1. Check that RAGFlow is **Stopped**. → It is billed only for its disk.
2. Stop the app instance (block 11; its RAGFlow command is not needed). → `stopped`.

---

## Block 25: the smoke test of every deploy (own, PR 18)

**Purpose:** after every deploy, prove that the chain works on the instance. **Creates:** nothing that stays (one test flight, removed at the end). **Cost:** $0: no model call, no email. **Needs:** the app instance running. *(own)*

**What the step does.** The `deploy` workflow has a second step, **Run the smoke test on the instance**, after the deploy step. It connects with the same SSH secret and options, and runs `deploy/smoke_test.sh` on the instance. No new secret: the script reads its keys from the `.env` files on the instance, and only lines that start with `smoke:` reach the public log.

1. It waits up to 30 seconds for trips-service to answer `http://127.0.0.1:8000/health` (the services were just restarted).
2. It removes smoke data left by an earlier crash, then creates one flight `SMK001` about 300 days ahead, with one booking for `smoke@example.invalid`.
3. It sends a cancellation (CNL) to `http://127.0.0.1:8000/webhooks/airline`, as the airline simulator does. Expected answer: **202**.
4. It waits up to 90 seconds until the case is `OFFERED` or `CONTACT` and the email status is `SKIPPED`.
5. It removes the smoke data again, also after a failure or Ctrl+C.

**What it proves, and what it does not.** It proves the chain webhook, trips-service, queue, agent-service, trips-service, notification. It does not prove the allocation or the law explanation: the evals do that. The agent sees the `SMK` prefix, so there is no model call, no seat search and no law search. The flight is in 2027 and `amounts.csv` has only 2026, so the case ends as `CONTACT`. That is a good result here. Do not add 2027 to `amounts.csv` for the smoke test.

**What a red result means.** The deploy run is red, with one line `smoke: FAIL ...` that says which check failed. Nothing is rolled back: the new version stays on the instance. Read the line:

| Line | Meaning |
|---|---|
| `trips-service did not answer its health check` | A service did not start. `sudo journalctl -u asaf-issta-trips -n 50` |
| `the webhook answered N, expected 202` | The key or the service is wrong: check the trips-service log |
| `the case has no end state` | The job did not finish: check the agent log, and the queue |
| `the email was X, expected SKIPPED` | **Stop.** Something tried a real email: check `EMAIL_MODE` and `SES_VERIFIED_TO` |
| `cleanup did not work` | Smoke data may be left: run the script by hand (below), it cleans first |

**Run it by hand on the instance:**

```bash
bash /home/ubuntu/issta/deploy/smoke_test.sh
```

**Expected:** lines that start with `smoke:`, the last one `smoke: OK case CONTACT, email SKIPPED`, exit code 0. To only clean: `cd /home/ubuntu/issta/services/trips-service && .venv/bin/python -m app.smoke cleanup` (prints `removed 0` or `removed 1`).

**A failure can leave one message in the queue.** When a run fails before the agent took its job, the cleanup deletes the flight and the job stays in `asaf-issta-jobs`. The agent may fail on it, and then after 3 receives it goes to `asaf-issta-jobs-dlq`. That is expected: check the queue, and delete such a message there as in block 16, **never use Purge**.

**The first real run is the merge of PR 18.** The deploy starts by itself on the merge, so **start the app instance before you merge** (block 11). If it is off, the deploy step fails first and the smoke step does not run.

**Undo:** remove the smoke step from `.github/workflows/deploy.yaml`. The script is harmless on its own.

---

## Block 26: the evals (own, PR 18)

**Purpose:** answer two questions with numbers: is the allocation of scarce seats fair, and is the law explanation correct. **Creates:** nothing on AWS. **Cost:** offline and `--random`: $0. `--real`: cents (a call to Bedrock Nova Pro; the price is not confirmed, so the cap on calls is the lock). **Needs:** the repo on the laptop, `uv`. *(own)*

All commands run on the **Laptop**, in the agent-service folder:

```bash
cd ~/issta-project/services/agent-service
```

### 26.1 Offline: the 23 scenarios (no model)

```bash
uv run python -m app.evals
```

**Expected:** one row per scenario, A1 to A12 (allocation) and E1 to E11 (explanation), all `PASS`. Three lines that start with `E9:`, `E10:` and `E11:` say that the first model text was rejected (codes `digit`, `commitment_word`, `missing_section`): that is the point of those scenarios. The last line: `23 scenarios: 23 passed, 0 failed.` Exit code 0. Fail: a row with `FAIL` names the scenario and the check.

### 26.2 Random allocation problems (no model)

```bash
uv run python -m app.evals --random
```

**Expected:** 200 generated problems (fixed seed 2026), then four lines `HARD: ... PASS`: the fallback is valid, has first choices before second choices, is stable, and `check_allocation` never accepts an overbooked or non-candidate allocation. A line `exactly optimal` shows about 98 percent. Other seeds and sizes: `--seed 7 --problems 1000`.

### 26.3 Send the scores to Langfuse (no model)

Needs `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` in the `.env` of agent-service.

```bash
uv run python -m app.evals --langfuse
```

**Expected:** the same table, and a last line `langfuse: sent 23 traces and 152 scores, environment eval-offline, mode offline.` **Langfuse** → traces with the environment `eval-offline`: one per scenario, with its scores. Without the settings the command stops with one line and sends nothing.

### 26.4 The real model (asks you first)

This is the only command that calls the model. It needs `BEDROCK_AWS_PROFILE` in `.env`: if `.env` has no `BEDROCK_AWS_PROFILE`, add it to `.env` first. `LLM_MODE=bedrock` on the command line changes the mode for that command only.

1. **Laptop**: run the plan.

```bash
LLM_MODE=bedrock uv run python -m app.evals --real --runs 1
```

2. **Expected:** a plan, and nothing is called yet: the model id (from the settings), 17 scenarios, the runs, the **maximum number of model calls**, the hard cap (150 by default), an estimated maximum cost with the words `price NOT CONFIRMED`, and the question to type `yes`. Any other answer, or no terminal: nothing is called and the exit code is 2.
3. Type `yes`. **Expected:** a report. There is no PASS or FAIL against a script: you see, per scenario and in total, how often the answer of the model was accepted (and the fallback reasons), `coverage_vs_fallback`, `cost_vs_fallback`, `guard_first_pass`, `final_correct_rate`, and the number of model calls made of the cap. Four runs per scenario (the default) used about 84 calls.
4. A line `FAIL: E8 run 2: final_correct=0` means that a final text was wrong: a hard failure, exit code 1. To read the wrong text, add `--show-text`: it prints the text of every wrong explanation run **in the terminal only**, never to Langfuse, a file or a log (the scenarios are synthetic: no personal data).
5. With the scores in Langfuse (environment `eval-real`):

```bash
LLM_MODE=bedrock uv run python -m app.evals --real --langfuse --runs 4 --show-text
```

**Expected:** `langfuse: sent 68 traces and 452 scores, environment eval-real, mode real.`

**Limits:** `--max-calls N` lowers the cap. When the cap is reached, the run stops, drops the scenario in progress, and says what was not run.

**Undo:** nothing to undo. The evals change no data.

---

## Block 27: see the traveler pages and the Hebrew mode (own, PR 19)

**Purpose:** look at every traveler page in English and in Hebrew, and check the offer link, the language switch, the confirm page and the calendar file. **Creates:** nothing on AWS. **Cost:** $0. **Needs:** the repo on the laptop, `uv`, a browser. Parts 27.1 and 27.2 need no server. Part 27.3 needs a live cancellation (block 21 or the demo). *(own)*

### 27.1 Render the pages locally (no database, no model)

Run this on the **Laptop**, from the repo root:

```bash
cd ~/issta-project
uv run --project services/trips-service python scripts/preview_ui.py
```

**Expected:** one line per file, each path under `preview/ui/`. Every page comes twice: the name ends in `-en.html` (English) or `-he.html` (Hebrew), for example `offers-two-alternatives-en.html` and `offers-two-alternatives-he.html`. Exit code 0. Fail: a traceback. The folder `preview/` is local only and is never committed.

### 27.2 Look at the pages in a browser

Open a file from `preview/ui/` in the browser (double-click it, or drag it into an open window).

- **English page** (`-en.html`): text from left to right. The language link says "עברית".
- **Hebrew page** (`-he.html`): text from right to left, the same layout. The language link says "English".
- **Phone width**: make the window narrow, or use the browser's device mode. **Expected:** no sideways scroll, and a margin on each side of the text.
- **Dark mode**: set the device to dark. **Expected:** dark background, the page is still readable.
- **Progress strip**: the offer pages show Offer, Review, Confirmed, with the first step marked. The confirm page marks Review.
- **Links**: the links in these files are relative, so they lead nowhere. That is expected.

### 27.3 Check the live system

These steps need one offer email on your verified address. Start a cancellation as in block 21 or on the demo page first.

1. **Open the offer link** from the email. **Expected:** the English offer page, with the progress strip and one card per alternative (and the refund card). Each held card shows "Held until" with the Israel time, and a short time left. When two or more are held, the first held card has the tag "Suggested by our system".
2. **Open the Hebrew mode**: add `?lang=he` to the end of the offer link. **Expected:** the same page in Hebrew, from right to left, with the same cards.
3. **Use the language switch**: the link at the top of the page. **Expected:** the same page in the other language. The email has a second link line that starts with "עברית (Hebrew):": opening it gives the Hebrew page.
4. **Press a choice button** (any card). **Expected:** the confirm page, "Review your choice", with the chosen card and one Confirm button. Nothing is saved yet: the choice is only read. Reloading this page is safe.
5. **Press Confirm only if you want to make the choice.** It cannot be undone. **Expected:** the confirmed page, with "Add to calendar" and the progress strip at Confirmed.
6. **Download the calendar file** with "Add to calendar". **Expected:** a file that ends in `.ics`, one event at the time of the chosen flight. Open it in a text editor: there is no name and no email in it.
7. **Demo page in Hebrew**: the demo page of the server (the same address as in the demo steps above), with `/demo?lang=he` after it. **Expected:** the demo page in Hebrew, with the same design: the four summary tiles, the route map (not mirrored), the flights by day with Hebrew dates, and the cases table. The case status words stay English.

**Fail:** a page with no style (plain text), a Hebrew page that reads from left to right, a link that drops the language, or a name or an email in the calendar file. Write the step number and what you saw.

## Block 28: check that every flight has a verified booking (PR 20, own)

**Purpose:** prove that every future flight with a booking, outbound or return, has at least one booking with your verified address, so a cancellation of any such flight sends you an email. **Creates:** nothing on AWS. It reads the database only; the repair itself is the seed, which runs by itself. **Cost:** $0. **Needs:** the instance running with the deploy of PR 20, and the `SES_VERIFIED_TO` secret set (block 10). *(own)*

**What changes.** The seed gives your address to a few fake bookings, chosen so that one booking covers its outbound and its return flight when both need it. It changes only a booking that has no case, so no traveler who got a notification is touched, and it never takes an address away. The repair runs by itself at every boot and every deploy (`asaf-issta-seed.service`), so the next deploy after the merge repairs the live data. The checks below only look.

### 28.1 Before: take the numbers

Run this on the **Instance**. It opens a helper called `q` in this shell only. The address is read from the service env file into one variable; it is not printed and not kept in the shell history (the history holds only the text below). Do not run `cat` or `grep` on the env file.

```bash
cd /home/ubuntu/issta
q() { V="$(sed -n 's/^SES_VERIFIED_TO=//p' services/trips-service/.env)" sudo -E docker compose -f deploy/compose.yaml --env-file .env exec -T -e V postgres sh -c 'psql -U issta -d issta -v ON_ERROR_STOP=1 -v "verified=$V"'; }
[ -n "$(sed -n 's/^SES_VERIFIED_TO=//p' services/trips-service/.env)" ] && echo "address is set" || echo "address is MISSING"
```

**Expected:** `address is set`. If it says `MISSING`, stop: set the secret and deploy first (block 10).

**Query B**, counts only. Write the numbers down:

```bash
q <<'SQL'
SET search_path TO trips;
SELECT count(*) FILTER (WHERE lower(trim(traveler_email)) = lower(trim(:'verified'))) AS verified_bookings,
       count(*) AS active_bookings
FROM booking WHERE status = 'ACTIVE';
SQL
```

**Expected:** two numbers, and `verified_bookings` is much smaller than `active_bookings` (about a quarter to a third at the end).

**Query C**, the safety check, before the repair. It looks only at bookings that have a case. The fingerprint is a hash of each booking number with a yes or no for "has your address", so it hides the address:

```bash
q <<'SQL'
SET search_path TO trips;
SELECT count(*) AS bookings_with_a_case,
       count(*) FILTER (WHERE lower(trim(b.traveler_email)) = lower(trim(:'verified'))) AS with_your_address,
       md5(COALESCE(string_agg(b.id::text || ':' || (lower(trim(b.traveler_email)) = lower(trim(:'verified')))::text,
                               ',' ORDER BY b.id), '')) AS fingerprint
FROM booking b
WHERE EXISTS (SELECT 1 FROM case_ c WHERE c.booking_id = b.id);
SQL
```

Write down the three values.

**Query A**, the flights that have no verified booking:

```bash
q <<'SQL'
SET search_path TO trips;
SELECT f.flight_number, f.direction, f.scheduled_time
FROM flight f
JOIN segment s ON s.flight_id = f.id AND s.status <> 'cancelled'
JOIN booking b ON b.id = s.booking_id AND b.status = 'ACTIVE'
WHERE f.scheduled_time > now()
  AND NOT EXISTS (SELECT 1 FROM disruption d WHERE d.flight_id = f.id)
GROUP BY f.id
HAVING bool_or(lower(trim(b.traveler_email)) = lower(trim(:'verified'))) IS NOT TRUE
ORDER BY f.scheduled_time;
SQL
```

**Expected before the repair:** many rows (every return flight whose bookings are all fake, at least). Write down the row count at the bottom, `(N rows)`.

### 28.2 Run the repair

It runs by itself at the next boot or deploy. To run it now by hand, on the **Instance**:

```bash
sudo systemctl start asaf-issta-seed.service
sudo journalctl -u asaf-issta-seed --since "5 min ago" | grep "repair:"
```

**Expected:** one line, `repair: N bookings got the verified address, M flights left uncovered (all their bookings have cases)`. A second run says `repair: 0 bookings got the verified address, ...`. If there is no address, the line is `repair: skipped, no verified address is set`. The line holds counts only, never an address. `M` is normally 0; it is more than 0 only for a flight where every booking already has a case.

### 28.3 After: the same three queries

Run query A, query B and query C again, exactly as in 28.1 (the helper `q` stays open in this shell; if you opened a new one, run the first block of 28.1 again).

| Query | Expected after the repair |
|---|---|
| A | `(0 rows)`. If a row is left, its flight has only bookings with a case: that matches `M` in the log line. |
| B | `verified_bookings` is higher than before, by exactly `N` of the log line. `active_bookings` is the same. |
| C | The same three values as before: `bookings_with_a_case`, `with_your_address` and `fingerprint`. The repair never changes a booking that has a case. |

**Fail:** rows in A with `M` equal to 0, a different `fingerprint` in C (**stop**: write down both values and do not run anything else), or `verified_bookings` that grew by more than `N`. Write the three results and what you saw.

**To repeat:** run 28.2 again. Nothing needs a reset.

## Block 29: the rehearsal of 2026-12-10 (own, PR 20)

**Purpose:** prove the whole path once with a real cancellation in the live airline feed: the watcher reads the feed, `trips-service` opens a case, the explanation comes from RAGFlow (or from the template when RAGFlow is off), and the email reaches your verified address. **Creates:** nothing new on AWS. **Cost:** $0 extra (the normal Lambda run and RAGFlow calls). **Needs:** the instance running, RAGFlow running for 29.1 to 29.3, the Lambda settings (block 18.3), your verified address. *(own)*

**Warning.** Step 29.2 runs the watcher on the **real** feed. Only a real cancellation makes a case. Run it once, with the EventBridge rule still disabled (block 20).

### 29.1 Check the explanation with RAGFlow on

Run the check of block 24.1 (`check_rag`), with RAGFlow on.

**Expected:** 8 lines, one per situation, each with its section ids.

### 29.2 Run the watcher once by hand

Run the Lambda once from the console (block 18.4 style), with port 8000 open to Anywhere for this test only (block 19).

**Expected:** status `ok`; `rows` greater than 0 (about 135 today); `accepted` 0 when the feed has no new cancellation of a flight with bookings, or 1 or more when it has. A run with no error is a pass.

In the rehearsal of 10-12-2026, the accepted row was the real cancellation of flight 972, from JFK to Ben Gurion, arriving 11-12-2026 at 08:10 Israel time. The watcher ignored its matching outbound flight 971, which was also cancelled.

### 29.3 The case and the explanation

**Expected:** a case is opened for each accepted row. In the rehearsal no alternative existed for flight 972, so the offer was only the refund; when alternatives exist the page lists them.

- **Event A** (a demo cancellation of a return flight from the demo page, morning of 10-12-2026, RAGFlow on, alternatives existed): the log line `explanations: model=1 template=0 calls=1 rag=ragflow rejected={}`; the paragraph cites 6(a)(2), 3(b)(2) and 6(c).
- **Event B** (the real cancellation of flight 972): the emailed paragraph was written by the model and cites 6(a)(2), 6(a)(3) and 3(b)(2). The log line of this case was not checked.

### 29.4 The email

**Expected:** the email arrives at your verified address within about one minute. Open the offer link on a phone, on mobile data: the page opens.

### 29.5 RAGFlow off

Stop RAGFlow (block 24.3), then look at the explanation of a case again.

**Expected:** the template text is used, not the model text. The offers are the same as in 29.2.

Start RAGFlow again (block 6.1) if you still work with it.

### 29.6 After the test

1. Close port 8000 to Anywhere if it is still open. The rule stays disabled.
2. Open the Lambda's environment variable `TRIPS_URL` (block 18.3). **Expected:** the domain name, not the Elastic IP. If it still holds the address, change it to the domain name.

**Known limit:** the links are plain `http`. The check of the explanation looks at its form, not at its meaning (see the plan, PR 20).

## Block 30: check the HTML email and the logo (own, PR 21)

**Purpose:** see that a real email has the new design and a working logo. **Creates:** nothing on AWS. **Cost:** cents. **Needs:** PR 21 merged and deployed, the instance running, and your demo access (block 15). Start RAGFlow too if you want the model text. *(own)*

1. **Browser**: open `/demo` on the server. In the search field type a city or an airport code (for example `athens`). **Expected:** only the matching flights in both tables, and a "show all" link.
2. Cancel a seeded flight that has no case yet (**not 9001**).
3. Open the email "Issta: update about your trip". **Expected:**
   - the Issta logo at the top, not a broken image;
   - a large centered headline, a white card and one green button;
   - the "About your rights" text in full;
   - the "עברית (Hebrew)" link under the button, and "Course project demo" at the bottom.
4. **Instance**:

```bash
sudo journalctl -u asaf-issta-trips --since "10 min ago" | grep "email of notification"
```

**Expected:** `email of notification <number>: SENT`, and no line with `HTML rejected`.

**Fail:**
- A line `HTML rejected (<class>), sending plain text`: the email arrived as plain text only. Write the error class. Do not change IAM before you know it.
- A broken or missing logo with `SENT`: write which mail program you used.

## Results (PR 11)

Fill in "pass" or "fail" and a short note. No addresses, IDs or keys.

| Check | Result | Date | Note |
|---|---|---|---|
| Block 0: permissions | pass | 07-12-2026 | Dry runs and IAM simulation allowed; names were free; one RAGFlow instance found |
| Block 7: data.gov.il from AWS | pass | 07-12-2026 | HTTP 200, success True, 1 record. Checked from EC2, not yet from Lambda |
| Block 8: RAGFlow privately | pass | 07-12-2026 | Without a key, the private address answered 401 "Missing Authorization header". Key check left for PR 16 |
| Block 9: Bedrock | pass | 07-12-2026 | Nova Pro answered OK using the instance role |
| Block 9: SQS (partial) | pass | 07-12-2026 | All three names answered NonExistentQueue, including the name outside the policy. IAM simulation: allowed for asaf-issta-jobs, implicitDeny for the other name. Full test in PR 14 |
| Block 10: SES send | pass | 07-12-2026 | Mail sent from the instance with the role and received |

## Results (PR 13)

Filled in on 08-12-2026, on the real instance. No addresses, IDs or links.

| Check | Result | Date | Note |
|---|---|---|---|
| First deploy on a clean instance | pass | 08-12-2026 | The `deploy` workflow run was green |
| Re-run of the deploy | pass | 08-12-2026 | Green; the data was kept |
| Stop and start of the instance | pass | 08-12-2026 | Everything came up by itself |
| Demo cancellation | pass | 08-12-2026 | One cancelled flight gave two offered cases; a Nova Pro call is visible in Langfuse |

## Results (PR 15)

Filled in on 08-12-2026, from the Lambda console tests. No addresses, IDs or keys.

| Check | Result | Date | Note |
|---|---|---|---|
| Block 18.4: data.gov.il from Lambda | pass | 08-12-2026 | The test answered "trips-service is not reachable": the feed was read first, then the post failed as expected while port 8000 was closed |
| Block 19: the watcher end to end | pass | 08-12-2026 | The run reached trips-service: 150 rows, no disruption |
| Block 20: the schedule | pass | 08-12-2026 | Two scheduled runs, 15 minutes apart |

## Results (PR 16)

Filled in from the PR 16 runs. No addresses, IDs or keys.

| Check | Result | Date | Note |
|---|---|---|---|
| Block 24.1: `check_rag` | pass | - | One line per situation (8 lines), each with section ids; the return situations include 3(b)(2) |
| Block 24.2: a real cancellation, before the wording fix of the passages | model text refused | - | `model=0 template=1 rejected={number_word:2}`: the passages had number words, so the model copied them and the guardrail refused the text |
| Block 24.2: the same, after the wording fix | pass | - | `model=1 template=0 rejected={}`; the email arrived with the model text |
| Block 23: the deploy | pass | - | The deploy was green |

## Results (PR 18)

The numbers are aggregated; no text of a model is kept here. The price of the model is not confirmed: the cap on calls is the lock.

| Check | Result | Date | Note |
|---|---|---|---|
| Block 26.1: offline run | pass | 09-12-2026 | 23 of 23 scenarios pass |
| Block 26.2: random problems (seed 2026, 200 problems) | pass | 09-12-2026 | Valid, first-before-second and stable in 100 percent; `allocate()` exactly optimal in 196 of 200 (98 percent), minimum 0.50 |
| Block 26.2: random problems (4 other seeds, 1000 each) | pass | 09-12-2026 | The same three at 100 percent; `allocate()` exactly optimal in 96 to 98 percent, minimum 0.50 |
| Block 26.2: the checker on random allocations | pass | 09-12-2026 | `check_allocation` accepted 0 overbooked or non-candidate allocations |
| Block 26.4: real run 1 (1 run per scenario, before the fix of 18.8d) | finding | 09-12-2026 | 20 model calls. Allocation: accepted 7 of 9, fallback 2. Explanation: `final_correct_rate` 0.50 (4 of 8); 4 texts missed a required section |
| Block 26.4: real run 2 (4 runs per scenario, after the fix: the guardrail requires the sections, the prompt names them) | finding | 09-12-2026 | 84 calls. Allocation: accepted 27 of 36, fallback 9 (`check_failed` 7, `worse_coverage` 2). Explanation: `final_correct_rate` 0.53 (17 of 32); 0 texts missed a section; the 15 failures were all forbidden phrases, 11 of them true sentences flagged by a too-strict check |
| Block 26.4: real run 3 (4 runs per scenario, after the phrase check was made exact, 18.8e) | pass, with 2 failures reported | 09-12-2026 | 82 calls. Allocation: accepted 28 of 36, fallback 8 (`check_failed` 7, `worse_coverage` 1); `coverage_vs_fallback` 1.00 in every run; `cost_vs_fallback` 0.89 on average, cheaper in 4 runs (all A11); 0 unexcused priority inversions. A8 and A3: the model answer failed in all 4 runs and the guard used the fallback. Explanation: `guard_first_pass` 1.00, `final_correct_rate` 0.94 (30 of 32); the 2 failures are both E8: a sentence that says the traveler may choose a replacement flight when none is offered (a known limit) |
| Block 26.3 and 26.4: Langfuse | pass | 09-12-2026 | 68 traces and 452 scores per 4-run real run |
| Block 25: the smoke test of a deploy | pass | 09-12-2026 | Deploys #7, #8 and #9 were green; the smoke step took about 10 to 12 seconds each |

## Results (PR 19)

Filled in on 09-12-2026, on the live system. No addresses, IDs or links.

| Check | Result | Date | Note |
|---|---|---|---|
| Block 27.3 steps 1 to 3: offer page, Hebrew mode, language switch | pass | 09-12-2026 | The English and the Hebrew offer pages were checked by hand |
| Block 27.3 step 4: confirm page | pass | 09-12-2026 | Checked by hand. The page only reads the choice |
| Block 27.3 step 6: calendar file | pass | 09-12-2026 | The `.ics` file downloaded |
| Block 27.2: dark mode | pass | 09-12-2026 | Checked on the device |
| Block 27.3 step 7: demo page | pass | 09-12-2026 | The demo page was checked by hand. The Hebrew demo page is not listed in this check |

## Results (PR 20)

Filled in on 10-12-2026, on the live instance. No addresses, IDs or keys.

| Check | Result | Date | Note |
|---|---|---|---|
| Block 28.2: the repair | pass | 10-12-2026 | `repair: 58 bookings got the verified address, 2 flights left uncovered (all their bookings have cases)` |
| Block 28.3: query A | pass | 10-12-2026 | 2 rows. Both flights have only bookings with a case, which matches the 2 uncovered flights of the log |
| Return-flight cancellation after the repair | pass | 10-12-2026 | The email arrived at the verified address |
| Block 29.1: `check_rag` | pass | 10-12-2026 | 8 lines, each with sections |
| Block 29.2: the watcher run (event B) | pass | 10-12-2026 | `status` ok; `accepted` 1 (flight 972, real cancellation); `ignored` 1 (flight 971) |
| Block 29.3: the explanation, event A (demo, return flight) | pass | 10-12-2026 | `model=1 template=0 calls=1 rag=ragflow rejected={}`; cites 6(a)(2), 3(b)(2) and 6(c) |
| Block 29.3: the explanation, event B (real cancellation) | pass | 10-12-2026 | Model text; cites 6(a)(2), 6(a)(3) and 3(b)(2). The log line of this case was not checked |
| Block 29.4: the email on a phone | pass | 10-12-2026 | Arrived within about one minute; the offer link opened on mobile data |
| Block 29.5: RAGFlow off | pass | 10-12-2026 | The template text was used; the offers did not change |
