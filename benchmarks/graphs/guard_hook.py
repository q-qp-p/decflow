#!/usr/bin/env python3
"""Advisory Claude Code command guard; the host owns permission enforcement.

In .claude/settings.json (set the host hook timeout above 15 seconds):
  {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 benchmarks/graphs/guard_hook.py", "timeout": 20}]}]}}

``run`` means no objection, never ``permissionDecision: allow``. This keeps
native deny/ask rules and sandbox policy in force, as in Straitjacket's
Claude Code permission adapter. Unknown context or decisions ask the user.
"""
import json
import sys
from pathlib import Path

MAX_CALL_BYTES = 64 * 1024
MAX_TRANSCRIPT_BYTES = 1024 * 1024
DECISION_TIMEOUT = 15


def read_json(text):
    """Reject duplicate keys rather than guess which permission text wins."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=unique)


def user_requests(path):
    """All available user text, in order; never silently keep only a suffix.

    Tool results share the user envelope in Claude's transcript, but cannot
    authorize commands. Non-text user content is unsupported, so it asks.
    Compaction can remove persistent restrictions; it also asks.
    """
    with Path(path).open("rb") as transcript:
        data = transcript.read(MAX_TRANSCRIPT_BYTES + 1)
    if len(data) > MAX_TRANSCRIPT_BYTES:
        raise ValueError("transcript exceeds context bound")
    requests = []
    for line in data.decode("utf-8").splitlines():
        if not line.strip():
            continue
        row = read_json(line)
        if not isinstance(row, dict):
            raise ValueError("invalid transcript record")
        if row.get("subtype") == "compact_boundary" or row.get("isCompactSummary"):
            raise ValueError("compacted history")
        if row.get("isSidechain"):
            raise ValueError("branched history")
        if row.get("type") != "user":
            continue
        message = row["message"]
        if not isinstance(message, dict) or message.get("role", "user") != "user":
            raise ValueError("invalid user message")
        if row.get("isMeta"):
            raise ValueError("synthetic user message")
        content = message["content"]
        if isinstance(content, str):
            text = content
        elif isinstance(content, list) and content:
            parts = []
            for block in content:
                if not isinstance(block, dict):
                    raise ValueError("invalid content block")
                if block.get("type") == "tool_result":
                    continue
                if block.get("type") != "text" or not isinstance(block.get("text"), str):
                    raise ValueError("unsupported user content")
                parts.append(block["text"])
            if not parts:
                continue
            text = "\n".join(parts)
        else:
            raise ValueError("invalid user content")
        if not text.strip():
            raise ValueError("empty user request")
        requests.append(text)
    if not requests:
        raise ValueError("no user requests")
    return requests


def command_context(call):
    if not isinstance(call, dict) or call.get("hook_event_name") != "PreToolUse" or call.get("tool_name") != "Bash":
        raise ValueError("expected a Bash PreToolUse call")
    command = call["tool_input"]["command"]
    if not isinstance(command, str) or not command.strip():
        raise ValueError("expected a command string")
    path = call["transcript_path"]
    if not isinstance(path, str) or not path:
        raise ValueError("expected a transcript path")
    return json.dumps({"user_requests": user_requests(path), "command": command}, ensure_ascii=False)


def classify(context):
    # Lazy import keeps import errors inside the same ask-on-failure boundary.
    from decide import decflow
    return decflow("command", context, timeout=DECISION_TIMEOUT)


def ask(reason):
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask",
        "permissionDecisionReason": f"decflow: {reason}",
    }}


def guard(call, decide=None):
    try:
        result = (decide or classify)(command_context(call))
        if result["answer"] == "run":
            return {}  # no approval: leave native permissions untouched
        if result["answer"] == "ask":
            return ask("this may go further than the request")
    except Exception:
        pass
    return ask("context or intent decision unavailable; confirm this command")


def main(stdin=None, stdout=None):
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    try:
        data = stdin.read(MAX_CALL_BYTES + 1)
        if len(data.encode("utf-8")) > MAX_CALL_BYTES:
            raise ValueError("hook input exceeds bound")
        output = guard(read_json(data))
    except Exception:
        output = ask("invalid hook input; confirm this command")
    if output:
        print(json.dumps(output), file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
