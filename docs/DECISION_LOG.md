# Decision log

This log covers the engineering decisions behind the voice interview agent. Each entry gives the problem, what the evidence showed, what was decided and what it costs. The decisions are in the order they were made, and each one follows from a problem the previous step turned up in testing.

## Summary

| # | Decision | Outcome |
|---|----------|---------|
| 1 | Self-host speech; use the cloud only for the LLM | Speech runs locally; Gemini is the only paid API |
| 2 | Choose the lightest models that fit a 6 GB GPU | STT, TTS and the agent all run on one consumer laptop GPU |
| 3 | Make the interview lifecycle an explicit state machine | Every state change is checked and recorded |
| 4 | Write our own JSONL traces instead of adopting a tracing platform | A failure can be explained from one file |
| 5 | Recover from failures in place instead of restarting | Dropped sessions resume at the same question |
| 6 | Replace batch STT with streaming STT (Moonshine) | Long answers are no longer lost; captions are live |
| 7 | Let code, not the LLM, control question flow | No dead air between questions; one goodbye |
| 8 | Leave the evaluation page only when the closing speech ends | The candidate always hears the full goodbye |
| 9 | One answer, one decision: the LLM decides, code acts | A mid-answer pause can no longer skip a question |
| 10 | Stitch the answer and wait for a silence gate before acting | Pauses don't cut the candidate off; Gemini works during the wait |
| 11 | Let the STT, not VAD alone, say when the answer is complete | A slow transcript can't leak into the next turn |
| 12 | ADVANCE speaks one line, then the next question from the list | No invented "Question N of M"; questions follow the bank |

---

## 1. Self-host speech; use the cloud only for the LLM

**Context.** The first version used Gemini Live, Google's end-to-end voice model. Its cost grew with audio minutes, and it gave us no control over speech recognition quality or voice.

**Decision.** Split the pipeline: voice activity detection → speech-to-text → LLM → text-to-speech, orchestrated by LiveKit Agents. Speech-to-text and text-to-speech run on the local machine. Gemini 3.1 Flash-Lite is used only for reasoning and evaluation.

**Trade-off.** We have more components to run and monitor. In return, each stage can be measured and swapped on its own, and that is what made decisions 4 and 6 possible.

## 2. Choose the lightest models that fit a 6 GB GPU

**Context.** The target hardware is an RTX 3050 laptop GPU with 6 GB of memory, shared by the speech models.

**Decision.**
- **TTS:** KittenTTS 2 mini, with a small custom OpenAI-compatible server. We chose it over Kokoro because it is lighter.
- **GPU builds:** we pinned PyTorch to the CUDA 12.9 build. The default build needs CUDA 13, which the installed driver doesn't support, so TTS was silently falling back to the CPU.
- **TensorRT:** we skipped it. It is a 3 GB download with a slow engine build, and it brought no meaningful gain at this model size.

**Trade-off.** The voice quality is a little below the largest models. Warm speech synthesis takes about 0.5 s on the GPU.

## 3. Make the interview lifecycle an explicit state machine

**Context.** After a real interview went wrong (the agent repeated its greeting and lost part of an answer), we couldn't say why. Interview state was spread across flags and callbacks.

**Decision.** We defined two levels of state in `backend/interview_fsm.py`:
- **Interview phase:** waiting → configuring → greeting → interviewing → concluding → closing speech → evaluating → ended, plus resuming and failed.
- **Turn state:** listening → candidate speaking → transcribing → end-of-turn wait → thinking → tool call → agent speaking, plus interrupted.

Every transition is checked against a table of allowed transitions. An illegal transition is still applied, so the state matches reality, but it is flagged as an anomaly instead of passing silently.

**Trade-off.** It adds a module and some ceremony. In exchange, "what state were we in when it broke?" always has an answer.

## 4. Write our own JSONL traces instead of adopting a tracing platform

**Context.** We needed to see failures in real time and after the fact. OpenTelemetry and Langfuse were considered.

**Decision.** For now we use one append-only JSONL file per interview. It records:
- every phase and turn transition, with timing;
- errors, with the failing component and the traceback;
- latency for STT, LLM and TTS;
- tool calls and transcripts;
- detected anomalies, for example a turn cut off early.

**Why not a platform yet.** There's no infrastructure to run, and the files work offline. The event format maps directly onto OpenTelemetry spans if we move to a platform later.

**Evidence that it works.** The first trace explained a bug that we had only been guessing at before (see decision 6).

## 5. Recover from failures in place instead of restarting

**Context.** When the speech pipeline hit repeated errors, the session closed. The interview was scored early and a new session greeted the candidate again.

