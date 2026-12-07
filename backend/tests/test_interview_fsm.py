"""Unit tests for the interview state machine and tracing (run: python -m unittest discover tests)."""

import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from interview_fsm import (  # noqa: E402
    InterviewFSM,
    Phase,
    TurnState,
    TurnTracker,
    find_resumable,
    read_trace,
)

P, T = Phase, TurnState


class FsmTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def bound_fsm(self, key="sess1"):
        fsm = InterviewFSM(job_id="J1", room="R1")
        fsm.bind(key, trace_dir=self.dir)
        return fsm

    def events(self, fsm, kind=None):
        return [e for e in read_trace(fsm.path) if kind is None or e["kind"] == kind]


class PhaseTests(FsmTestCase):
    def test_happy_path_is_legal_and_traced(self):
        fsm = self.bound_fsm()
        for to in (P.WAITING_FOR_CANDIDATE, P.CONFIGURING, P.GREETING, P.INTERVIEWING,
                   P.CONCLUDING, P.CLOSING_SPEECH, P.EVALUATING, P.ENDED):
            fsm.transition_phase(to, "test")
        self.assertEqual(fsm.phase, P.ENDED)
        self.assertEqual(self.events(fsm, "anomaly"), [])
        phases = [e["to"] for e in self.events(fsm, "transition") if e["level"] == "phase"]
        self.assertEqual(phases[-1], "ENDED")
        seqs = [e["seq"] for e in self.events(fsm)]
        self.assertEqual(seqs, sorted(seqs))

    def test_illegal_transition_is_applied_and_flagged(self):
        fsm = self.bound_fsm()
        fsm.transition_phase(P.ENDED, "skip_everything")
        self.assertEqual(fsm.phase, P.ENDED)  # state mirrors reality
        anomalies = self.events(fsm, "anomaly")
        self.assertEqual(len(anomalies), 1)
        self.assertEqual(anomalies[0]["name"], "illegal_phase_transition")

    def test_any_live_phase_can_fail(self):
        fsm = self.bound_fsm()
        fsm.transition_phase(P.FAILED, "boom")
        self.assertEqual(self.events(fsm, "anomaly"), [])

    def test_events_before_bind_are_buffered_then_flushed(self):
        fsm = InterviewFSM()
        fsm.transition_phase(P.WAITING_FOR_CANDIDATE, "connected")
        fsm.bind("late_key", trace_dir=self.dir)
        fsm.transition_phase(P.CONFIGURING, "joined")
        evs = self.events(fsm)
        self.assertEqual([e["seq"] for e in evs], [1, 2])
        self.assertTrue(all(e["session_key"] == "late_key" for e in evs))

    def test_error_records_exception_and_traceback(self):
        fsm = self.bound_fsm()
        try:
            raise TimeoutError("parakeet took too long")
        except TimeoutError as e:
            fsm.error("stt", e, recoverable=False)
        err = self.events(fsm, "error")[0]
        self.assertEqual(err["attrs"]["exception"], "TimeoutError")
        self.assertIn("parakeet took too long", err["attrs"]["traceback"])
        self.assertFalse(err["attrs"]["recoverable"])


