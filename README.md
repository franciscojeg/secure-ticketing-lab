# SecureTickets Lab

**A valid token is not a ticket.** A hands-on AWS lab that puts Amazon CloudFront and AWS WAF in front of a ticketing API, and shows why the edge cannot replace business rules in the backend.

SecureTickets is a fictional ticketing API: eight seats, USD 35 each, no real payments. You join a queue, an operator admits you, you reserve a seat for two minutes and then you buy it. The lab answers one question: what happens when a client with a valid session calls the purchase endpoint directly, without waiting in line?

Core evidence: an authenticated client that calls `/purchase` directly, without queue or reservation, gets `409 NO_VALID_RESERVATION` and nothing is written. The same happens through CloudFront, and a direct call that skips CloudFront gets `403 ORIGIN_NOT_ALLOWED`.

![SecureTickets architecture](docs/img/architecture.png)

## What is inside

| Path | What it is |
|---|---|
| `template.yaml` | AWS SAM stack: regional REST API (stage `lab`) with a Cognito authorizer, Lambda (Python 3.12), DynamoDB on-demand table, Cognito user pool, CloudWatch Logs |
| `edge.yaml` | Optional CloudFront distribution in front of the API, with an AWS WAF web ACL of CLOUDFRONT scope (must be deployed in us-east-1) |
| `waf.yaml` | Optional regional AWS WAF web ACL attached to the API stage |
| `src/` | Lambda handler (`app.py`) and pure business rules (`logic.py`) |
| `scripts/lab.py` | Operator commands: `direct-calls`, `demo`, `admit`, `create-user`, `waf-check`, `edge-check` |
| `scripts/mcp_server.py` | Local read-only MCP server with two tools: `list_seats` and `queue_status` |
| `tests/` | 24 offline tests: business rules, the real handler with an in-memory table, operator decisions and an MCP loopback |
| `docs/guide-es.md` | Full step by step guide in Spanish (PowerShell), with expected results and troubleshooting |

## What each layer decides

| Layer | Can decide | Does not know |
|---|---|---|
| AWS WAF at CloudFront | Requests per IP, headers, request patterns, before traffic reaches the Region | Whether the buyer waited in line |
| CloudFront | HTTPS at the edge, allowed methods, a secret header for the origin | Anything about business state (caching is off) |
| API Gateway with Cognito | That the JWT is valid | Which step of the flow the user is in |
| Lambda with DynamoDB | Queue, admission, reservation, owner, price, idempotency | Anything about the network |

## Requirements

- An AWS account you can use for testing, ideally a separate lab account with no real data. Do not use the root user.
- AWS CLI v2 (2.32 or later if you want `aws login`), AWS SAM CLI, Python 3.12.
- Permissions for CloudFormation, IAM roles, S3 (SAM artifacts), Lambda, API Gateway, Cognito, DynamoDB, CloudWatch and, for the optional phases, AWS WAF and CloudFront.
- A budget alert (for example USD 5 per month) before you deploy anything. It is an alert, not a hard limit.

The commands below are for Windows PowerShell. On macOS or Linux use `export VAR=value` and `.venv/bin/python` instead of `.\.venv\Scripts\python.exe`.

## Quick start

### 1. Prepare the shell

```powershell
$env:AWS_DEFAULT_REGION = "us-east-1"
$env:LAB_STACK = "secure-tickets-lab"
$env:LAB_EDGE_STACK = "secure-tickets-edge"

aws login --profile secure-lab        # or aws sso login, or any profile you already use
$env:AWS_PROFILE = "secure-lab"
aws sts get-caller-identity

py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r scripts/requirements.txt
& $py -m unittest discover -s tests -v   # expected: 24 tests OK, no AWS calls
```

These variables only exist in that PowerShell window. If you open a new one, set them again.

`botocore[crt]` is in the requirements because boto3 needs it to read `aws login` credentials.

### 2. Deploy the API

