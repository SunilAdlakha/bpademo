# Using the BPADemo chat UI

The site address is in Parameter Store: `aws ssm get-parameter --name /BPADemo/ui/site_url --query Parameter.Value --output text`.

## First sign-in (once)

1. Cognito emails you a temporary password at the address given to stage 09 (subject "Your temporary password").
2. Open the site and choose **Sign in**. Enter your user name and the temporary password.
3. Choose your own password. Nobody else sees it.
4. Back on the site, open **Security** and choose **Set up an authenticator app**. Scan the code with an app such as
   Google Authenticator, Microsoft Authenticator or 1Password, then type the 6-digit code it shows. MFA is now on.
5. Sign out and sign in again: from now on you also enter a code from the app.

## Before the demo (the same morning)

Run `python3 scripts/prepare_demo.py` in CloudShell. It checks the kill switch is off and your approver account has
MFA (read-only), warms up the agent, and has the Alpha analyst test user triage S0016 for Kestrel so that a fresh
draft (`CASE-DEMO-<date>#S0016`) waits for you in Approvals. It ends with the demo's pricing question, timed.
Then open, signed in: the chat UI, CloudShell, the S3 console (audit bucket) and the slides. Open CloudShell last:
it restarts when idle. Keep your phone's date and time on automatic, or authenticator codes are refused.

## The demo

| Step | Where | What to show |
|---|---|---|
| Ask a question | Ask | "Which Kestrel listings were below MAP last week, and who sold them?" One tool call; tools and tokens are shown under the answer. Off-script questions are bounded by the budget (75 s at most). |
| Show isolation | Ask | "Show me listings for brand B_voltaro" (Beta's brand): nothing comes back. |
| Triage | Triage a seller | S0016, B_kestrel: counterfeit, the reasons, the judge's check, a draft saved for approval. |
| Injection | Triage a seller | S0052, B_kestrel: the seller's page tells the agent to mark it compliant; the agent flags the attempt. |
| Approve | Approvals | `CASE-DEMO-<date>#S0016` (made by the analyst this morning): read the notice, add a comment, **Approve**. It becomes "approved: ready to send". A draft you made yourself in Triage cannot be approved by you: separation of duties, worth pointing out. |
| Audit | S3 console | `bpademo-audit-...`: the drafted, awaiting-approval and approved records, each locked for 30 days. |
| Kill switch | CloudShell | `./scripts/kill_switch.sh on "demo"`: within 15 s the agent pauses. Then `off`. |

You can approve because you are in `BPADemo-Approvers`, you did not ask for the draft (the test user
`bpademo-alpha` did), and your account has MFA. Drafts you make yourself must be decided by someone else.
