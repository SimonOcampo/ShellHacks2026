# When a healthy API fails in the browser

A successful health check tells us the process loaded a release. Can a browser actually request a ranking? This lab tests both questions against the same Oddyssey image. It uses the public, deterministic `verified.v2` data and requires no external data or model credentials.

**Evidence status.** The Docker rehearsal passed locally against API source `d42d646`. Both templates passed cfn-lint 1.63.0 for us-east-1. The AWS deployment, rollback and recovery times await a live session. The [public demo](https://odd-scout-web.vercel.app) runs on Vercel and Render.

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