```powershell
sam validate --lint
sam build
sam deploy --stack-name secure-tickets-lab --region us-east-1 --resolve-s3 --capabilities CAPABILITY_IAM --confirm-changeset --save-params
```

Do not use `sam deploy --guided` here: the `OriginVerifySecret` parameter is NoEcho with an empty default, and guided mode keeps asking for it. Review the change set before you confirm. Every route must have the Cognito authorizer.

```powershell
$api = aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue | [0]" --output text
$apiId = aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs[?OutputKey=='ApiId'].OutputValue | [0]" --output text
$apiDomain = aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs[?OutputKey=='ApiDomain'].OutputValue | [0]" --output text
```

### 3. The core evidence: direct calls

```powershell
& $py scripts/lab.py direct-calls --evidence evidence/direct-calls.json
```

The script creates a temporary user with a random password (never printed) and tries seven shortcuts on an available seat:

| Case | Attempt | Expected |
|---|---|---|
| E1 | POST /purchase without joining the queue | 409 NO_VALID_RESERVATION |
| E2 | POST /reserve without joining the queue | 409 QUEUE_NOT_ADMITTED |
| E3 | POST /purchase with a client-chosen price and payment state | 400 INVALID_BODY |
| E4 | POST /queue (stays PENDING) | 200 |
| E5 | POST /purchase while PENDING | 409 NO_VALID_RESERVATION |
| E6 | POST /reserve while PENDING | 409 QUEUE_NOT_ADMITTED |
| E7 | GET /seats after the shortcuts | Seat still AVAILABLE |

The evidence file keeps only status codes and decisions, never tokens, users or URLs. `evidence/` is ignored by Git.

### 4. Full flow and concurrency

```powershell
& $py scripts/lab.py demo
```

Two temporary users are admitted and send two reservations for the same seat at the same time. Expected: one 200 and one 409, the loser cannot buy, the winner buys once (a retry returns the same `order_id`), and the seat ends as SOLD. If DynamoDB cancels both transactions, the script reports INCONCLUSIVE and retries once on another seat. Two 200 responses for one seat is the only real failure.

Cancelled transactions are classified from DynamoDB `CancellationReasons`: `ConditionalCheckFailed` is a business conflict (409 STATE_CONFLICT), `TransactionConflict` alone is a retryable conflict (409 TRANSACTION_CONFLICT), and anything else is logged as UNEXPECTED and returns 500. Only reason codes are logged.

### 5. CloudFront and AWS WAF at the edge (optional, has a cost)

```powershell
$originSecret = & $py -c "import secrets; print(secrets.token_urlsafe(48))"
aws cloudformation deploy --template-file edge.yaml --stack-name $env:LAB_EDGE_STACK --region us-east-1 --parameter-overrides ApiDomain=$apiDomain OriginVerifySecret=$originSecret
$edge = aws cloudformation describe-stacks --stack-name $env:LAB_EDGE_STACK --query "Stacks[0].Outputs[?OutputKey=='EdgeUrl'].OutputValue | [0]" --output text

# Close the side door: redeploy the API with the same secret
sam deploy --parameter-overrides "OriginVerifySecret=$originSecret"
```

Never print `$originSecret` or include it in screenshots. The redeploy change set should show TicketFunction and TicketApi as Modify, with no replacement.

```powershell
& $py scripts/lab.py create-user --username mcp-lab
& $py scripts/lab.py edge-check --username mcp-lab
& $py scripts/lab.py direct-calls --via edge --evidence evidence/direct-calls-edge.json
```

| edge-check | Expected |
|---|---|
| Normal request through CloudFront | 200 |
| WAF test header through CloudFront | 403 (edge WAF) |
| Purchase without reservation through CloudFront | 409 NO_VALID_RESERVATION |
| Direct call to the regional endpoint with a valid JWT | 403 ORIGIN_NOT_ALLOWED |

The edge web ACL has two rules: `EdgeLabProof` blocks one exact test header, and `EdgeRateLimit` blocks an IP after 100 requests in 60 seconds.

