"""Explicit interview state machine and JSONL tracing.

Two levels of state:
  * Phase     - where the interview is (one per interview run).
  * TurnState - what the conversation is doing right now (one per exchange, has a turn id).

Every change goes through `transition_phase` / `transition_turn`. A transition that is not
in the allowed table is still applied (the state must mirror reality) but is recorded as an
`anomaly` event, so hidden bugs show up as data instead of silence.

Every event is appended as one JSON line to traces/<session_key>__<run_start>.jsonl. One file
spans every attempt of an interview, so a session restart is visible inside a single trace.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional

logger = logging.getLogger("interviewer.trace")

TRACE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "traces")


class Phase(str, Enum):
    CONNECTING = "CONNECTING"
    WAITING_FOR_CANDIDATE = "WAITING_FOR_CANDIDATE"
    CONFIGURING = "CONFIGURING"
    GREETING = "GREETING"
    RESUMING = "RESUMING"
    INTERVIEWING = "INTERVIEWING"
    CONCLUDING = "CONCLUDING"
    CLOSING_SPEECH = "CLOSING_SPEECH"
    EVALUATING = "EVALUATING"
    ENDED = "ENDED"
    FAILED = "FAILED"


class TurnState(str, Enum):
    IDLE = "IDLE"  # no live session (before start, after close)
    LISTENING = "LISTENING"
    USER_SPEAKING = "USER_SPEAKING"
    TRANSCRIBING = "TRANSCRIBING"  # VAD saw end of speech, waiting for Parakeet's text
    END_OF_TURN_WAIT = "END_OF_TURN_WAIT"  # text received, endpointing delay before committing
    THINKING = "THINKING"  # Gemini generating (TTS starts streaming inside this window)
    TOOL_CALL = "TOOL_CALL"
    AGENT_SPEAKING = "AGENT_SPEAKING"
    INTERRUPTED = "INTERRUPTED"


P, T = Phase, TurnState

PHASE_TRANSITIONS: dict[Phase, set[Phase]] = {
    P.CONNECTING: {P.WAITING_FOR_CANDIDATE},
    P.WAITING_FOR_CANDIDATE: {P.CONFIGURING},
    P.CONFIGURING: {P.GREETING, P.RESUMING},
    P.GREETING: {P.INTERVIEWING, P.CONCLUDING, P.EVALUATING},
    P.RESUMING: {P.INTERVIEWING, P.CONCLUDING, P.EVALUATING},
    P.INTERVIEWING: {P.CONCLUDING, P.EVALUATING},
    P.CONCLUDING: {P.CLOSING_SPEECH, P.EVALUATING},
    P.CLOSING_SPEECH: {P.EVALUATING},
    P.EVALUATING: {P.ENDED},
    P.FAILED: {P.RESUMING, P.EVALUATING, P.ENDED},
    P.ENDED: set(),
}
# Any phase except ENDED may fail.
for _p in Phase:
    if _p not in (P.ENDED, P.FAILED):
        PHASE_TRANSITIONS[_p].add(P.FAILED)

# Phases in which a live conversation exists (and a failure is worth recovering from).
CONVERSATION_PHASES = {P.GREETING, P.RESUMING, P.INTERVIEWING, P.CONCLUDING, P.CLOSING_SPEECH}
DONE_PHASES = {P.EVALUATING, P.ENDED}

TURN_TRANSITIONS: dict[TurnState, set[TurnState]] = {
    T.IDLE: {T.LISTENING, T.USER_SPEAKING, T.THINKING, T.AGENT_SPEAKING},
    T.LISTENING: {T.USER_SPEAKING, T.THINKING, T.AGENT_SPEAKING},
    T.USER_SPEAKING: {T.TRANSCRIBING},
    T.TRANSCRIBING: {T.END_OF_TURN_WAIT, T.USER_SPEAKING, T.THINKING, T.AGENT_SPEAKING},
    T.END_OF_TURN_WAIT: {T.THINKING, T.USER_SPEAKING},
    T.THINKING: {T.TOOL_CALL, T.AGENT_SPEAKING, T.LISTENING, T.USER_SPEAKING},
    T.TOOL_CALL: {T.THINKING, T.AGENT_SPEAKING},
    T.AGENT_SPEAKING: {T.LISTENING, T.INTERRUPTED, T.THINKING},
    T.INTERRUPTED: {T.USER_SPEAKING},
}
# Closing the session can happen from anywhere.
for _t in TurnState:
    TURN_TRANSITIONS[_t].add(T.IDLE)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _safe_key(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", key or "unknown")[:80]


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return str(value)


def describe_exception(exc: BaseException | None) -> dict:
    if exc is None:
        return {}
    return {
        "exception": type(exc).__name__,
        "message": str(exc),
        "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    }


class TraceWriter:
    """Append-only JSONL writer. Opens the file per event so a crash loses nothing."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path), exist_ok=True)

    def write(self, event: dict) -> None:
        line = json.dumps(event, ensure_ascii=False)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")


