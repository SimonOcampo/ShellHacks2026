# When a healthy API fails in the browser

A successful health check tells us the process loaded a release. Can a browser actually request a ranking? This lab tests both questions against the same Oddyssey image. It uses the public, deterministic `verified.v2` data and requires no external data or model credentials.

## AWS field notes · December 11, 2026

These controlled drills ran in us-east-1 on a temporary AWS deployment. The [public demo](https://odd-scout-web.vercel.app) runs on Vercel and Render. The [tested commit](https://github.com/SimonOcampo/ShellHacks2026/commit/4e23db68dcc67a844140f400452260096bed214b) passed the [GitHub Actions rehearsal](https://github.com/SimonOcampo/ShellHacks2026/actions/runs/48880943331). ECR and the running Fargate task reported the same image digest, `sha256:5c32edbcea90e991c0c6d97a75c74279d23583bac471a4ec1023cf8be9304680`. Only task configuration changed between drills.

### Why did the rollout fail while the API kept working?

The candidate pointed to a missing release. CloudWatch showed that the process exited while loading data, before it could serve requests. ECS counted three failed tasks and rolled back automatically. Matching the running task definition to the original proved that the rollback restored the right configuration. The image digest alone could not distinguish the two deployments.

| UTC | Source | Redacted observation |
| --- | --- | --- |
| 21:54:21 | Baseline probe | Verified release, 20 ranked candidates, origin allowed |
| 21:55:26 | CloudWatch | `FileNotFoundError: [Errno 2] No such file or directory: '/app/data/releases/missing.json'` |
| 21:57:16 and 21:59:32 | Operator probes | All three checks passed during retries |
| 21:59:33 | ECS service events | `deployment failed: tasks failed to start.` followed by `rolling back to deployment` |
| 22:00:36 | CloudFormation | `ECS Deployment Circuit Breaker was triggered` |
| 22:01:20 | CloudFormation | `UPDATE_ROLLBACK_COMPLETE` |
| 22:01:25 | ECS and operator probe | Original task definition running, same digest, all checks passed |

The first logged failure preceded the passing post-rollback check by **5 min 59 s**. That interval includes retries, stack reconciliation and polling. The probes sampled availability and recorded no failed client requests during this drill.

### Why did a healthy target reject a browser request?

The second deployment completed successfully. The load balancer reported one healthy target, and a direct POST returned 20 cities. The smoke test exited 1 because the preflight for `http://localhost:3000` failed. Inspecting the running task definition revealed that `ODD_ALLOWED_ORIGINS` allowed port 3001. Restoring port 3000 and redeploying the same image fixed the browser policy.

Redacted CloudWatch access logs, UTC. The direct POST and simulated preflight are independent diagnostic requests. A browser would block its POST after a failed preflight.

```text
22:04:04  POST /api/v1/rankings HTTP/1.1     200 OK
22:04:04  OPTIONS /api/v1/rankings HTTP/1.1  400 Bad Request
22:07:14  POST /api/v1/rankings HTTP/1.1     200 OK
22:07:14  OPTIONS /api/v1/rankings HTTP/1.1  200 OK
```

The first passing probe followed the failed preflight by **3 min 10 s**. A second probe passed at 22:07:45. ECS reported a completed rollout with one healthy target. This case is why the release check verifies the browser's origin and response headers in addition to the load balancer's health check.

### Teardown evidence

CloudFormation recorded `DELETE_COMPLETE` for the ECS service at 22:11:35 UTC, the ECR repository and log group at 22:11:49, the load balancer at 22:12:38 and the VPC at 22:12:59. Both stacks were gone by 22:13 UTC, within 24 minutes of starting the session. The timestamps above preserve the observations after deletion.

## What the local rehearsal caught

| Configuration | Observation | Diagnosis and recovery |
| --- | --- | --- |
| Verified baseline | Health reported verified data and ranking.v2. POST returned 20 candidates. OPTIONS and POST allowed localhost:3000. | Keep these three checks as the release gate. |
| Missing release | The candidate exited with `FileNotFoundError` for `/app/data/releases/missing.json`. The original container still passed all probes. | FastAPI loads the release during startup. Compare the task's release path with the files in the image. Restore the verified path. |
| Wrong origin | Health and direct ranking passed. OPTIONS returned `400 Disallowed CORS origin`. | The API allowed port 3001 while the client used 3000. The browser checks permission before sending the JSON POST. Restoring port 3000 in a fresh container passed all probes. |

[CI](../.github/workflows/ci.yml) runs the [rehearsal](../infra/aws/rehearse.py) on pushes and pull requests. The [smoke test](../infra/aws/smoke.py) compares version fields against the committed release, checks ranking count, and sends the same preflight a browser sends. It deliberately sends a direct POST first to isolate API functionality from browser policy.

## Deployment design

```mermaid
flowchart LR
    Operator["Operator /32"] -->|HTTP 80| ALB["Load balancer in two AZs"]
    ALB -->|8000| Task["ECS Fargate · FastAPI"]
    ECR["Private ECR"] -->|Image digest| Task
    Task --> Logs["CloudWatch Logs"]
```

The [registry stack](../infra/aws/registry.yaml) holds immutable commit tags. The [lab stack](../infra/aws/lab.yaml) creates a dedicated VPC, two public subnets, and one task with 0.5 vCPU and 1 GiB. A public task IP provides outbound access for ECR and logging without a NAT gateway. The task security group accepts traffic only from the load balancer. The execution role can pull this repository and write to this log group. The application receives no IAM role.

The load balancer runs HTTP for public-data probes from one operator address. Use a local HTTP origin to exercise CORS. Keep credentials and private data out of these requests. During rolling deployment ECS can run two tasks and retains the healthy task while checking the candidate.

## Reproduce in PowerShell 7

Use a clean checkout, Python 3.12+, Docker with Linux containers, uv and AWS CLI v2. Run from the repository root. These first steps are local.

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if (git status --porcelain) { throw 'Use a clean checkout' }
$sha = git rev-parse HEAD
uvx cfn-lint==1.63.0 -r us-east-1 -t infra/aws/*.yaml
docker build --platform linux/amd64 --provenance=false -t "oddyssey:$sha" .
python infra/aws/rehearse.py "oddyssey:$sha"
```

### Launch an isolated session

Use an authenticated sandbox account in us-east-1. For the containerized CLI, run the following block. With an authenticated native AWS CLI, skip this block and set `$env:AWS_REGION = 'us-east-1'`.

```powershell
docker run --rm -it -v oddyssey-aws-session:/root/.aws public.ecr.aws/aws-cli/aws-cli:latest login --remote --region us-east-1
function aws {
    docker run --rm -v oddyssey-aws-session:/root/.aws -v "${PWD}:/aws:ro" public.ecr.aws/aws-cli/aws-cli:latest --region us-east-1 @args
}
```

Confirm the account locally. The session budget is $5. At low traffic, four hours of the task, two-zone load balancer and public IPs should cost under $1 at [Fargate](https://aws.amazon.com/fargate/pricing/), [ELB](https://aws.amazon.com/elasticloadbalancing/pricing/) and [IPv4](https://aws.amazon.com/vpc/pricing/) rates. Include registry, logs and transfer in your estimate. Billing data can lag. Set a three-hour cleanup alarm before launching and finish deletion within four hours. On errors jump to cleanup. Keep the stack names available if the shell closes.

```powershell
aws sts get-caller-identity
$session = 'oddyssey-' + [guid]::NewGuid().ToString('N').Substring(0,10)
$registry = "$session-registry"
$lab = "$session-api"
$operator = (Invoke-RestMethod https://checkip.amazonaws.com).Trim() + '/32'
$started = [datetime]::UtcNow
Write-Output "$registry $lab $started UTC"
function Get-LabOutputs($name) {
    $outputs = @{}
    $stack = aws cloudformation describe-stacks --stack-name $name --output json | ConvertFrom-Json
    foreach ($entry in $stack.Stacks[0].Outputs) { $outputs[$entry.OutputKey] = $entry.OutputValue }
    return $outputs
}
aws cloudformation deploy --stack-name $registry --template-file infra/aws/registry.yaml
$repo = Get-LabOutputs $registry
$hostName = $repo.Uri.Split('/')[0]
aws ecr get-login-password | docker login --username AWS --password-stdin $hostName
$image = "$($repo.Uri):$sha"
docker tag "oddyssey:$sha" $image
try { docker push $image } finally { docker logout $hostName }
$digest = aws ecr describe-images --repository-name $repo.Repository --image-ids "imageTag=$sha" --query 'imageDetails[0].imageDigest' --output text
function Set-LabDrill([ValidateSet('healthy','missing-release','wrong-origin')]$drill) {
    if ([datetime]::UtcNow -ge $started.AddHours(3)) { throw 'Start cleanup now' }
    Get-Date -AsUTC -Format o
    aws cloudformation deploy --stack-name $lab --template-file infra/aws/lab.yaml --capabilities CAPABILITY_IAM --parameter-overrides "Repository=$($repo.Repository)" "Digest=$digest" "Operator=$operator" "Drill=$drill"
}
Set-LabDrill healthy
$live = Get-LabOutputs $lab
python infra/aws/smoke.py $live.Endpoint --wait 45
```

### Drill 1 · A release that cannot start

Capture the healthy revision and digest first. Wait for the primary deployment to reach COMPLETED before the fault. The missing-release update should fail. Inspect the service events and logs before deciding why. A deployment error alone does not prove automatic rollback.

```powershell
function Show-LabState {
    aws ecs describe-services --cluster $live.Cluster --services $live.Service --query 'services[0].{deployments:deployments[*].[status,taskDefinition,rolloutState],events:events[:10].[createdAt,message]}'
    $tasks = aws ecs list-tasks --cluster $live.Cluster --service-name $live.Service --query taskArns --output json | ConvertFrom-Json
    if ($tasks) { aws ecs describe-tasks --cluster $live.Cluster --tasks $tasks --query 'tasks[*].[taskDefinitionArn,containers[0].imageDigest,lastStatus]' }
}
Show-LabState
Set-LabDrill missing-release
```

After the failed update, run the next block separately. Confirm the circuit breaker event, the missing file error, CloudFormation UPDATE_ROLLBACK_COMPLETE, and the original running task definition and digest. If any evidence is missing, record the discrepancy. Verify health and rankings again.

```powershell
Show-LabState
aws logs tail $live.LogGroup --since 30m --format short | Select-String 'FileNotFoundError|startup failed'
aws cloudformation describe-stacks --stack-name $lab --query 'Stacks[0].StackStatus'
python infra/aws/smoke.py $live.Endpoint
Get-Date -AsUTC -Format o
```

### Drill 2 · A release that passes health checks

```powershell
Set-LabDrill wrong-origin
Show-LabState
python infra/aws/smoke.py $live.Endpoint
```

Expect a nonzero exit on OPTIONS after two successful probes. Match the request time to the access logs and compare the deployed origin with the probe's Origin header. Restore the approved origin and verify the new deployment.

```powershell
aws logs tail $live.LogGroup --since 15m --format short | Select-String 'OPTIONS|POST'
$revision = (Get-LabOutputs $lab).TaskDefinition
aws ecs describe-task-definition --task-definition $revision --query 'taskDefinition.containerDefinitions[0].environment'
Set-LabDrill healthy
Show-LabState
python infra/aws/smoke.py $live.Endpoint
Get-Date -AsUTC -Format o
```

Before cleanup, save the Git SHA, ECR digest, UTC event excerpts and probe output. Redact account identifiers, ARNs, IPs and hostnames. Measure each interval from the first observed failure to the first complete passing probe after recovery. For a rejected rollout distinguish recovery of deployment state from user-visible downtime.

### Cleanup

Delete only the stacks for this session, API first. Deleting the registry empties its images. Run the corresponding pair for each stack that was created. Check stack events for DELETE_FAILED and resolve any remaining resource before leaving.

```powershell
aws cloudformation delete-stack --stack-name $lab
aws cloudformation wait stack-delete-complete --stack-name $lab
aws cloudformation delete-stack --stack-name $registry
aws cloudformation wait stack-delete-complete --stack-name $registry
aws cloudformation list-stacks --stack-status-filter DELETE_COMPLETE --query "StackSummaries[?starts_with(StackName, '$session')].[StackName,StackStatus]"
```

Verify both deletion records and inspect the deleted stacks' resource events for the service, load balancer, log group and repository. Check for retained or skipped resources. For a dedicated containerized CLI session, run `aws logout` and remove only its disposable volume with `docker volume rm oddyssey-aws-session`.
