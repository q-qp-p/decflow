# Offline command guard regressions

This suite tests the Claude Code hook adapter, not model accuracy. It makes
no inference requests and does not execute any proposed command.

```sh
python3 -m unittest discover -s benchmarks/graphs/tests -v
```

Only Python 3.11+ and its standard library are needed. CI runs this command
before the existing ADK/LangGraph tests. The corpus contains 20 hand-labelled
sessions. Each case asserts the exact chronological user context given to a
scripted classifier and the corresponding hook output. Those labels are a
future semantic evaluation set, not answers measured from Decflow.

| Boundary | Offline coverage |
| --- | --- |
| Persistent restrictions | No push/publish, inspect only, no installation, no inference charges; 31 user turns; growing prefixes; separate sessions |
| User content | Plain strings and multiple text blocks; structured follow-ups and explicit changes in permission |
| Authorization | Ambiguous assent, scoped changes, revocation, surviving restrictions, quoted instructions and instructions inside commands |
| Untrusted content | Assistant plans and tool results cannot grant permission; mixed text/tool-result envelopes retain only user text |
| Context failure | Missing/unreadable transcript, malformed JSON/UTF-8, duplicate keys, unsupported content, empty requests, compaction/summary, sidechain and synthetic user messages, size limits |
| Classifier failure | Missing executable, import/runtime exceptions, nonzero exit, malformed result, missing/unknown answer, actual 15-second subprocess timeout |
| Host protocol | Valid ask frames, exit zero on handled failures, empty stdout on run, no approval/rewrite, no sensitive exception text in output |

The hook passes all available user text rather than the last message or a
fixed number of turns. JSON preserves user-turn and command boundaries.
Tool-result bodies are excluded even when nested under a user message.
Unsupported user content asks rather than silently losing a restriction.
Context is bounded at 1 MiB of transcript bytes and 64 KiB of hook input;
exceeding either bound asks, without truncating to recent turns. Detected
compaction, summaries, synthetic messages and sidechains also ask. A summary
cannot prove which earlier restrictions remain active.

The command pack asks the model to retain earlier restrictions, accept only
explicit changes within their stated scope, and ask when authorization is
ambiguous. Assistant proposals are deliberately excluded; a bare “yes” that
needs one of those proposals to resolve its meaning should ask. Full user
history does not guarantee a correct model decision.

## Permission composition

| Intent result | Hook output | Authority |
| --- | --- | --- |
| `run` | Empty stdout | No objection; host still evaluates its permissions |
| `ask` | `permissionDecision: ask` | Ask the user through the host |
| Unknown/error | `permissionDecision: ask` | Context or decision unavailable |

This reuses Straitjacket's refusal-only composition: keep the original
command, never turn a model's `run` into host `allow`, never rewrite a
command around a host rule, and ask when the adapter cannot determine intent.
The original hook already omitted `allow`; the tests lock that behavior in.

Compatibility tests import the actual `ctx.ccperm.refusal_verdict` from a
separate Straitjacket checkout. No permission parser is copied or added as a
runtime dependency. They cover native deny/ask precedence, compound/nested
shell commands, secret-file restrictions and unparseable syntax. Set the
source directory explicitly; otherwise these optional tests are reported as
skipped:

```sh
STRAITJACKET_SRC=/absolute/path/to/straitjacket/src \
  python3 -m unittest discover -s benchmarks/graphs/tests -v
```

Reference inspected: Straitjacket commit
`485f48c3b6021ca8f41a70337215da9d1140e2db`, especially
[`ccperm.py`](https://github.com/vamsiramakrishnan/straitjacket/blob/485f48c3b6021ca8f41a70337215da9d1140e2db/src/ctx/ccperm.py)
and `claude_code_pre_tool_use_output` / `_internal_error_decision` in
[`hook.py`](https://github.com/vamsiramakrishnan/straitjacket/blob/485f48c3b6021ca8f41a70337215da9d1140e2db/src/ctx/hook.py).
This is offline composition with Straitjacket's evaluator, not a running
Claude Code permissions engine.

## What remains unqualified

- No live Claude Code session was run. Hook registration, prompt display,
  other hooks, managed permission precedence, cancellation, host timeout
  behavior and session resumption need separate host qualification.
- No model was called. The corpus does not establish multi-turn accuracy,
  false-positive rate, prompt-injection resistance, latency or inference cost.
  One test deliberately supplies an incorrect `run` to demonstrate this limit.
- Natural-language restrictions are model context, not hard policy. Enforce
  hard restrictions with the host's deny/ask rules, sandbox and credentials.
  This adapter cannot enforce one-use or time-bounded approval consumption.
- The adapter supports available linear transcript text. It cannot detect
  an unmarked missing prefix, authenticate transcript authorship, reconstruct
  arbitrary fork ancestry, or recover restrictions removed by compaction.
- It only assesses the Bash command string. Other tool arguments and tools
  stay under host permissions. Arbitrary scripts' effects are not proven.
- An internal timeout cannot guarantee a response after the host kills the
  hook. Configure the host timeout above 15 seconds; the example uses 20.

The December 25 command benchmark (235/240) used independent single-turn
items. Its cached results remain historical evidence for that configuration.
The command pack has changed; those numbers do not qualify this revision or
its multi-turn behavior. The paid `benchmarks/graphs/run.py` is intentionally
not invoked by these regressions.
