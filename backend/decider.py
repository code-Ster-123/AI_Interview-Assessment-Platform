"""One streamed LLM call per completed candidate turn.

The model writes the action on its first line and the words to speak after it. `decide()` returns
as soon as the action is known (about the model's first token); the rest of the reply is exposed
as an async iterator that can be passed straight to `session.say()`, so KittenTTS starts speaking
on the first sentence while the model is still writing.
"""
import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

from livekit.agents import llm

from prompts import ACTIONS

_MARKUP = re.compile(r"[*_#`~>|]")


@dataclass
class Decision:
    action: str                    # ADVANCE | PROBE | REPHRASE (or UNKNOWN if unparseable)
    ttft: float                    # seconds until the first token
    decided_after: float           # seconds until the action line was complete
    raw_action: str = ""
    _stream: Optional[llm.LLMStream] = None
    _leftover: str = ""
    spoken: list[str] = field(default_factory=list)  # filled as the text is consumed

    async def _line2(self) -> AsyncIterator[str]:
        """Raw text of line 2 only. Anything the model writes after it is never read."""
        async def source():
            if self._leftover:
                yield self._leftover
            if self._stream is not None:
                async for c in self._stream:
                    delta = c.delta.content if c.delta else None
                    if delta:
                        yield delta

        started = False
        async for d in source():
            if not started:
                d = d.lstrip()
                if not d:
                    continue
                started = True
            if "\n" in d:
                head = d.split("\n", 1)[0]
                if head:
                    yield head
                return
            yield d

    async def text(self) -> AsyncIterator[str]:
        """Line 2, cleaned for TTS and streamed. Consume at most once."""
        try:
            async for d in self._line2():
                d = _MARKUP.sub("", d)
                self.spoken.append(d)
                yield d
        finally:
            await self.close()

    async def full_text(self) -> str:
        async for _ in self.text():
            pass
        return self.spoken_text

    @property
    def spoken_text(self) -> str:
        return re.sub(r"\s+", " ", "".join(self.spoken)).strip()

    async def close(self) -> None:
        if self._stream is not None:
            stream, self._stream = self._stream, None
            try:
                await stream.aclose()
            except Exception:
                pass


def build_context(instructions: str, dialog: list[tuple[str, str]]) -> llm.ChatContext:
    """dialog: [(speaker, text)] for the active question, ending with the candidate's turn."""
    ctx = llm.ChatContext()
    ctx.add_message(role="system", content=instructions)
    for speaker, text in dialog:
        ctx.add_message(role="user" if speaker == "candidate" else "assistant", content=text)
    return ctx


def parse_action(first_line: str) -> str:
    word = re.sub(r"[^A-Z]", " ", first_line.upper()).split()
    return word[0] if word and word[0] in ACTIONS else "UNKNOWN"


async def decide(engine: llm.LLM, ctx: llm.ChatContext, timeout: float = 10.0) -> Decision:
    """Start the call and return once the action line is complete. Raises on error/timeout."""
    t0 = time.perf_counter()
    stream = engine.chat(chat_ctx=ctx)
    buf, ttft = "", None
    try:
        async def read_action_line():
            nonlocal buf, ttft
            async for c in stream:
                delta = c.delta.content if c.delta else None
                if not delta:
                    continue
                if ttft is None:
                    ttft = time.perf_counter() - t0
                buf += delta
                if "\n" in buf.lstrip():
                    return
        await asyncio.wait_for(read_action_line(), timeout=timeout)
    except BaseException:
        try:
            await stream.aclose()
        except Exception:
            pass
        raise

    text = buf.lstrip()
    first, _, rest = text.partition("\n")
    return Decision(
        action=parse_action(first),
        raw_action=first.strip()[:40],
        ttft=ttft if ttft is not None else time.perf_counter() - t0,
        decided_after=time.perf_counter() - t0,
        _stream=stream,
        _leftover=rest.lstrip(),
    )
