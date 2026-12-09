"""Streaming LiveKit STT backed by Moonshine (runs in the agent process, CPU).

Audio is fed to a Moonshine stream as it arrives. Moonshine splits speech into
"lines": while a line is open we emit INTERIM transcripts (live captions), and
when it completes (pause detected, or LiveKit asks for a flush at end of turn)
we emit a FINAL transcript. Every inference covers only recent audio, so long
answers cost the same per second as short ones.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from livekit import rtc
from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, stt
from livekit.agents.types import NOT_GIVEN, NotGivenOr
from livekit.agents.utils import AudioBuffer

logger = logging.getLogger("moonshine-stt")

SAMPLE_RATE = 16000
FEED_SECONDS = 0.1  # batch ~100 ms of audio per call into the engine

_ARCHES = {
    "tiny": "TINY_STREAMING",
    "small": "SMALL_STREAMING",
    "medium": "MEDIUM_STREAMING",
}


class MoonshineSTT(stt.STT):
    def __init__(self, *, model: str = "medium", language: str = "en", update_interval: float = 0.5):
        super().__init__(capabilities=stt.STTCapabilities(
            streaming=True, interim_results=True, offline_recognize=False, manual_flush=True,
        ))
        self._model_name = model
        self._language = language
        self._update_interval = update_interval
        self._transcriber = None
        self._load_lock = threading.Lock()
        # One worker thread: Moonshine calls are blocking and must not run on the event loop.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="moonshine")
        # Optional observer (the interview runtime): on_stt_final(text) for every final line, and
        # on_stt_flushed(requested_at) once a flush has been fully processed, i.e. every bit of audio
        # received before the flush has been transcribed and its finals delivered.
        self.listener = None

    @property
    def model(self) -> str:
        return f"moonshine-{self._model_name}-streaming"

    @property
    def provider(self) -> str:
        return "moonshine"

    def transcriber(self):
        with self._load_lock:
            if self._transcriber is None:
                from moonshine_voice import ModelArch, Transcriber, get_model_for_language

                arch = getattr(ModelArch, _ARCHES[self._model_name])
                t0 = time.monotonic()
                path, arch = get_model_for_language(self._language, arch)
                self._transcriber = Transcriber(path, arch, update_interval=self._update_interval)
                logger.info("Loaded %s in %.1fs", self.model, time.monotonic() - t0)
            return self._transcriber

    def prewarm(self) -> None:
        self._executor.submit(self.transcriber)

    async def _recognize_impl(self, buffer: AudioBuffer, *, language: NotGivenOr[str] = NOT_GIVEN,
                              conn_options: APIConnectOptions) -> stt.SpeechEvent:
        raise NotImplementedError("MoonshineSTT is streaming-only")

    def stream(self, *, language: NotGivenOr[str] = NOT_GIVEN,
               conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> "MoonshineStream":
        return MoonshineStream(stt=self, conn_options=conn_options)

    async def aclose(self) -> None:
        self._executor.shutdown(wait=False)


class MoonshineStream(stt.RecognizeStream):
    def __init__(self, *, stt: MoonshineSTT, conn_options: APIConnectOptions):
        super().__init__(stt=stt, conn_options=conn_options, sample_rate=SAMPLE_RATE)
        self._owner = stt
        self._pending: list = []  # Moonshine events collected on the worker thread
        self._lines: dict[int, str] = {}  # open line id -> latest text
        self._speaking = False
        self._request_id = uuid.uuid4().hex
        self._flush_requested_at: list[float] = []  # loop time of each flush, in audio order

    def flush(self) -> None:
        self._flush_requested_at.append(asyncio.get_running_loop().time())
        super().flush()

    def _notify(self, method: str, *args) -> None:
        listener = self._owner.listener
        if listener is not None:
            try:
                getattr(listener, method)(*args)
            except Exception:
                logger.exception("stt listener %s failed", method)

    # -- worker-thread side
    def _open(self):
        stream = self._owner.transcriber().create_stream()
        stream.add_listener(self._pending.append)
        stream.start()
        return stream

    def _feed(self, stream, samples: np.ndarray):
        stream.add_audio(samples.tolist(), SAMPLE_RATE)
        out, self._pending[:] = list(self._pending), []
        return out

    def _finalize(self, stream):
        stream.stop()  # completes the open line and emits its final text
        stream.start()
        out, self._pending[:] = list(self._pending), []
        return out

    # -- event-loop side
    def _send(self, kind: stt.SpeechEventType, text: str = "") -> None:
        alts = [stt.SpeechData(language=self._owner._language, text=text)] if text else []
        self._event_ch.send_nowait(stt.SpeechEvent(type=kind, request_id=self._request_id, alternatives=alts))

    def _publish(self, events) -> None:
        from moonshine_voice.transcriber import Error, LineCompleted, LineTextChanged

        for ev in events:
            if isinstance(ev, Error):
                logger.error("moonshine error: %s", ev.error)
                continue
            line = ev.line
            text = (line.text or "").strip()
            if isinstance(ev, LineCompleted):
                self._lines.pop(line.line_id, None)
                if text:
                    if not self._speaking:
                        self._speaking = True
                        self._send(stt.SpeechEventType.START_OF_SPEECH)
                    self._send(stt.SpeechEventType.FINAL_TRANSCRIPT, text)
                    self._notify("on_stt_final", text)
            elif isinstance(ev, LineTextChanged) and text and not line.is_complete:
                if not self._speaking:
                    self._speaking = True
                    self._send(stt.SpeechEventType.START_OF_SPEECH)
                self._lines[line.line_id] = text
                # Interim shows everything still open, so captions don't flicker between lines.
                self._send(stt.SpeechEventType.INTERIM_TRANSCRIPT, " ".join(self._lines.values()))
        if self._speaking and not self._lines and any(isinstance(e, LineCompleted) for e in events):
            self._speaking = False
            self._send(stt.SpeechEventType.END_OF_SPEECH)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        ex = self._owner._executor
        stream = await loop.run_in_executor(ex, self._open)
        chunk: list[np.ndarray] = []
        chunk_len = 0
        target = int(SAMPLE_RATE * FEED_SECONDS)

        async def flush_audio():
            nonlocal chunk, chunk_len
            if not chunk:
                return
            samples = np.concatenate(chunk)
            chunk, chunk_len = [], 0
            self._publish(await loop.run_in_executor(ex, self._feed, stream, samples))
            self._event_ch.send_nowait(stt.SpeechEvent(
                type=stt.SpeechEventType.RECOGNITION_USAGE, request_id=self._request_id,
                recognition_usage=stt.RecognitionUsage(audio_duration=len(samples) / SAMPLE_RATE),
            ))

        try:
            async for item in self._input_ch:
                if isinstance(item, rtc.AudioFrame):
                    pcm = np.frombuffer(item.data, dtype=np.int16)
                    if item.num_channels > 1:
                        pcm = pcm.reshape(-1, item.num_channels).mean(axis=1)
                    chunk.append(pcm.astype(np.float32) / 32768.0)
                    chunk_len += len(pcm)
                    if chunk_len >= target:
                        await flush_audio()
                else:  # end of turn: commit whatever is still open
                    await flush_audio()
                    self._publish(await loop.run_in_executor(ex, self._finalize, stream))
                    requested_at = self._flush_requested_at.pop(0) if self._flush_requested_at else loop.time()
                    self._notify("on_stt_flushed", requested_at)
            await flush_audio()
            self._publish(await loop.run_in_executor(ex, self._finalize, stream))
        finally:
            await loop.run_in_executor(ex, stream.close)


def from_env() -> MoonshineSTT:
    return MoonshineSTT(
        model=os.getenv("MOONSHINE_MODEL", "medium").strip().lower(),
        language=os.getenv("STT_LANGUAGE", "en").strip(),
    )
