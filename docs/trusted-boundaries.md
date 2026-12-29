# Trusted customer-service boundaries

The agent can request an action, but the backend decides whether that action is
valid. These checks remain necessary when a prompt, model, worker process, or
in-process guardrail fails.

## Identity and sessions

- API Gateway verifies the Cognito token. The BFF requires verified `iss`, `sub`,
  and `custom:customer_id` authorizer claims plus a bearer token. It hashes those
  claims together with the browser's UUID conversation ID to select the Runtime
  session. Two users choosing the same UUID receive different sessions. Missing
  IDs are rejected; there is no shared `default` session. This changes the session
  namespace, so existing browser conversations start a fresh Runtime session after
  deployment.
- Gateway's `CUSTOM_JWT` authorizer validates tokens before the interceptor reads
  their claims. The interceptor is a decoder, not a JWT signature verifier. It
  overwrites caller-supplied `_authenticated_customer_id` and short-circuits tool
  calls when the claim is missing, malformed, or blank.
- All customer-specific tools require that injected identity. Order tools require
  an exact match with a nonempty stored owner. An unowned record is not public.
  Database failures do not bypass ownership checks.
- The runtime, interceptor, and tool Lambdas are trusted IAM entrypoints. Do not
  grant untrusted callers direct invocation permission. Tools cannot distinguish
  a Gateway-injected argument from an argument supplied by an IAM caller who can
  bypass Gateway. Application checks do not replace IAM restrictions.

The shared checks ship in the `CustomerServiceChecks` Lambda layer. They contain
no secrets. Every deployed customer tool receives the layer through CDK.

## Returns and retries

The label backend independently checks the current order owner, exact order total,
positive finite money with no fractional cents, a total strictly below $500, a
valid purchase date within 30 elapsed days, and returned/cancelled status. Future
or missing dates are denied. Naive timestamps are treated as UTC. Canonical order
IDs reject alternate encodings such as `0123` and `123.0`.

Gateway still enforces the prerequisite eligibility-response event for the same
order. That event alone does not prove `eligible=true`. The label backend applies
the same eligibility function as the read tool, using authoritative order data.

The backend conditionally writes a `return_label` map on the existing Orders item
before generating the PDF. That single atomic write also checks that the owner,
amount, status, and date fields have not changed since validation. Only one caller
can reserve an order. No new table or index is required.

| State | Behavior |
| --- | --- |
| No reservation | Validate and conditionally reserve; then write the PDF and mark completed. |
| `PENDING` | Return 409; do not create another PDF or replace the token. |
| `COMPLETED` | Return the same label after checking ownership and amount. No new S3 upload. |

A completed label may be retrieved after the original return window closes. This
retrieves an existing artifact; it does not authorize another return. A new browser
session does not reset the reservation.

This sample creates a demo PDF and returns a placeholder URL. It does not buy a
carrier label, serve that URL, issue a refund, or implement receipt processing.
The legacy `issue-refund` source is not deployed or exposed through Gateway.

### Reconciling an interrupted operation

DynamoDB and S3 do not share a transaction. A timeout or error after reservation
leaves the operation `PENDING`, even if S3 accepted the upload. Automatic retries
must not clear it. This trades availability for duplicate prevention.

A trusted operator should inspect the stored token, object key, amount, timestamp,
and the S3 object/version history. If the expected PDF exists and is valid, mark
that same operation completed with a conditional update matching its token and
pending status. If no object exists, first establish that the original invocation
has terminated and that no upload is in flight. Then recover using the same
recorded token and object key. Do not delete the reservation merely because a
client received an error. An audited recovery tool is follow-up work.

This is one durable logical label operation per order, not a general guarantee of
exactly-once execution across services. Replacing or deleting the order or its
reservation removes that protection. Operational data writers and cleanup jobs
must preserve these fields. Label artifacts also remain subject to bucket
lifecycle expiration.

## Logs and tests

The interceptor and order lookup do not log input events or JWTs. The Runtime
launcher does not copy worker stderr into CloudWatch. Error handlers return generic
messages and log exception class names instead of exception text. This does not
redact SDK tracing or other logging configured outside these paths.

Run the full regression suite without AWS credentials:

```bash
python -m pip install -r agent/requirements.txt -r cdk/requirements.txt -r tests/requirements.txt
AWS_EC2_METADATA_DISABLED=true OTEL_SDK_DISABLED=true python -m pytest -q tests
```

DynamoDB and S3 tests run against Moto. The infrastructure test synthesizes CDK
with a fixture S3 Runtime artifact to verify layer attachment and scoped database
permissions. It does not build or execute the ARM64 Box bundle. GitHub Actions runs
this suite on pull requests.

Before deploying, install Lambda dependencies, run the real Docker-based CDK
synth/diff, and inspect the deployment changes. In an isolated AWS environment,
verify actual Gateway JWT rejection and interceptor short-circuiting, cross-user
session separation, normal order lookup, denied returns, concurrent duplicate
requests, and recovery after an interrupted upload. Local tests do not establish
these managed-service integration behaviors.

For an additional static IAM check, run:

```bash
uvx iam-policy-autopilot@latest generate-policies tool-lambdas/return-label-generator/lambda_function.py tool-lambdas/shared/python/customer_service.py --service-hints dynamodb s3 --pretty
```

Autopilot 0.4.0 identified the new `UpdateItem` operation in this change, but did
not resolve the shared helper's `GetItem` or the S3 transfer helper. Treat its
output as a partial baseline, not a complete deployment policy. CDK retains
`GetItem` and adds `UpdateItem` on the existing Orders table; the regression test
checks that grant. No generated wildcard policy is deployed.
