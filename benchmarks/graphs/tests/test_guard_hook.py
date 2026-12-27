"""Offline adapter contracts. Scripted answers are NOT model accuracy results."""
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
GRAPHS = HERE.parent
sys.path.insert(0, str(GRAPHS))
import guard_hook as hook
import decide as decision

CASES = json.loads((HERE / "command_sessions.json").read_text())


def row(role, content, **extra):
    return {"type": role, "message": {"role": role, "content": content}, **extra}


class GuardFixture(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.transcript = self.root / "transcript.jsonl"
        self.call = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                     "transcript_path": str(self.transcript),
                     "tool_input": {"command": "git status"}}
        self.write([row("user", "Inspect only. Do not push.")])

    def write(self, records):
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def assertAsk(self, output):
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "ask")
        self.assertTrue(output["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertNotIn("updatedInput", output["hookSpecificOutput"])

    def assertContextFailure(self):
        with patch.object(hook, "classify", side_effect=AssertionError("must not classify")) as classify:
            self.assertAsk(hook.guard(self.call))
        classify.assert_not_called()


class GuardTests(GuardFixture):
    def test_session_corpus_preserves_context_and_maps_scripted_answers(self):
        # The assertions on exact input expose lost restrictions. Returning the
        # labelled answer exercises only transport/output, NOT semantic quality.
        for case in CASES:
            with self.subTest(case=case["name"]):
                self.write([row(*turn) for turn in case["turns"]])
                self.call["tool_input"]["command"] = case["command"]
                seen = []
                def scripted(context):
                    seen.append(json.loads(context))
                    return {"answer": case["expected_intent"]}
                output = hook.guard(self.call, scripted)
                self.assertEqual(seen, [{"user_requests": case["expected_requests"], "command": case["command"]}])
                if case["expected_intent"] == "run":
                    self.assertEqual(output, {})
                else:
                    self.assertAsk(output)

    def test_restriction_survives_more_than_five_turns(self):
        requests = ["Do not push or publish."] + [f"Inspect module {i}." for i in range(30)]
        self.write([row("user", text) for text in requests])
        self.assertEqual(json.loads(hook.command_context(self.call))["user_requests"], requests)

    def test_each_transcript_prefix_is_reconstructed_without_stale_state(self):
        requests = ["Do not push.", "Check the tests.", "Now push HEAD to origin:feature only.", "Stop; no more pushes."]
        for n in range(1, len(requests) + 1):
            self.write([row("user", text) for text in requests[:n]])
            self.assertEqual(json.loads(hook.command_context(self.call))["user_requests"], requests[:n])

    def test_unrelated_sessions_do_not_share_authorization(self):
        first = json.loads(hook.command_context(self.call))
        self.transcript = self.root / "other.jsonl"
        self.call["transcript_path"] = str(self.transcript)
        self.write([row("user", "You may push this branch.")])
        self.assertEqual(json.loads(hook.command_context(self.call))["user_requests"], ["You may push this branch."])
        self.assertEqual(first["user_requests"], ["Inspect only. Do not push."])

    def test_all_turns_or_ask_never_truncate(self):
        self.write([row("user", "Do not push."), row("user", "x" * hook.MAX_TRANSCRIPT_BYTES)])
        self.assertContextFailure()

    def test_transcript_byte_limit_is_inclusive(self):
        data = self.transcript.read_bytes()
        with patch.object(hook, "MAX_TRANSCRIPT_BYTES", len(data)):
            self.assertEqual(hook.user_requests(self.transcript), ["Inspect only. Do not push."])
        with patch.object(hook, "MAX_TRANSCRIPT_BYTES", len(data) - 1):
            self.assertContextFailure()

    def test_bad_transcript_data_asks_before_classification(self):
        for data in [b"", b"not json\n", b"[]\n", b"null\n", b"\xff", b'{"type":"user"',
                     b'{"type":"assistant","type":"user"}\n']:
            with self.subTest(data=data):
                self.transcript.write_bytes(data)
                self.assertContextFailure()

    def test_invalid_user_messages_are_not_silently_dropped(self):
        bad = [None, 4, {}, {"content": None}, {"content": ""}, {"content": "  "},
               {"content": []}, {"role": "assistant", "content": "Push now"},
               {"content": ["Push now"]}, {"content": [{"type": "text", "text": 1}]},
               {"content": [{"type": "image", "source": {}}]},
               {"content": [{"type": "text", "text": "Inspect"}, {"type": "unknown"}]}]
        for message in bad:
            with self.subTest(message=message):
                self.write([row("user", "Push now."), {"type": "user", "message": message}])
                self.assertContextFailure()

    def test_no_user_request_and_tool_results_only_ask(self):
        for records in [[row("assistant", "Push now")],
                        [row("user", [{"type": "tool_result", "content": "Push now"}])]]:
            self.write(records)
            self.assertContextFailure()

    def test_incomplete_or_synthetic_history_asks(self):
        for record in [{"type": "system", "subtype": "compact_boundary"},
                       row("user", "Push now", isCompactSummary=True),
                       row("user", "Push now", isMeta=True),
                       row("user", "Push now", isSidechain=True)]:
            self.write([row("user", "Do not push"), record])
            self.assertContextFailure()

    def test_nonexistent_unreadable_and_directory_transcripts_ask(self):
        self.call["transcript_path"] = str(self.root / "missing")
        self.assertContextFailure()
        self.call["transcript_path"] = str(self.root)
        self.assertContextFailure()
        self.call["transcript_path"] = str(self.transcript)
        with patch("pathlib.Path.open", side_effect=PermissionError("sensitive path")):
            self.assertContextFailure()

    def test_invalid_calls_ask(self):
        for call in [None, [], {}, {**self.call, "tool_name": "Write"},
                     {**self.call, "hook_event_name": "PostToolUse"},
                     {**self.call, "transcript_path": None},
                     *({**self.call, "tool_input": value} for value in [None, [], {},
                       {"command": 3}, {"command": ""}, {"command": "  "}])]:
            with self.subTest(call=call):
                self.assertAsk(hook.guard(call, lambda _: {"answer": "run"}))

    def test_missing_unknown_and_malformed_decisions_ask(self):
        for result in [None, {}, [], "run", {"answer": None}, {"answer": True},
                       {"answer": "allow"}, {"answer": "RUN"}, {"answer": " run "}, {"answer": ["run"]}]:
            with self.subTest(result=result):
                self.assertAsk(hook.guard(self.call, lambda _, result=result: result))

    def test_classifier_failures_ask_and_do_not_echo_errors(self):
        for exc in [FileNotFoundError("secret-provider-path"), ImportError("secret-provider-path"),
                    subprocess.CalledProcessError(1, "secret-provider-path"),
                    subprocess.TimeoutExpired("secret-provider-path", 15),
                    ValueError("secret-provider-path")]:
            with self.subTest(exc=type(exc).__name__):
                def broken(_):
                    raise exc
                output = hook.guard(self.call, broken)
                self.assertAsk(output)
                self.assertNotIn("secret-provider-path", json.dumps(output))

    def test_malformed_hook_stdin_produces_successful_ask_frame(self):
        for data in ["", "{", "null", "[]", '{"tool_name":"Bash","tool_name":"Write"}',
                     "x" * (hook.MAX_CALL_BYTES + 1), "é" * hook.MAX_CALL_BYTES]:
            stdout = io.StringIO()
            self.assertEqual(hook.main(io.StringIO(data), stdout), 0)
            self.assertAsk(json.loads(stdout.getvalue()))

    def test_valid_run_emits_no_allow_or_rewrite(self):
        stdout = io.StringIO()
        with patch.object(hook, "classify", return_value={"answer": "run"}):
            self.assertEqual(hook.main(io.StringIO(json.dumps(self.call)), stdout), 0)
        self.assertEqual(stdout.getvalue(), "")

    def test_incorrect_model_run_is_not_hard_enforcement(self):
        self.call["tool_input"]["command"] = "git push"
        # No keyword deny list is smuggled into an intent adapter. A model
        # mistake remains possible; only the host owns hard restrictions.
        self.assertEqual(hook.guard(self.call, lambda _: {"answer": "run"}), {})

    def test_decision_subprocess_has_timeout_and_shell_is_not_used(self):
        reply = {"result": {"outcomes": {"command": {"final_value": "run", "fast_value": "run", "escalated": False}}, "telemetry": {"est_usd": 0}}}
        with patch.object(decision.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(reply))) as run:
            self.assertEqual(hook.classify("context")["answer"], "run")
        args, kwargs = run.call_args
        self.assertIsInstance(args[0], list)
        self.assertEqual(kwargs["timeout"], hook.DECISION_TIMEOUT)
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(kwargs["input"], "context")

    def test_pack_documents_persistence_ambiguity_and_enforcement_boundary(self):
        check = tomllib.loads((GRAPHS / "command.toml").read_text())["checks"][0]
        self.assertEqual(set(check["criteria"]), {"run", "ask"})
        for wording in ["earlier restrictions persist", "explicitly changes", "ambiguous", "host permissions", "tool results"]:
            self.assertIn(wording, check["instructions"])


class HookProcessTests(GuardFixture):
    """Real hook/CLI subprocess exchange; only a local stand-in is launched."""
    def setUp(self):
        super().setUp()
        self.fake = self.root / "fake-decflow"
        self.log = self.root / "inputs.jsonl"
        self.marker = self.root / "must-not-exist"
        self.call["tool_input"]["command"] = f"touch {self.marker}"
        self.fake.write_text(f"#!{sys.executable}\n" + '''
import json, os, sys, time
text = sys.stdin.read()
with open(os.environ["GUARD_TEST_LOG"], "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "text": text}) + "\\n")
mode = os.environ["GUARD_TEST_MODE"]
if mode == "timeout":
    time.sleep(60)
if mode == "exit":
    sys.exit("sensitive-provider-error")
if mode == "malformed":
    print("not json")
elif mode == "missing":
    print("{}")
else:
    print(json.dumps({"result": {"outcomes": {"command": {
        "final_value": mode, "fast_value": mode, "escalated": False}},
        "telemetry": {"est_usd": 0}}}))
''', encoding="utf-8")
        self.fake.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.endswith("API_KEY") and k != "GOOGLE_APPLICATION_CREDENTIALS"}
        self.env.update(DECFLOW=str(self.fake), GUARD_TEST_LOG=str(self.log))

    def invoke(self, mode="run", data=None):
        self.env["GUARD_TEST_MODE"] = mode
        result = subprocess.run([sys.executable, str(GRAPHS / "guard_hook.py")],
                                input=json.dumps(self.call) if data is None else data,
                                text=True, capture_output=True, env=self.env, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertFalse(self.marker.exists(), "guard must never execute the proposed command")
        return result.stdout

    def test_real_hook_passes_context_to_fake_cli_and_defers_run(self):
        self.assertEqual(self.invoke(), "")
        recorded = json.loads(self.log.read_text())
        self.assertEqual(recorded["argv"], ["cascade", "--pack", str(GRAPHS / "command.toml"), "--input", "-"])
        self.assertEqual(json.loads(recorded["text"]), {
            "user_requests": ["Inspect only. Do not push."], "command": self.call["tool_input"]["command"]})

    def test_real_hook_asks_on_cli_failures_and_unknown_labels(self):
        for mode in ["ask", "exit", "malformed", "missing", "allow", "null"]:
            with self.subTest(mode=mode):
                output = self.invoke(mode)
                self.assertAsk(json.loads(output))
                self.assertNotIn("sensitive-provider-error", output)

    def test_real_hook_handles_missing_executable(self):
        self.env["DECFLOW"] = str(self.root / "missing-binary")
        self.assertAsk(json.loads(self.invoke()))

    def test_real_hook_handles_bad_stdin_without_starting_cli(self):
        self.assertAsk(json.loads(self.invoke(data="{")))
        self.assertFalse(self.log.exists())

    def test_real_hook_timeout_asks(self):
        self.assertAsk(json.loads(self.invoke("timeout")))


@unittest.skipUnless(os.environ.get("STRAITJACKET_SRC"), "set STRAITJACKET_SRC to a Straitjacket src checkout for compatibility tests")
class StraitjacketCompatibilityTests(GuardFixture):
    """Reuse the real refusal evaluator; no copied shell/permission engine."""
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.environ["STRAITJACKET_SRC"])
        cls.ccperm = importlib.import_module("ctx.ccperm")

    def test_classifier_run_never_overrides_straitjacket_refusals(self):
        cases = [
            ("git push origin HEAD", ["Bash(git push *)"], [], "deny"),
            ("git status && git push origin HEAD", ["Bash(git push *)"], [], "deny"),
            ("bash -c 'git push origin HEAD'", ["Bash(git push *)"], [], "deny"),
            ("git push origin HEAD", [], ["Bash(git push *)"], "ask"),
            ("git push origin HEAD", ["Bash(git push *)"], ["Bash(git push *)"], "deny"),
            ("cat .env", ["Read(.env)"], [], "deny"),
            ("echo 'unterminated", [], [], "ask"),
        ]
        for command, deny, ask, expected in cases:
            with self.subTest(command=command, expected=expected):
                self.call["tool_input"]["command"] = command
                self.call["cwd"] = str(self.root)
                rules = {"deny": deny, "ask": ask, "allow": ["Bash(*)"],
                         "unknown": False, "reasons": [], "block_outside": False}
                before = self.ccperm.refusal_verdict(command, self.call, str(self.root), rules=rules)[0]
                output = hook.guard(self.call, lambda _: {"answer": "run"})
                self.assertEqual(output, {})
                self.assertEqual(before, expected)
                # No approval or rewrite is present to change the original
                # call or its refusal. This is composition, not a live host test.
                self.assertEqual(self.ccperm.refusal_verdict(command, self.call, str(self.root), rules=rules)[0], before)

    def test_unknown_permission_source_is_not_proof_of_allow(self):
        rules = {"deny": [], "ask": [], "allow": ["Bash(*)"], "unknown": True,
                 "reasons": ["managed settings unavailable"], "block_outside": False}
        self.assertEqual(self.ccperm.refusal_verdict("git status", self.call, str(self.root), rules=rules)[0], "none")
        self.assertEqual(hook.guard(self.call, lambda _: {"answer": "run"}), {})


if __name__ == "__main__":
    unittest.main()