class BufferWriter:
    """Holds events in memory until the session key (and so the trace file) is known."""

    path = ""

    def __init__(self):
        self.events: list[dict] = []

    def write(self, event: dict) -> None:
        self.events.append(event)


@dataclass
class ResumeState:
    """What a new attempt needs to continue an interrupted interview."""

    path: str
    attempt: int  # attempt number for the NEW attempt
    question_idx: int
    last_phase: Phase
    transcript: list[dict] = field(default_factory=list)  # {"speaker", "text", "ts"}
    seq: int = 0


def read_trace(path: str) -> list[dict]:
    events = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # a torn last line from a crash
    return events


def latest_run_path(session_key: str, trace_dir: str = TRACE_DIR) -> Optional[str]:
    files = sorted(glob.glob(os.path.join(trace_dir, f"{_safe_key(session_key)}__*.jsonl")))
    return files[-1] if files else None


def find_resumable(session_key: str, window_s: float, trace_dir: str = TRACE_DIR) -> Optional[ResumeState]:
    """Return resume info if the latest run of this session stopped mid-conversation recently."""
    path = latest_run_path(session_key, trace_dir)
    if not path:
        return None
    events = read_trace(path)
    if not events:
        return None
    if time.time() - os.path.getmtime(path) > window_s:
        return None

    last_phase: Optional[Phase] = None
    question_idx = 0
    attempt = 1
    seq = 0
    transcript = []
    for e in events:
        attempt = max(attempt, int(e.get("attempt", 1)))
        seq = max(seq, int(e.get("seq", 0)))
        if e.get("question_idx") is not None:
            question_idx = int(e["question_idx"])
        if e.get("kind") == "transition" and e.get("level") == "phase":
            last_phase = Phase(e["to"])
        elif e.get("kind") == "transcript":
            transcript.append({"speaker": e["attrs"]["speaker"], "text": e["attrs"]["text"], "ts": e["ts"]})

    if last_phase is None or last_phase in DONE_PHASES:
        return None
    # Only resume if the interview had actually started talking.
    if last_phase in (P.CONNECTING, P.WAITING_FOR_CANDIDATE, P.CONFIGURING) and not transcript:
        return None
    return ResumeState(
        path=path,
        attempt=attempt + 1,
        question_idx=question_idx,
        last_phase=last_phase,
        transcript=transcript,
        seq=seq,
    )