**Decision.** If the candidate is still in the room, the runtime restarts the session within the same job, up to 2 times. The agent apologises once and re-asks the current question, with the conversation history kept. If the worker itself restarts, the trace file is used to resume at the same question within 10 minutes.

**Trade-off.** More lifecycle code to maintain. Runtime tests cover it: recovery, giving up, the candidate leaving, and failure during the goodbye.

## 6. Replace batch STT with streaming STT (Moonshine)

**Context.** Candidates reported that parts of their answers were missing from the transcript.

**Evidence.**
- **The trace:** six turns failed, each after 4 retries.
- **The STT server log:** "out of memory" on the GPU. The STT model we used then (Parakeet) waits until the candidate stops talking and then transcribes the whole turn at once. A 1–2 minute answer needed more GPU memory than was free, so the whole answer was dropped.
- **The candidate's view:** the interviewer had heard only "Yeah." and moved on.

**Options considered.**
1. Split long audio into smaller pieces. This fixes the crash but keeps the wait at the end of each turn.
2. Re-run the batch model every second on the audio so far. This gives live captions but runs the model over and over.
3. Switch to a model built for streaming.

**Decision.** Moonshine Medium Streaming (option 3), running inside the agent process on the CPU.
- **Speed:** on a recorded sample it ran about 8× faster than real time, with about 0.1 s of wait after speech ends.
- **Accuracy:** published word error rate is about 6.7%, close to Parakeet's.
- **Load:** each update only processes recent audio, so a long answer costs the same per second as a short one. Memory can no longer run out.
- **Bonus:** the GPU is now free for TTS alone.

**Trade-off.**
- Moonshine is English-only; Parakeet supported 25 languages.
- Proper nouns are sometimes misheard. A planned fix is to give it expected terms from the resume.
- On long answers it can fall several seconds behind live audio (see decision 11).

## 7. Let code, not the LLM, control question flow

**Context.** Candidates had to say "okay" before the next question arrived. After the last answer they heard three separate goodbyes.

**Evidence from the trace.**
- **How advancing worked:** the LLM acknowledged the answer and called the `advance_to_next_question` tool. The tool returned text, which made LiveKit run a second LLM call to ask the question.
- **The gap:** during that call the agent was silent. The candidate filled the silence, which cancelled the reply, or the call failed with a Gemini 503 ("high demand"). Four 503s appeared in one interview.
- **The three goodbyes:** at the end, one came with the tool call, one came from the closing routine, and one came from the second LLM call.

**Decision.**
- **No second LLM call:** the tool now returns nothing.
- **The next question:** the runtime speaks it word for word from the question bank, straight after the LLM's one-line acknowledgement. This uses TTS only, so there is no gap and no second dependency on the LLM.
- **The goodbye:** after the final question, the runtime says one fixed closing line.
- **The prompt:** the LLM is now told to acknowledge briefly and leave asking the question and saying goodbye to the system.

**Principle.** The LLM handles judgement: whether an answer is complete, follow-up probes, and simplifying a question. Deterministic code handles control flow: which question comes next and when the interview ends.

**Trade-off.** Questions are asked exactly as written, not paraphrased by the model.

## 8. Leave the evaluation page only when the closing speech ends

**Context.** The interface switched to the evaluation report while the interviewer was still speaking.

**Cause.** A fixed 9-second timer after "End call", and the agent reporting "done" when its audio was generated rather than when it had finished playing on the candidate's device.

**Decision.**
- **The timer:** removed.
- **The agent:** it waits for its closing speech to finish playing before sending its completion signal.
- **The interface:** it leaves the room only once the interviewer has stopped speaking, plus a short tail so the last word isn't clipped. A second click on End call still skips straight to the report.

## 9. One answer, one decision: the LLM decides, code acts

**Context.** In one interview, question 2 was asked and immediately replaced by question 3. The candidate never got to answer it.

**Evidence from the trace.**
- **The trigger:** a 0.85 s "uh…" pause mid-answer counted as the end of the turn, because end of turn was silence only. The candidate kept talking and paused again, so one answer became two turns.
- **The race:** LiveKit starts the LLM call as soon as a turn ends, but the reply's tools run only when its speech reaches the front of the playback queue. A new turn interrupts only the speech that is playing, not queued ones. The first reply sat queued, survived, and advanced to question 2. The second reply, which also judged question 1 complete, then advanced again to question 3.
- **Hidden extra calls:** LiveKit's preemptive generation is on by default, so Gemini was also being called on interim transcripts while the candidate was still speaking.

