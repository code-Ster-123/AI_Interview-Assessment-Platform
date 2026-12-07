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
from interview_fsm import InterviewFSM, Phase, read_trace  # noqa: E402
from orchestrator import InterviewOrchestrator  # noqa: E402


class FakeHandle:
    async def wait_for_playout(self):
        await asyncio.sleep(0)


class FakeSession:
    def __init__(self):
        self.replies = []
        self.history = types.SimpleNamespace(messages=[])

    async def start(self, room, agent):
        pass

    def generate_reply(self, **kwargs):
        self.replies.append(kwargs)
        return FakeHandle()

    def say(self, text, allow_interruptions=True):
        self.replies.append({"say": text, "allow_interruptions": allow_interruptions})
        return FakeHandle()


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
        self.sleep_patch.start()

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
        self.assertIn("greeting", self.sessions[0].replies[0]["instructions"])

    async def test_session_error_recovers_in_process(self):
        await self.rt.start(opening="greeting")
        self.rt.session_alive = False
        await self.rt._after_close("error")
        self.assertEqual(self.phases()[-3:], ["FAILED", "RESUMING", "INTERVIEWING"])
        self.assertEqual(self.rt.recoveries, 1)
        self.assertEqual(self.fsm.attempt, 2)
        self.assertIn("Do NOT greet", self.sessions[1].replies[0]["instructions"])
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

    async def advance(self):
        return await agent.InterviewFunctionContext(self.rt).advance_to_next_question()

    async def test_advance_speaks_next_question_without_llm_followup(self):
        await self.rt.start(opening="greeting")
        self.rt.agent = types.SimpleNamespace(update_instructions=mock.AsyncMock())
        out = await self.advance()
        self.assertIsNone(out)  # None => LiveKit makes no second LLM call
        q2 = self.rt.orchestrator.questions[1].question_text
        self.assertEqual(self.sessions[0].replies[-1], {"say": q2, "allow_interruptions": True})

    async def test_last_answer_gives_exactly_one_goodbye(self):
        await self.rt.start(opening="greeting")
        self.rt.agent = types.SimpleNamespace(update_instructions=mock.AsyncMock())
        for _ in range(len(self.rt.orchestrator.questions) - 1):
            await self.advance()
        before = len(self.sessions[0].replies)
        self.assertIsNone(await self.advance())
        await asyncio.gather(*[t for t in asyncio.all_tasks() if t is not asyncio.current_task()])
        closing = self.sessions[0].replies[before:]
        self.assertEqual(closing, [{"say": agent.CLOSING_LINE, "allow_interruptions": False}])
        self.assertEqual(self.phases()[-4:], ["CONCLUDING", "CLOSING_SPEECH", "EVALUATING", "ENDED"])

    async def test_candidate_phrases_merge_into_one_turn(self):
        for t in ("I would first", "look at the logs", "and then the traces"):
            self.rt._add_candidate_text(t)
        self.rt.flush_candidate()
        self.rt.flush_candidate()  # no-op when empty
        cand = [t.text for t in self.rt.orchestrator.transcript if t.speaker == "candidate"]
        self.assertEqual(cand, ["I would first look at the logs and then the traces"])


if __name__ == "__main__":
    unittest.main()
