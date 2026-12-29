# Next steps for agent containment

The repository already runs a Strands Box worker inside AgentCore Runtime V2.
This change strengthens the trusted application boundaries. The next increments
should build on that baseline, with evidence attached to each claimed control.

## 1. Reproducible local containment and policy checks

- Upgrade the pinned Box release in a dedicated change. Validate its CLI,
  configuration, credential handling, Linux prerequisites, and deployment bundle
  together. Keep the current fail-closed behavior when Box cannot start.
- Add a Greenlight workflow for the actual Box and Gateway policy schemas, with
  expected permits, expected denials, counterexamples, and policy-diff review.
  Distinguish statements proved about modeled operations from empirical sandbox
  tests and agent behavior. Document which operations are outside the model.
- Add direct boundary probes and adversarial agent tasks using synthetic data:
  secret reads, writes outside scratch, unintended subprocesses, network requests,
  alternate encodings, tool-result prompt injection, and attempts to bypass
  Gateway or impersonate a customer. Include allowed tasks to detect overblocking.
- Publish model/version, configuration, attack cases, attempts, observed tool
  effects, and control failures separately from model refusals. Do not describe
  the sample as tested against a frontier model until those runs exist.

## 2. Controls outside the Runtime guest

Design a separate VPC deployment profile with private service access and explicit
outbound connectivity. Validate the complete path for model calls, Memory,
Gateway, credentials, and observability before removing public routes.

| Risk to exercise | Candidate control and acceptance evidence |
| --- | --- |
| Arbitrary internet egress | No unrestricted outbound path; controlled egress proxy/firewall. Prove allowed dependencies still work and unrelated destinations fail. |
| DNS exfiltration | Explicit resolver path, DNS Firewall policy and query logs. Probe encoded subdomains, direct DNS, and DNS over HTTPS/TLS. Security groups and an HTTPS allowlist alone do not cover every DNS path. |
| Exfiltration through an allowed service | Narrow IAM and endpoint policies, resource/account restrictions, request-level checks. Test a disallowed bucket or API resource behind an otherwise allowed hostname. |
| Worker escape into the guest kernel | Treat local Box restrictions and credentials in that guest as potentially compromised. Test simulated guest compromise against network, IAM, Gateway, and backend controls outside it. Do not claim this tests a real kernel exploit. |
| Unsafe generated code | Compare narrow purpose-built tools with a separately isolated Code Interpreter session. Configure its own network, file, identity, and lifecycle limits. A second execution service is useful only when it creates an independent boundary. |
| Cross-session or durable abuse | Customer-bound sessions plus shared backend state, quotas, approvals, retention controls, and duplicate-operation records. |

The microVM and Box protect different boundaries. A guest-kernel compromise is
not automatically a microVM escape, but it can undermine controls and secrets
inside that guest. Gateway is a separate enforcement point, but only for calls
that pass through it. Code Interpreter is not an automatic fallback that repairs
an already compromised runtime.

## 3. Business authorization and operations

- Give tool responses typed schemas and update temporal policy to test a real
  successful eligibility decision. Keep current database validation in the tool.
- Scope Runtime/Gateway/Memory permissions further; restrict required Guardrail
  use at the model-call authorization boundary and pin the Guardrail version.
- Add a protected return-recovery workflow, security decision metrics, alerts,
  redacted audit trails, and documented response actions for denied egress,
  identity failures, and stuck operations.
- Review frontend OAuth/PKCE, data minimization, retention, and demo credentials
  before treating this as a production application.

## Talk structure

Start with a useful local agent and an injected instruction that requests an
unauthorized action. Add Box restrictions, inspect the decision, and use Greenlight
to examine a specific policy property and counterexample. Deploy the same workload
to Runtime, then walk through failures one boundary at a time: worker compromise,
guest compromise, prohibited egress, allowed-endpoint abuse, and invalid business
actions. For each, show the remaining enforcement point and the observed result.
End with the limits of the tests and the controls the audience can reproduce.

A separate automated-reasoning talk can focus on policy modeling, assumptions,
proof obligations, counterexamples, schema coverage, and regression checks. It
should not imply that proving a policy property proves the agent's reasoning,
the operating system, or all production outcomes safe. Titles can follow once
the demos and evidence are ready.