**Decision.** Keep LiveKit for the audio, and give each answer a single, linear path that our code owns (`backend/agent.py`, `InterviewRuntime`):
1. **LiveKit runs no reply of its own.** `on_user_turn_completed` hands the turn to the runtime and raises `StopResponse`. Preemptive generation is off.
2. **The decision** is one streamed Gemini call (`backend/decider.py`). Line 1 is the action: `ADVANCE`, `PROBE`, `REPHRASE` or `WAIT`. Line 2 is the only text that is ever spoken. Its context is only the active question's dialog.
3. **The action** is carried out by code. A probe streams line 2 straight into KittenTTS. An advance follows decision 12. A rephrase speaks Gemini's simpler wording, or repeats the question if Gemini gave none.
4. **One evaluation at a time.** Every evaluation has an id. Anything newer (more speech, a new transcript, a new commit) invalidates the pending one before it can act. Once an evaluation starts acting, nothing can cancel it halfway.

The greeting and both closing lines are fixed text, so the LLM is called only to judge answers.

**What was removed.** An earlier version of this decision spoke a quick neutral "Okay." the moment a turn ended, and used a small local model (Bonsai, via Ollama) to prepare simpler wordings. Both were dropped. The "Okay." played before anyone knew whether the candidate had finished, so on a mid-answer pause it sounded like being cut off, and it was repeated on every fragment. The local model was a second dependency for a feature Gemini already covers.

**Trade-off.** Gemini no longer has the whole interview as context, only the active question, so it can't refer back to earlier answers.

## 10. Stitch the answer and wait for a silence gate before acting

**Context.** Right after the first answer, the agent said "Okay" several times, cut itself off and concluded the interview early (`session_dd6c2237`).

**Evidence from the trace.** One answer produced six turn commits and six separate decisions. Endpointing was 0.3 s, so every breath ended a turn. Each fragment was judged on its own, and fragments that looked complete were advanced.

**Decision.** Treat everything said between two agent replies as one answer, and act on it only after a real pause:
1. **Provisional end of turn** after 1.0 s of silence (`ENDPOINT_MIN_DELAY`), or up to 3.0 s if the end-of-turn model thinks the sentence is unfinished (`ENDPOINT_MAX_DELAY`).
2. **Stitching.** Each fragment is appended to one answer buffer. Gemini always evaluates the whole buffer, never a fragment.
3. **Evaluate immediately.** Gemini starts on the provisional end of turn, not after the gate.
4. **Silence gate.** The agent may act only after 2 s of silence measured from the last detected speech (`SILENCE_GATE_S`), not from the end of turn. The two timers overlap, so a complete answer waits about 2 s, not 3, and Gemini's time is hidden inside the gate.
5. **Resume.** If the candidate speaks again before the gate opens, the gate is cancelled, the evaluation is thrown away, the new speech is appended, and the cycle starts again after they stop.
6. **WAIT.** If Gemini judges the answer clearly unfinished, it returns `WAIT`. The agent says nothing and keeps listening. After 4 s of silence (`WAIT_MAX_S`) it decides again with WAIT not allowed, so a candidate who has actually finished isn't left in silence.

**Tracing.** `turn_committed`, `evaluation_started`, `evaluation_invalidated` (with the reason), `silence_gate_passed` (time waited, STT state, whether the decision was already ready) and `decision` (action, time to first token, time to decide) record each answer's path.

**Trade-off.** Every reply now waits at least 2 s after the candidate stops. That is a deliberate pause, close to how a human interviewer waits, and it is the main part of the response latency below.

## 11. Let the STT, not VAD alone, say when the answer is complete

**Context.** After decision 10 the agent still sometimes started replying while the end of the candidate's answer was arriving as text. The late text then started a new turn while the agent spoke (`session_5cad89ed`).

**Evidence.** We traced LiveKit's turn handling (`livekit/agents/voice/audio_recognition.py`, version 1.8.10). With VAD-based turn detection, LiveKit asks the STT to flush, but doesn't wait for it. It sleeps for the endpointing delay and commits whatever final transcript it has at that moment. Moonshine runs on the CPU and can fall behind on long answers. In `session_7bcfec16` a flush finished 6.3 s after it was requested. LiveKit logs this case as "transcript arrives after turn has been committed". So the gate in decision 10 was guarding silence, not completeness.

**Options considered.**
1. Raise the endpointing delay until Moonshine always catches up. This makes every answer slower to cover the worst case, and it still doesn't guarantee anything.
2. Attach late text to the previous answer after the fact. This was rejected as a race, because the agent may already have acted on the incomplete answer.
3. Make the gate wait for the STT itself.

