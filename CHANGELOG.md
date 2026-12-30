# Changelog

## v0.2.1 (2026-12-30)

Fixes found while running the lab end to end on Windows PowerShell.

- `botocore[crt]` added to `scripts/requirements.txt`, so boto3 can read `aws login` credentials.
- Offline tests no longer depend on the local AWS profile or session (fake credentials, isolated config files).
- The guide uses a non-guided `sam deploy` command, because guided mode loops on the NoEcho `OriginVerifySecret` prompt.
- `demo` admits only its own temporary users (by Cognito `sub`), so a PENDING entry left by `direct-calls` no longer breaks it.
- Clear sign-in error in `waf-check` and `edge-check` when the user name or password is wrong.
- `waf-check` and `edge-check` print a short seat inventory.
- Guide: expected redeploy change set (TicketFunction and TicketApi, Modify, no replacement) and the real edge stack delete time.
- 24 offline tests.

## v0.2 (2026-12-29)

- DynamoDB `CancellationReasons` are classified: `ConditionalCheckFailed` returns 409 STATE_CONFLICT, `TransactionConflict` alone returns 409 TRANSACTION_CONFLICT, anything else is logged as UNEXPECTED and returns 500. Only reason codes are logged.
- Concurrency test reports INCONCLUSIVE when DynamoDB cancels both reservations, retries once on another seat and only fails on two successful reservations for one seat.
- New `direct-calls` command (cases E1 to E7): direct purchase without queue or reservation returns 409 and writes nothing.
- New `edge.yaml`: CloudFront in front of API Gateway (CachingDisabled, AllViewerExceptHostHeader, origin path /lab, HTTPS only, TLSv1.2) with a CLOUDFRONT-scope AWS WAF web ACL in us-east-1.
- Origin custom header `x-origin-verify` checked by Lambda in constant time: direct calls that skip CloudFront get 403 ORIGIN_NOT_ALLOWED.
- Architecture diagram with official AWS icons.
