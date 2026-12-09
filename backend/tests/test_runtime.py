"""Lifecycle tests for InterviewRuntime with a fake room/session (no LiveKit server needed)."""

import asyncio
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent  # noqa: E402

_real_sleep = asyncio.sleep  # setUp patches asyncio.sleep to skip real delays
from interview_fsm import InterviewFSM, Phase, read_trace  # noqa: E402
from orchestrator import InterviewOrchestrator  # noqa: E402


class FakeHandle:
    def __init__(self, task=None):
        self.task = task

    async def wait_for_playout(self):
        if self.task is not None:
            await self.task
        await asyncio.sleep(0)


class FakeSession:
    def __init__(self):
        self.replies = []
        self.interrupts = 0
        self.history = types.SimpleNamespace(messages=[])

    async def start(self, room, agent):
        pass

    def generate_reply(self, **kwargs):
        self.replies.append(kwargs)
        return FakeHandle()

    def interrupt(self, force=False):
        self.interrupts += 1

    def say(self, text, allow_interruptions=True, add_to_chat_ctx=True):
        entry = {"say": text, "allow_interruptions": allow_interruptions}
        self.replies.append(entry)
        if isinstance(text, str):
            return FakeHandle()

        async def consume():  # a streamed reply: TTS would read it chunk by chunk
            parts = [c async for c in text]
            entry["say"] = "".join(parts).strip()
        return FakeHandle(asyncio.ensure_future(consume()))


class FakeStream:
    """Mimics livekit LLMStream: async-iterable chunks with .delta.content."""

    def __init__(self, text, gate=None):
        self.chunks = [text[i:i + 7] for i in range(0, len(text), 7)]
        self.gate = gate
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        await self.aclose()

    def __aiter__(self):  # one shared iterator, like LLMStream: a second loop continues
        if not hasattr(self, "_it"):
            self._it = self._gen()
        return self._it

    async def _gen(self):
        if self.gate is not None:
            await self.gate.wait()
        for c in self.chunks:
            await asyncio.sleep(0)
            yield types.SimpleNamespace(delta=types.SimpleNamespace(content=c))

    async def aclose(self):
        self.closed = True