class InterviewFSM:
    """Holds the explicit interview state and writes every change to the trace."""

    def __init__(
        self,
        writer: TraceWriter | BufferWriter | None = None,
        *,
        session_key: str = "",
        job_id: str = "",
        room: str = "",
        attempt: int = 1,
        start_seq: int = 0,
        initial_phase: Phase = Phase.CONNECTING,
    ):
        self.writer = writer if writer is not None else BufferWriter()
        self.session_key = session_key
        self.job_id = job_id
        self.room = room
        self.attempt = attempt
        self.phase = initial_phase
        self.turn = TurnState.IDLE
        self.turn_id = 0
        self.question_idx = 0
        self._seq = start_seq
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self._phase_since = self._t0
        self._turn_since = self._t0

    # ------------------------------------------------------------------ core
    @property
    def path(self) -> str:
        return self.writer.path

    def emit(self, kind: str, *, level: str = "", attrs: Optional[dict] = None, **fields: Any) -> dict:
        with self._lock:
            self._seq += 1
            event = {
                "ts": _now_iso(),
                "seq": self._seq,
                "elapsed_ms": round((time.monotonic() - self._t0) * 1000),
                "session_key": self.session_key,
                "job_id": self.job_id,
                "room": self.room,
                "attempt": self.attempt,
                "kind": kind,
                "level": level,
                "phase": self.phase.value,
                "turn": self.turn.value,
                "turn_id": self.turn_id,
                "question_idx": self.question_idx,
            }
            event.update({k: _jsonable(v) for k, v in fields.items()})
            if attrs:
                event["attrs"] = _jsonable(attrs)
        try:
            self.writer.write(event)
        except Exception as e:  # tracing must never take the interview down
            logger.warning(f"trace write failed: {e}")
        return event

    def transition_phase(self, to: Phase, cause: str, **attrs: Any) -> bool:
        frm = self.phase
        if to == frm:
            return False
        now = time.monotonic()
        legal = to in PHASE_TRANSITIONS.get(frm, set())
        if not legal:
            self.anomaly("illegal_phase_transition", frm=frm.value, to=to.value, cause=cause)
        self.phase = to
        dwell = round((now - self._phase_since) * 1000)
        self._phase_since = now
        self.emit("transition", level="phase", frm=frm.value, to=to.value, cause=cause,
                  in_state_ms=dwell, attrs=attrs or None)
        logger.info(f"[trace] phase {frm.value} -> {to.value} ({cause}) after {dwell} ms")
        return True

    def transition_turn(self, to: TurnState, cause: str, **attrs: Any) -> bool:
        frm = self.turn
        if to == frm:
            return False
        now = time.monotonic()
        if to not in TURN_TRANSITIONS.get(frm, set()):
            self.anomaly("illegal_turn_transition", frm=frm.value, to=to.value, cause=cause)
        # A new exchange starts when someone begins from a resting state.
        if frm in (T.IDLE, T.LISTENING) and to in (T.USER_SPEAKING, T.THINKING, T.AGENT_SPEAKING):
            self.turn_id += 1
        self.turn = to
        dwell = round((now - self._turn_since) * 1000)
        self._turn_since = now
        self.emit("transition", level="turn", frm=frm.value, to=to.value, cause=cause,
                  in_state_ms=dwell, attrs=attrs or None)
        logger.info(f"[trace] turn#{self.turn_id} {frm.value} -> {to.value} ({cause}) after {dwell} ms")
        return True

    def set_question(self, idx: int, cause: str, **attrs: Any) -> None:
        frm = self.question_idx
        self.question_idx = idx
        self.emit("transition", level="question", frm=frm, to=idx, cause=cause, attrs=attrs or None)
        logger.info(f"[trace] question {frm} -> {idx} ({cause})")

    # ------------------------------------------------------------- binding
    def bind(self, session_key: str, *, resume: Optional[ResumeState] = None, trace_dir: str = TRACE_DIR) -> str:
        """Choose the trace file once the session key is known and flush buffered events into it.

        resume=None starts a new run file; otherwise events are appended to the interrupted run
        as the next attempt, continuing its sequence numbers.
        """
        buffered = self.writer.events if isinstance(self.writer, BufferWriter) else []
        with self._lock:
            self.session_key = session_key
            if resume is None:
                stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
                path = os.path.join(trace_dir, f"{_safe_key(session_key)}__{stamp}.jsonl")
                base_seq = 0
            else:
                path = resume.path
                base_seq = resume.seq
                self.attempt = resume.attempt
                self.question_idx = resume.question_idx
            self.writer = TraceWriter(path)
            for i, event in enumerate(buffered, start=1):
                event.update(seq=base_seq + i, session_key=session_key, attempt=self.attempt)
                self.writer.write(event)
            self._seq = base_seq + len(buffered)
        return path

    # ------------------------------------------------------------ helpers
    def anomaly(self, name: str, **attrs: Any) -> None:
        self.emit("anomaly", name=name, attrs=attrs)
        logger.warning(f"[trace] anomaly {name}: {attrs}")

    def error(self, source: str, exc: BaseException | None = None, *, recoverable: Optional[bool] = None,
              **attrs: Any) -> None:
        details = {**describe_exception(exc), **attrs}
        if recoverable is not None:
            details["recoverable"] = recoverable
        self.emit("error", name=source, attrs=details)
        logger.error(f"[trace] error from {source}: {details.get('message', attrs)}")

    def event(self, name: str, **attrs: Any) -> None:
        self.emit("event", name=name, attrs=attrs or None)

    def span(self, name: str, **attrs: Any) -> None:
        self.emit("span", name=name, attrs=attrs)

    def transcript(self, speaker: str, text: str) -> None:
        self.emit("transcript", attrs={"speaker": speaker, "text": text})


