"""Build a latency table (Markdown) from interview traces.

Usage (from backend/):  python latency_report.py [traces/*.jsonl ...]
With no arguments it reads every trace in traces/ written by the gated runtime
(traces that contain a silence_gate_passed event; older traces are skipped).

One row per spoken agent reply (ADVANCE / PROBE / REPHRASE), measured on the trace clock:

  speech end     last vad_speech_end before the reply      (candidate goes quiet)
  gate open      silence_gate_passed for the deciding eval  (2 s silence AND STT settled)
  decision       decision event                             (Gemini line 1 parsed)
  first audio    AGENT_SPEAKING playout_started             (candidate hears the agent)

Response latency = first audio - speech end. Gemini runs during the gate, so
"decision wait after gate" is only the part of Gemini time the gate did not hide.
"""

from __future__ import annotations

import argparse
import glob
import os
import statistics

from interview_fsm import read_trace

HERE = os.path.dirname(os.path.abspath(__file__))


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def replies(events: list[dict]) -> list[dict]:
    """One dict of stage timings (seconds) per agent reply that followed a candidate answer."""
    out, speech_end, gates, pending = [], None, {}, None
    for e in events:
        t = e.get("elapsed_ms", 0) / 1000
        name, a = e.get("name"), e.get("attrs", {})
        if e.get("kind") == "transition" and e.get("cause") == "vad_speech_end":
            speech_end = t
        elif name == "silence_gate_passed":
            gates[a.get("eval_id")] = t
        elif name == "decision" and a.get("action") != "WAIT" and speech_end is not None:
            pending = {"speech_end": speech_end, "gate": gates.get(a.get("eval_id")),
                       "decision": t, "ttft": a.get("ttft_s"), "action": a.get("action")}
        elif e.get("kind") == "transition" and e.get("to") == "AGENT_SPEAKING" and pending:
            p, pending = pending, None
            r = {"total": t - p["speech_end"], "to_audio": t - p["decision"], "action": p["action"]}
            if p["gate"] is not None:
                r["gate"] = p["gate"] - p["speech_end"]
                r["after_gate"] = max(0.0, p["decision"] - p["gate"])
            if p["ttft"] is not None:
                r["ttft"] = p["ttft"]
            out.append(r)
    return out


def collect(paths: list[str]):
    rows, tts, used = [], [], []
    for path in paths:
        events = read_trace(path)
        if not any(e.get("name") == "silence_gate_passed" for e in events):
            continue
        used.append(os.path.basename(path))
        rows.extend(replies(events))
        tts += [e["attrs"]["ttfb"] for e in events
                if e.get("kind") == "span" and e.get("name") == "tts" and not e["attrs"].get("cancelled")]
    return rows, tts, used


def table(rows: list[dict], tts: list[float]) -> str:
    def col(k):
        return [r[k] for r in rows if k in r]

    lines = [
        ("Silence gate: speech end to gate open (2 s + STT settle)", col("gate")),
        ("Gemini time to first token (runs during the gate)", col("ttft")),
        ("Decision wait after gate open (Gemini not hidden by gate)", col("after_gate")),
        ("Decision to first audio (KittenTTS + playout)", col("to_audio")),
        ("TTS time to first audio byte, every utterance (KittenTTS, local GPU)", tts),
        ("**Response latency: candidate stops to agent speaks**", col("total")),
    ]
    out = ["| Stage | n | p50 | p90 | mean |", "|---|---:|---:|---:|---:|"]
    for label, v in lines:
        if v:
            out.append(f"| {label} | {len(v)} | {pct(v, .5):.2f} s | {pct(v, .9):.2f} s | {statistics.mean(v):.2f} s |")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    args = ap.parse_args()
    paths = args.paths or sorted(glob.glob(os.path.join(HERE, "traces", "*.jsonl")))
    rows, tts, used = collect(paths)
    print(table(rows, tts))
    print(f"\n_{len(used)} interview(s), {len(rows)} agent replies: {', '.join(used)}_")


if __name__ == "__main__":
    main()