The regional WAF (`waf.yaml`, phase 6 of the guide) is optional. If you put CloudFront in front, the edge WAF is the one that sees the real client IP.

### 6. Local MCP server (optional)

```powershell
$env:LAB_API_URL = $edge   # or $api if you skipped step 5
$env:LAB_ID_TOKEN = & $py scripts/get_id_token.py --username mcp-lab
& $py scripts/mcp_smoke.py
Remove-Item Env:LAB_ID_TOKEN
Remove-Item Env:LAB_API_URL
```

The MCP server runs locally over stdio and only exposes read-only tools. There are no purchase, admission or payment tools for an agent.

## Cost

AWS WAF pricing changes on February 1, 2027:

- Until January 31, 2027: USD 5 per web ACL and USD 1 per rule per month, prorated by the hour, plus USD 0.60 per million requests.
- From February 1, 2027: USD 0.01 per hour for each resource protected by a web ACL, plus USD 0.60 per million inspected requests.

CloudFront pay-as-you-go includes a monthly free tier of 1 TB and 10 million requests. API Gateway, Lambda, DynamoDB, Cognito and CloudWatch cost cents for a few dozen requests. These figures are not a quote: check [AWS WAF pricing](https://aws.amazon.com/waf/pricing/) and [CloudFront pricing](https://aws.amazon.com/cloudfront/pricing/), and delete everything the same day.

## Clean up

```powershell
aws cloudformation delete-stack --stack-name $env:LAB_EDGE_STACK --region us-east-1
aws cloudformation wait stack-delete-complete --stack-name $env:LAB_EDGE_STACK --region us-east-1
aws cloudformation delete-stack --stack-name secure-tickets-waf      # only if you deployed it
aws cloudformation wait stack-delete-complete --stack-name secure-tickets-waf
sam delete --stack-name $env:LAB_STACK --region us-east-1
```

The edge stack takes a few minutes because CloudFormation disables the distribution first (about 4 minutes in my test run). Do not delete the `aws-sam-cli-managed-default` bucket if other projects use it. Check Billing over the next days.

## Limitations

- This is an educational prototype, not production code.
- The origin secret is visible to anyone who can read the distribution or the Lambda configuration. NoEcho only hides it in CloudFormation. In production, keep it in AWS Secrets Manager and rotate it.
- A direct call without a token gets 401 from API Gateway; with a token it reaches Lambda and gets 403. It never touches DynamoDB, but it still invokes services. A regional WAF rule that requires the header would stop it earlier.
- Rate limiting per IP cannot tell people or agents apart.
- The queue is simulated and the operator admits users with IAM. Cognito uses USER_PASSWORD_AUTH for the lab only; use OAuth with PKCE, scopes and MFA in a real system.
- Deploy only in your own account. Do not point these scripts at third-party APIs.

## Status

24 offline tests pass and the templates pass cfn-lint. Tested end to end in us-east-1 on December 29, 2026 with Windows PowerShell, AWS SAM CLI 1.176 and Python 3.12. See [CHANGELOG.md](CHANGELOG.md).

## References

- [OWASP API6:2023 Unrestricted Access to Sensitive Business Flows](https://api-security.owasp.org/editions/2023/en/0xa6-unrestricted-access-to-sensitive-business-flows/)
- [Using managed origin request policies](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-origin-request-policies.html)
- [Using managed cache policies](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-cache-policies.html)
- [Adding custom headers to origin requests](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/add-origin-custom-headers.html)
- [Introducing AWS WAF simplified pricing](https://aws.amazon.com/blogs/security/introducing-aws-waf-simplified-pricing/)
- [DynamoDB TransactionCanceledException](https://docs.aws.amazon.com/botocore/latest/reference/services/dynamodb/client/exceptions/TransactionCanceledException.html)

Architecture icons from the official AWS Architecture Icons set (npm package aws-icons).

## License

[MIT](LICENSE)