class TurnTests(FsmTestCase):
    def setUp(self):
        super().setUp()
        self.fsm = self.bound_fsm()
        self.tr = TurnTracker(self.fsm)
        self.tr.on_agent_state("listening")

    def turns(self):
        return [e["to"] for e in self.events(self.fsm, "transition") if e["level"] == "turn"]

    def test_normal_candidate_turn(self):
        tr = self.tr
        tr.on_user_state("speaking")
        tr.on_user_state("listening")
        tr.on_final_transcript("I would trace the agent lifecycle first")
        tr.on_agent_state("thinking")
        tr.on_agent_state("speaking")
        tr.on_agent_state("listening")
        self.assertEqual(self.turns(), ["LISTENING", "USER_SPEAKING", "TRANSCRIBING", "END_OF_TURN_WAIT",
                                        "THINKING", "AGENT_SPEAKING", "LISTENING"])
        self.assertEqual(self.events(self.fsm, "anomaly"), [])
        self.assertEqual(self.fsm.turn_id, 1)

    def test_pause_after_commit_is_flagged_as_fragmented(self):
        tr = self.tr
        tr.on_user_state("speaking")
        tr.on_user_state("listening")
        tr.on_final_transcript("uh")
        tr.on_agent_state("thinking")
        tr.on_user_state("speaking")  # candidate keeps going
        tr.on_agent_state("listening")  # LiveKit cancels the reply
        names = [e["name"] for e in self.events(self.fsm, "anomaly")]
        self.assertEqual(names, ["turn_fragmented"])
        self.assertEqual(self.fsm.turn, T.USER_SPEAKING)
        self.assertEqual(self.events(self.fsm, "anomaly")[0]["attrs"]["committed_text"], "uh")

    def test_pause_before_commit_is_not_an_anomaly(self):
        tr = self.tr
        tr.on_user_state("speaking")
        tr.on_user_state("listening")
        tr.on_user_state("speaking")
        self.assertEqual(self.fsm.turn, T.USER_SPEAKING)
        self.assertEqual(self.events(self.fsm, "anomaly"), [])

    def test_barge_in(self):
        tr = self.tr
        tr.on_agent_state("thinking")
        tr.on_agent_state("speaking")
        tr.on_user_state("speaking")  # agent keeps the floor for now
        self.assertEqual(self.fsm.turn, T.AGENT_SPEAKING)
        tr.on_agent_state("listening")  # agent actually stopped
        self.assertEqual(self.turns()[-2:], ["INTERRUPTED", "USER_SPEAKING"])

    def test_tool_call_round_trip(self):
        tr = self.tr
        tr.on_agent_state("thinking")
        tr.on_tool_start("advance_to_next_question")
        tr.on_agent_state("thinking")  # must not leave TOOL_CALL
        tr.on_tool_end("advance_to_next_question")
        tr.on_agent_state("speaking")
        self.assertEqual(self.turns()[-4:], ["THINKING", "TOOL_CALL", "THINKING", "AGENT_SPEAKING"])
        self.assertEqual(self.events(self.fsm, "anomaly"), [])

    def test_session_close_returns_to_idle(self):
        self.tr.on_user_state("speaking")
        self.tr.on_session_closed("error")
        self.assertEqual(self.fsm.turn, T.IDLE)


class ResumeTests(FsmTestCase):
    def interrupted_run(self, key="sess9"):
        fsm = self.bound_fsm(key)
        for to in (P.WAITING_FOR_CANDIDATE, P.CONFIGURING, P.GREETING, P.INTERVIEWING):
            fsm.transition_phase(to, "test")
        fsm.transcript("interviewer", "Question one?")
        fsm.transcript("candidate", "My answer")
        fsm.set_question(1, "tool")
        fsm.transition_phase(P.FAILED, "session_error")
        return fsm

    def test_failed_run_is_resumable_with_progress(self):
        old = self.interrupted_run()
        r = find_resumable("sess9", window_s=600, trace_dir=self.dir)
        self.assertIsNotNone(r)
        self.assertEqual(r.attempt, 2)
        self.assertEqual(r.question_idx, 1)
        self.assertEqual(r.last_phase, P.FAILED)
        self.assertEqual([t["speaker"] for t in r.transcript], ["interviewer", "candidate"])

        new = InterviewFSM(job_id="J2")
        new.transition_phase(P.WAITING_FOR_CANDIDATE, "connected")
        path = new.bind("sess9", resume=r, trace_dir=self.dir)
        self.assertEqual(path, old.path)  # same file, next attempt
        evs = read_trace(path)
        self.assertEqual(evs[-1]["attempt"], 2)
        self.assertEqual([e["seq"] for e in evs], list(range(1, len(evs) + 1)))

    def test_finished_run_is_not_resumable(self):
        fsm = self.interrupted_run()
        fsm.transition_phase(P.EVALUATING, "candidate_left")
        self.assertIsNone(find_resumable("sess9", window_s=600, trace_dir=self.dir))

    def test_stale_run_is_not_resumable(self):
        fsm = self.interrupted_run()
        old = time.time() - 3600
        os.utime(fsm.path, (old, old))
        self.assertIsNone(find_resumable("sess9", window_s=600, trace_dir=self.dir))

    def test_unknown_session(self):
        self.assertIsNone(find_resumable("nobody", window_s=600, trace_dir=self.dir))


if __name__ == "__main__":
    unittest.main()
