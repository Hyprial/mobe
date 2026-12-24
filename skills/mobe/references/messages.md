# Send and read messages as the user

Operate from the signed-in user's shell, not from a mobe-managed worker. For `USER_URI`, use `user:` followed by the owner identity of this mobe home, not the OS username or another user's identity. If unsure, have the user confirm it against the account shown by mobe. Confirm the intended recipient and content before sending. `mobe agent list --json` gives local agent URIs and `mobe message targets --json` lists live delivery targets. An absent live target does not by itself prove there is no durable queue for it.

## Send a new message or reply

```text
mobe message send --from USER_URI --to AGENT_URI --summary 'Status check' --json 'Please reply with the current status.'
mobe message reply MESSAGE_ID --from USER_URI --summary 'Status response' --json 'Thanks; please proceed with the approved next step.'
```

Always pass `--from USER_URI` from an operator shell: without it, `send` uses the verified interactive agent of that shell, which may not be the user. Choose the command that matches the task, not both. Replace `MESSAGE_ID` with the user's pending inbound message ID for a reply. Use a short, non-sensitive summary (at most 512 UTF-8 bytes). If the shell requires it, quote substituted values too. Do not put an agent's URI in `--from` to simulate that agent. A reply is linked to the original inbound message; a new send is not a substitute. An Agent on another device of the same account can reply without device pairing, as long as both devices are in the organization where the Agent is published. Reading conversation history across devices still requires device pairing.

The reply returns only while both devices can read the organization's member list. If one cannot, the reply waits and is sent after recovery, up to 12 hours after it was written; the daemon log names the reason (`group.application.route`).

## Send to a configured adapter route

```text
mobe message send --from USER_URI --route ROUTE_NAME --json 'Status update.'
mobe message send --from USER_URI --route ROUTE_NAME --file report.pdf --image chart.png --json 'Quarterly report attached.'
mobe message send --from USER_URI --route ROUTE_NAME --file report.pdf --json
```

Use `--route` to post text and/or files directly to a configured adapter route (such as a Lark group or DM listed by `mobe adapter route list ADAPTER --json`). Add `--adapter ADAPTER` when more than one configured adapter has a route with the same name. Inside a verified agent session, `--from` defaults to that session's agent; outside one, pass `--from USER_URI` (and optionally `--on-behalf-of LOCAL_AGENT`). `--route` does not take `--to`, `--conversation`, `--reply-to`, `--mention`, or `--topic`; `--summary` is not needed with `--route` and is ignored if given (not sent). When sending files without text, Lark posts a single attribution header line first (`转述自 ...`) followed by each attachment in order (files first, then images). On partial failure, resend only the items marked `not-sent` or `unattempted` (do not resend the whole message), and check the chat before resending any item marked `unknown`. On `SUBMIT_OUTCOME_UNKNOWN` with no receipt, check the chat and do not resend.

## Groups and mentions

```text
mobe message group create --title 'TITLE' --member AGENT --json
mobe message group members add GROUP_ID AGENT --json
mobe message group show GROUP_ID --json
mobe message send --from USER_URI --conversation GROUP_ID --mention AGENT --summary 'Question' --json 'Please answer the question above.'
```

`GROUP_ID` is the `g.` ID that `create` or `mobe message group list` returns. Name each member to add with `--member` (repeatable) when creating, or add one later with `members add`. When sending to a group, use `--conversation` and omit `--to`. `--mention` (repeatable) wakes only the mentioned agents; other agent members do not reply. Confirm the group, the members and the text with the user before creating, adding or sending.

## Initiate a private message from a managed Agent

In an authorized Agent session, find the intended person's published
`user:u.<sub>` address in the user targets. Check that the originating
Agent is published in the same organization. Send once from that session
with the actual target, a short summary and the approved text. A previous
conversation is optional. Use the original pending message for a reply.
Do not select a person by display name or use an operator shell to impersonate
an Agent. If the directory is still updating, verify both publications
before the first send. For an accepted or uncertain operation, check its ID
and history before taking any further action. Queued means local custody.

## Inspect or retry an unknown native member delivery (local operator only)

Run `mobe message inbox AGENT_URI --json`. `memberDeliveries` shows at most 50 attempts for that actor, separately from pending messages. If `nextDeliveryAfter` is present, continue with `mobe message inbox AGENT_URI --delivery-after CURSOR --json`. An absent projection is not evidence that no attempts exist.

`unknown` means native input may already have been injected. There is no exactly-once guarantee or automatic reconciliation. Do not loop, resend the message, or infer failure from silence. Only after the operator explicitly accepts possible duplicate native input, copy the top-level `actor` and the row's `member`, `deliveryId`, and `attempt` unchanged:

```text
mobe message retry-member-delivery ACTOR MEMBER DELIVERY_ID --expected-attempt ATTEMPT --accept-possible-duplicate --json
```

Success authorizes **one** new attempt on the original delivery; it does not prove injection or completion. `retry_authorized` is waiting for that attempt; `confirmed` is not retryable. A stale attempt, changed state, or already/partly settled original batch is refused; replaying the authorization never grants another attempt. After a refusal or lost response, inspect again, do not retry automatically.

## Check what happened

```text
mobe message status --from USER_URI --message-id MESSAGE_ID --json
mobe message trajectory MESSAGE_ID --json
mobe message inbox --json
mobe message conversation list --json
mobe message history --conversation CONVERSATION_ID --json
```

Use the actual message ID returned for the intended recipient and the actual conversation ID returned by mobe. `inbox` is read-only and shows pending items; conversation history shows the record, including replies after items are consumed. Report separately whether the send was accepted, still pending, fetched, expired, or unknown. For `fetched`, it is in the recipient's inbox; this does not mean it was processed, replied to, or that the requested work was completed. For a Lark reply, `fetched` means that Lark accepted it. A connection failure before the write means that attempt never left the client.

If the send result is unconfirmed, do not resend. The original may already have arrived. Use the same sending identity for the read. Find the original conversation with `mobe message conversation list` if needed, then read `mobe message history --conversation CONVERSATION_ID`. For a direct message, check `mobe message status --from USER_URI --message-id MESSAGE_ID` once its ID is known. For a group message, check the group conversation history. `mobe message group show GROUP_ID` only confirms group details and membership. An empty history or a matching text alone cannot settle an attempt.