**Decision.** Option 3.
- **Notifications.** `MoonshineSTT` notifies the runtime of each final transcript (`on_stt_final`) and of each completed flush (`on_stt_flushed`, with the time it was requested). Moonshine handles a flush in audio order, so a completed flush means every earlier audio frame has been transcribed.
- **The gate opens only when both hold:** 2 s of silence and the STT settled. Settled means a flush requested after the last speech has completed.
- **The answer is built from STT finals,** not from LiveKit's committed text. A final that arrives while the gate is closed is appended and the evaluation restarts on the fuller answer.
- **A safety net.** If the STT doesn't settle within 5 s (`STT_SETTLE_TIMEOUT_S`), the gate opens anyway and the trace records an `stt_settle_timeout` anomaly.

**The interface.** Each Moonshine line arrived as its own transcript segment, so one answer showed up as a column of separate "User:" bubbles. The frontend (`VoiceRoom.jsx`) now merges consecutive segments from the same speaker into one bubble that grows until the agent replies.

**Trade-off.** When Moonshine lags, the reply waits for it. In the measured interview this added up to 0.4 s on one of five replies (see Latency).

## 12. ADVANCE speaks one line, then the next question from the list

**Context.** After a good answer the agent said something like "Great. Question 2 of 3: …", followed by a question that wasn't in the bank, and then the real next question (`session_7d5f3e72`).

**Cause.** The prompt gave Gemini the question number and total. Gemini used them to write its own transition, which included a question. Everything Gemini wrote after line 1 was spoken, so its question and the bank's question were both asked.

**Decision.** Keep it simple:
- **ADVANCE** means a one-line acknowledgement of the answer (under 15 words, not a question), then the next question read word for word from the question bank.
- **Only line 2 is spoken.** Anything Gemini writes after it is ignored. There are no extra filters or validators.
- **No question numbers in the prompt.** Gemini sees only the current question, so there is nothing to count.

**Trade-off.** The acknowledgement is short and can't bridge to the next topic. The next question is always the bank's wording.

---

## Latency

Measured with `python backend/latency_report.py` on the latest interview on the current build (`session_7bcfec16`: 3 questions, 5 agent replies to answers, 19 utterances). Times are from the trace clock. Response latency runs from the candidate's last detected speech to the agent's first audio.

| Stage | n | p50 | p90 | mean |
|---|---:|---:|---:|---:|
| Silence gate: speech end to gate open (2 s + STT settle) | 5 | 2.00 s | 2.23 s | 2.08 s |
| Gemini time to first token (runs during the gate) | 5 | 0.98 s | 1.22 s | 1.04 s |
| Decision wait after gate open (Gemini not hidden by gate) | 5 | 0.78 s | 1.27 s | 0.79 s |
| Decision to first audio (KittenTTS + playout) | 5 | 0.60 s | 0.64 s | 0.58 s |
| TTS time to first audio byte, every utterance (KittenTTS, local GPU) | 19 | 0.34 s | 0.55 s | 0.37 s |
| **Response latency: candidate stops to agent speaks** | 5 | 3.39 s | 4.12 s | 3.45 s |

**Reading it.**
- The 2 s gate is deliberate (decision 10) and makes up most of the latency.
- Gemini's 1 s is often not hidden by the gate. A late STT final or a second commit just before the gate opens restarts the evaluation, so Gemini starts again close to the gate. This is the clearest place to save time.
- One interview is a small sample. Run the script again as more interviews are recorded.

---

## Testing

- **Automated tests:** 39 tests in `backend/tests/`, run with `python -m unittest discover -s tests`.
  - **Lifecycle:** state transitions, trace writing and resuming, recovery, conclusion order and one goodbye.
  - **Turn flow:**
    - a paused answer stitched into one decision;
    - speech during the gate invalidating the evaluation;
    - the gate measured from the last speech;
    - WAIT then a forced decision;
    - the gate waiting for a late STT final (a replay of `session_5cad89ed`);
    - a stale flush not opening the gate;
    - ADVANCE speaking one line then the bank's next question;
    - probe limit, rephrasing and decision failure.
- **Real interviews:** each decision above came from a trace or log of a real interview, and the fix was checked against the same evidence.

## Next steps

- Avoid restarting Gemini when a final transcript adds only a few words just before the gate opens. This would cut about 0.8 s at p50.
- The frontend's echo shield mutes the microphone while the agent speaks. In `session_7d5f3e72` the agent's "listening" state never arrived after question 2, so the microphone stayed muted. Unmuting should not depend on that one state event.
- A trace viewer in the UI (a live state strip plus a Traces tab), served from the token server.
- An evaluator check that every quote it uses actually appears in the transcript.
- Expected-term hints for the STT, taken from the resume and the role.
- A fallback for when Gemini returns 503 errors (today the candidate hears a fixed "could you say a little more" line).
