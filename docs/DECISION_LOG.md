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

---

## Testing

- **Automated tests:** 26 tests in `backend/tests/`, run with `python -m unittest discover tests`. They cover state transitions, trace writing and resuming, and the runtime lifecycle: recovery, conclusion order, one goodbye, the no-second-call question flow, and merging transcript fragments.
- **Real interviews:** each decision above came from a trace or log of a real interview, and the fix was checked against the same evidence.

## Next steps

- A trace viewer in the UI (a live state strip plus a Traces tab), served from the token server.
- An evaluator check that every quote it uses actually appears in the transcript.
- Expected-term hints for the STT, taken from the resume and the role.
- A fallback LLM model for when Gemini returns 503 errors.