class TurnTracker:
    """Derives TurnState from LiveKit's raw signals.

    Inputs (all available as AgentSession events):
      user_state  : speaking | listening | away        (Silero VAD)
      agent_state : initializing | idle | listening | thinking | speaking
      final transcripts from STT, and tool start/end from our own tool.

    Pipeline order for one candidate turn:
      USER_SPEAKING -(VAD end)-> TRANSCRIBING -(Parakeet text)-> END_OF_TURN_WAIT
      -(turn committed, LLM starts)-> THINKING -> AGENT_SPEAKING -> LISTENING
    """

    def __init__(self, fsm: InterviewFSM):
        self.fsm = fsm
        self.user_state = "listening"
        self.agent_state = "initializing"
        self.last_user_text = ""

    def on_user_state(self, new: str) -> None:
        old, self.user_state = self.user_state, new
        f = self.fsm
        if new == "speaking":
            if self.agent_state == "speaking":
                # Agent keeps the floor unless LiveKit actually stops it (see on_agent_state).
                f.event("user_spoke_over_agent")
                return
            if f.turn == T.THINKING:
                # The turn was committed and a reply started, but the candidate was not done.
                f.anomaly("turn_fragmented", committed_text=self.last_user_text)
                f.transition_turn(T.USER_SPEAKING, "user_resumed_after_commit")
            elif f.turn in (T.TRANSCRIBING, T.END_OF_TURN_WAIT):
                f.transition_turn(T.USER_SPEAKING, "user_resumed_before_commit")
            else:
                f.transition_turn(T.USER_SPEAKING, "vad_speech_start")
        elif new == "listening" and old == "speaking":
            if f.turn == T.USER_SPEAKING:
                f.transition_turn(T.TRANSCRIBING, "vad_speech_end")
        elif new == "away":
            f.event("user_away")

    def on_final_transcript(self, text: str) -> None:
        self.last_user_text = text
        if self.fsm.turn == T.TRANSCRIBING:
            self.fsm.transition_turn(T.END_OF_TURN_WAIT, "stt_final", words=len(text.split()))

    def on_agent_state(self, new: str) -> None:
        old, self.agent_state = self.agent_state, new
        f = self.fsm
        if new == "thinking":
            if f.turn != T.TOOL_CALL:
                f.transition_turn(T.THINKING, "turn_committed" if f.turn in (
                    T.END_OF_TURN_WAIT, T.TRANSCRIBING) else "agent_initiated")
        elif new == "speaking":
            f.transition_turn(T.AGENT_SPEAKING, "playout_started")
        elif new in ("listening", "idle"):
            if old == "speaking" and self.user_state == "speaking":
                f.transition_turn(T.INTERRUPTED, "barge_in")
                f.transition_turn(T.USER_SPEAKING, "barge_in")
            elif self.user_state == "speaking":
                if f.turn != T.USER_SPEAKING:
                    f.transition_turn(T.USER_SPEAKING, "reply_cancelled")
            elif old == "speaking":
                f.transition_turn(T.LISTENING, "playout_finished")
            elif old == "thinking":
                f.transition_turn(T.LISTENING, "reply_without_speech")
            elif f.turn in (T.IDLE,):
                f.transition_turn(T.LISTENING, "session_ready")

    def on_tool_start(self, name: str) -> None:
        self.fsm.transition_turn(T.TOOL_CALL, f"tool:{name}")

    def on_tool_end(self, name: str) -> None:
        if self.fsm.turn == T.TOOL_CALL:
            self.fsm.transition_turn(T.THINKING, f"tool_done:{name}")

    def on_session_closed(self, reason: str) -> None:
        self.fsm.transition_turn(T.IDLE, f"session_closed:{reason}")
        self.user_state, self.agent_state = "listening", "initializing"