class FakeLLM:
    """Scripted decision model. Each chat() call takes the next (text, gate) from the script."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    def chat(self, chat_ctx=None, **kw):
        self.calls.append(chat_ctx)
        item = self.script.pop(0) if self.script else "ADVANCE\nNoted."
        text, gate = item if isinstance(item, tuple) else (item, None)
        return FakeStream(text, gate)


class FakeRoom:
    def __init__(self, candidate="cand-1"):
        self.remote_participants = {"p1": types.SimpleNamespace(identity=candidate)}
        self.sent = []
        self.disconnected = False
        self.local_participant = types.SimpleNamespace(publish_data=self._publish)

    async def _publish(self, data, reliable=True, topic=""):
        self.sent.append(data.decode())

    async def disconnect(self):
        self.disconnected = True


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fsm = InterviewFSM(job_id="J1", room="R1")
        self.fsm.bind("sess-rt", trace_dir=self.tmp.name)
        for to in (Phase.WAITING_FOR_CANDIDATE, Phase.CONFIGURING, Phase.GREETING):
            self.fsm.transition_phase(to, "setup")
        self.room = FakeRoom()
        ctx = types.SimpleNamespace(room=self.room, proc=types.SimpleNamespace(userdata={}))
        orch = InterviewOrchestrator(candidate_id="cand-1", role_title="General", locale="en-US")
        self.rt = agent.InterviewRuntime(ctx, self.fsm, orch, "cand-1", "today's interview", engines={})
        self.sessions = []

        def build_session():
            s = FakeSession()
            self.sessions.append(s)
            return s

        self.rt._build_session = build_session
        self.rt._build_agent = lambda: types.SimpleNamespace(update_instructions=mock.AsyncMock())
        self.eval_patch = mock.patch.object(
            agent, "generate_evaluation_report",
            mock.AsyncMock(return_value=types.SimpleNamespace(overall_score=7)),
        )
        self.eval_mock = self.eval_patch.start()
        self.sleep_patch = mock.patch.object(agent.asyncio, "sleep", mock.AsyncMock())
        self.sleep_mock = self.sleep_patch.start()

    async def asyncTearDown(self):
        self.eval_patch.stop()
        self.sleep_patch.stop()
        self.tmp.cleanup()

    def phases(self):
        return [e["to"] for e in read_trace(self.fsm.path) if e["kind"] == "transition" and e["level"] == "phase"]

    def anomalies(self):
        return [e for e in read_trace(self.fsm.path) if e["kind"] == "anomaly"]

    async def test_greeting_reaches_interviewing(self):
        await self.rt.start(opening="greeting")
        self.assertEqual(self.fsm.phase, Phase.INTERVIEWING)
        first = self.sessions[0].replies[0]["say"]
        self.assertTrue(first.startswith("Hello, and welcome"))
        self.assertIn(self.rt.orchestrator.questions[0].question_text, first)

    async def test_session_error_recovers_in_process(self):
        await self.rt.start(opening="greeting")
        self.rt.session_alive = False
        await self.rt._after_close("error")
        self.assertEqual(self.phases()[-3:], ["FAILED", "RESUMING", "INTERVIEWING"])
        self.assertEqual(self.rt.recoveries, 1)
        self.assertEqual(self.fsm.attempt, 2)
        self.assertTrue(self.sessions[1].replies[0]["say"].startswith("Sorry about that"))
        self.assertEqual(self.anomalies(), [])
        self.eval_mock.assert_not_called()

    async def test_too_many_errors_end_with_evaluation(self):
        await self.rt.start(opening="greeting")
        for _ in range(agent.MAX_RECOVERIES):
            await self.rt._after_close("error")
        await self.rt._after_close("error")
        self.assertEqual(self.phases()[-3:], ["FAILED", "EVALUATING", "ENDED"])
        self.eval_mock.assert_called_once()

    async def test_no_recovery_when_candidate_gone(self):
        await self.rt.start(opening="greeting")
        self.room.remote_participants.clear()
        await self.rt._after_close("error")
        self.assertEqual(self.phases()[-3:], ["FAILED", "EVALUATING", "ENDED"])

    async def test_explicit_conclusion_order(self):
        await self.rt.start(opening="greeting")
        await self.rt.conclude(reason="explicit")
        self.assertEqual(self.phases()[-4:], ["CONCLUDING", "CLOSING_SPEECH", "EVALUATING", "ENDED"])
        self.assertIn("INTERVIEW_CONCLUDING", self.room.sent[0])
        self.assertIn("CONCLUSION_COMPLETED", self.room.sent[1])
        self.assertFalse(self.sessions[0].replies[-1]["allow_interruptions"])
        self.assertTrue(self.room.disconnected)
        self.assertEqual(self.anomalies(), [])

    async def test_conclude_twice_is_ignored(self):
        await self.rt.start(opening="greeting")
        await self.rt.conclude(reason="explicit")
        await self.rt.conclude(reason="explicit")
        self.eval_mock.assert_called_once()

    async def test_candidate_leaving_triggers_evaluation_once(self):
        await self.rt.start(opening="greeting")
        await self.rt._after_close("participant_disconnected")
        await self.rt.evaluate("job_shutdown")
        self.assertEqual(self.phases()[-2:], ["EVALUATING", "ENDED"])
        self.eval_mock.assert_called_once()

    async def test_failure_during_goodbye_resumes_into_conclusion(self):
        await self.rt.start(opening="greeting")
        self.fsm.transition_phase(Phase.CONCLUDING, "explicit")
        self.fsm.transition_phase(Phase.CLOSING_SPEECH, "closing_reply_requested")
        await self.rt._after_close("error")
        self.assertEqual(self.phases()[-7:], ["FAILED", "RESUMING", "INTERVIEWING", "CONCLUDING",
                                             "CLOSING_SPEECH", "EVALUATING", "ENDED"])

    # ------------------------------------------------ turn orchestration
    async def begin(self, *script):
        self.llm = FakeLLM(*script)
        await self.rt.start(opening="greeting")
        self.rt.engines["llm"] = self.llm
        self.s = self.sessions[0]
        self.s.replies.clear()

    async def settle(self):
        for _ in range(5):
            pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            if not pending:
                return
            await asyncio.gather(*pending, return_exceptions=True)

    def spoken(self):
        return [r["say"] for r in self.s.replies]

    def decisions(self):
        return [e["attrs"]["action"] for e in read_trace(self.fsm.path)
                if e["kind"] == "event" and e.get("name") == "decision"]

    def last_user_text(self, ctx):
        return [m for m in ctx.items if m.role == "user"][-1].text_content

    async def test_advance_streams_remark_then_next_question(self):
        await self.begin("ADVANCE\nKeeping the refill atomic in Redis makes sense.")
        self.rt.on_turn_committed("I would use a token bucket in Redis.")
        await self.settle()
        q2 = self.rt.orchestrator.questions[1].question_text
        self.assertEqual(self.spoken(), ["Keeping the refill atomic in Redis makes sense.", q2])
        self.assertEqual(self.rt.orchestrator.current_idx, 1)
        self.assertEqual(self.decisions(), ["ADVANCE"])
        self.assertEqual(self.anomalies(), [])

    async def test_paused_answer_is_stitched_into_one_decision(self):
        """Regression (session_dd6c2237): one answer with thinking pauses was judged as five answers."""
        await self.begin("ADVANCE\nTracing first is a sound way to find the failure.")
        fragments = ["So first I would look at the traces", "so that the team can have a look",
                     "so that they can fix it", "by diagnosing exactly where the issue is coming in."]
        for i, frag in enumerate(fragments):
            self.rt.on_turn_committed(frag)          # provisional EOT
            if i < len(fragments) - 1:
                self.rt.on_user_speech_start()       # candidate resumes inside the silence gate
        await self.settle()
        self.assertEqual(len(self.llm.calls), 1)
        self.assertEqual(self.last_user_text(self.llm.calls[0]), " ".join(fragments))
        self.assertEqual(self.decisions(), ["ADVANCE"])
        self.assertEqual(self.rt.orchestrator.current_idx, 1)   # advanced once: nothing skipped
        cand = [t.text for t in self.rt.orchestrator.transcript if t.speaker == "candidate"]
        self.assertEqual(cand, [" ".join(fragments)])

    async def test_gate_waits_for_late_stt_final(self):
        """Regression (session_5cad89ed): LiveKit committed before Moonshine delivered the last
        sentence; the tail became an 'answer' to the next question and cut the agent off."""
        await self.begin("ADVANCE\nToo early.", "ADVANCE\nA token bucket smooths the bursts.")
        self.rt._stt_hooked = True
        loop = asyncio.get_running_loop()
        self.rt.on_stt_final("I would queue the requests")
        self.rt.on_user_speech_end()                 # speech ended, its transcription is pending
        self.rt.on_turn_committed("I would queue the requests")   # LiveKit commits without the tail
        for _ in range(50):
            await _real_sleep(0)
        self.assertEqual(self.decisions(), [])       # gate holds: STT not settled
        self.assertEqual(self.rt.orchestrator.current_idx, 0)
        self.rt.on_stt_final("as a rate limiter so my llm doesn't get overwhelmed")  # 6 s late
        self.rt.on_stt_flushed(loop.time())          # flush requested after the speech: settled
        await self.settle()
        self.assertEqual(self.decisions(), ["ADVANCE"])
        self.assertEqual(self.last_user_text(self.llm.calls[-1]),
                         "I would queue the requests as a rate limiter so my llm doesn't get overwhelmed")
        self.assertEqual(self.spoken()[0], "A token bucket smooths the bursts.")
        self.assertEqual(self.rt.orchestrator.current_idx, 1)

    async def test_stale_flush_does_not_open_gate(self):
        await self.begin("ADVANCE\nNoted.")
        self.rt._stt_hooked = True
        loop = asyncio.get_running_loop()
        old_flush = loop.time()
        self.rt.on_stt_final("first part")
        await _real_sleep(0.01)
        self.rt.on_user_speech_end()
        self.rt.on_turn_committed("first part")
        self.rt.on_stt_flushed(old_flush)            # flush from before this speech ended
        for _ in range(50):
            await _real_sleep(0)
        self.assertEqual(self.decisions(), [])

    async def test_advance_speaks_one_line_then_next_question_from_list(self):
        await self.begin("ADVANCE\nStreaming the stages keeps the user informed.\nAnything after line 2 is ignored.")
        self.rt.on_turn_committed("I would stream the stages to the user.")
        await self.settle()
        q2 = self.rt.orchestrator.questions[1].question_text
        self.assertEqual(self.spoken(), ["Streaming the stages keeps the user informed.", q2])

    async def test_speech_during_gate_invalidates_inflight_evaluation(self):
        slow = asyncio.Event()
        await self.begin(("ADVANCE\nFirst half only.", slow), "ADVANCE\nUsing a queue avoids blocking.")
        self.rt.on_turn_committed("Heavy calls should be queued")
        for _ in range(200):                         # evaluation 1 is really in flight
            if self.llm.calls:
                break
            await _real_sleep(0)
        self.rt.on_user_speech_start()
        await _real_sleep(0)
        self.rt.on_turn_committed("so they don't block the loop.")
        slow.set()
        await self.settle()
        self.assertEqual(len(self.llm.calls), 2)
        self.assertEqual(self.last_user_text(self.llm.calls[1]),
                         "Heavy calls should be queued so they don't block the loop.")
        self.assertEqual(self.decisions(), ["ADVANCE"])
        self.assertEqual(self.spoken()[0], "Using a queue avoids blocking.")
        invalidated = [e for e in read_trace(self.fsm.path) if e.get("name") == "evaluation_invalidated"]
        self.assertEqual(invalidated[0]["attrs"]["reason"], "candidate_resumed")

    async def test_silence_gate_is_measured_from_last_speech(self):
        await self.begin("ADVANCE\nNoted.")
        loop = asyncio.get_running_loop()
        self.rt._speech_end = loop.time() - 1.0      # EOT fired 1 s after speech ended
        self.rt.on_turn_committed("answer")
        await self.settle()
        waits = [c.args[0] for c in self.sleep_mock.call_args_list if c.args]
        self.assertTrue(any(0.9 <= w <= 1.0 for w in waits), waits)  # ~1 s left, not 2 s more

    async def test_wait_keeps_listening_then_decides_without_wait(self):
        await self.begin("WAIT\n", "ADVANCE\nGood point about retries.")
        self.rt.on_turn_committed("There are two reasons, first")
        await self.settle()
        self.assertEqual(self.decisions(), ["WAIT", "ADVANCE"])
        system = self.llm.calls[1].items[0].text_content
        self.assertNotIn("WAIT when", system)
        self.assertEqual(self.rt.orchestrator.current_idx, 1)

    async def test_speech_after_wait_appends_to_same_answer(self):
        await self.begin("WAIT\n", "ADVANCE\nNoted.")
        gate = asyncio.Event()
        async def hold(*a):  # hold the 8 s WAIT timeout open; the 2 s gate passes
            if a and a[0] > agent.SILENCE_GATE_S:
                await gate.wait()
        self.sleep_mock.side_effect = hold
        self.rt._speech_end = asyncio.get_running_loop().time()
        self.rt.on_turn_committed("There are two reasons, first")
        for _ in range(50):
            await _real_sleep(0)
        self.assertEqual(self.decisions(), ["WAIT"])
        self.rt.on_user_speech_start()
        self.sleep_mock.side_effect = None
        self.rt.on_turn_committed("and second, retries.")
        await self.settle()
        self.assertEqual(self.last_user_text(self.llm.calls[-1]),
                         "There are two reasons, first and second, retries.")
        self.assertEqual(self.decisions(), ["WAIT", "ADVANCE"])

    async def test_probe_streams_followup_then_limit_forces_advance(self):
        max_probes = self.rt.orchestrator.questions[0].max_probes
        await self.begin(*(["PROBE\nWhat would you do if Redis went down?"] * (max_probes + 1)))
        for i in range(max_probes):
            self.rt.on_turn_committed(f"answer {i}")
            await self.settle()
        self.assertEqual(self.rt.orchestrator.current_idx, 0)
        self.assertEqual(self.spoken(), ["What would you do if Redis went down?"] * max_probes)
        self.assertEqual([m.role for m in self.llm.calls[-1].items][-2:], ["assistant", "user"])
        self.rt.on_turn_committed("final answer")
        await self.settle()
        self.assertEqual(self.rt.orchestrator.current_idx, 1)
        self.assertEqual(self.spoken()[-1], self.rt.orchestrator.questions[1].question_text)
        self.assertEqual(self.decisions()[-1], "ADVANCE_NO_REMARK")

    async def test_rephrase_uses_gemini_wording_or_repeats(self):
        await self.begin("REPHRASE\nIn simple words, what would you do first?", "REPHRASE\n")
        self.rt.on_turn_committed("Sorry, can you repeat that?")
        await self.settle()
        self.assertEqual(self.spoken()[-1], "In simple words, what would you do first?")
        self.rt.on_turn_committed("Once more please?")
        await self.settle()
        q1 = self.rt.orchestrator.questions[0].question_text
        self.assertEqual(self.spoken()[-1], f"Sure, here it is again. {q1}")
        self.assertEqual(self.rt.orchestrator.current_idx, 0)

    async def test_last_answer_gives_exactly_one_goodbye(self):
        n = len(self.rt.orchestrator.questions)
        await self.begin(*(["ADVANCE\nThanks."] * n))
        for i in range(n):
            self.rt.on_turn_committed(f"answer {i}")
            await self.settle()
        closing = [t for t in self.spoken() if t in (agent.CLOSING_LINE, agent.EXPLICIT_CLOSING_LINE)]
        self.assertEqual(closing, [agent.CLOSING_LINE])
        self.assertFalse(self.s.replies[-1]["allow_interruptions"])
        self.assertEqual(self.phases()[-4:], ["CONCLUDING", "CLOSING_SPEECH", "EVALUATING", "ENDED"])

    async def test_decision_failure_speaks_fallback_and_stays(self):
        await self.begin()
        self.rt.engines["llm"] = types.SimpleNamespace(chat=mock.Mock(side_effect=RuntimeError("503")))
        self.rt.on_turn_committed("my answer")
        await self.settle()
        self.assertEqual(self.spoken(), [agent.FALLBACK_LINE])
        self.assertEqual(self.rt.orchestrator.current_idx, 0)

    async def test_turns_outside_interviewing_are_ignored(self):
        await self.begin("ADVANCE\nOk.")
        await self.rt.conclude(reason="explicit")
        before = len(self.llm.calls)
        self.rt.on_turn_committed("one more thing")
        await self.settle()
        self.assertEqual(len(self.llm.calls), before)

    async def test_undecided_answer_is_kept_in_transcript(self):
        await self.begin()
        self.rt._answer = ["I was still talking"]
        await self.rt.evaluate("candidate_left")
        cand = [t.text for t in self.rt.orchestrator.transcript if t.speaker == "candidate"]
        self.assertEqual(cand, ["I was still talking"])

    def test_parse_action(self):
        import decider
        self.assertEqual(decider.parse_action("ADVANCE"), "ADVANCE")
        self.assertEqual(decider.parse_action("**Probe**"), "PROBE")
        self.assertEqual(decider.parse_action("WAIT"), "WAIT")
        self.assertEqual(decider.parse_action("Sure! Let me"), "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
