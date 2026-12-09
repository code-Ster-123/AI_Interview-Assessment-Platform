import React, { useState, useEffect } from "react";
import {
  useVoiceAssistant,
  RoomAudioRenderer,
  useLocalParticipant,
  useRoomContext,
  useConnectionState,
} from "@livekit/components-react";
import { ConnectionState } from "livekit-client";
import {
  Mic,
  MicOff,
  PhoneOff,
  Bot,
  Sparkles,
  Radio,
  Volume2,
  Headphones,
  Hand,
} from "lucide-react";
import { AudioVisualizer } from "./AudioVisualizer";

export function VoiceRoom({ onDisconnect }) {
  const room = useRoomContext();
  const connectionState = useConnectionState();
  const { state: agentState, audioTrack: agentAudioTrack } = useVoiceAssistant();
  const { localParticipant, isMicrophoneEnabled } = useLocalParticipant();

  const [transcripts, setTranscripts] = useState([]);
  const [micActive, setMicActive] = useState(true);
  const [isConcluding, setIsConcluding] = useState(false);

  // Echo Shield (Speaker Mode): auto-gates mic while agent speaks to prevent acoustic echo
  const [echoShield, setEchoShield] = useState(true);
  const isAgentSpeaking = agentState === "speaking";

  // Set when the agent reports its closing remarks are done. We only switch to the
  // evaluation page once the interviewer's audio has actually stopped on this device.
  const [exitRequested, setExitRequested] = useState(false);
  useEffect(() => {
    if (!exitRequested) return;
    const leave = () => {
      if (room) room.disconnect();
      if (onDisconnect) onDisconnect();
    };
    // Still speaking: wait for the state to change (safety net in case it never does).
    if (isAgentSpeaking) {
      const fallback = setTimeout(leave, 20000);
      return () => clearTimeout(fallback);
    }
    // Speech ended: short tail so the last syllable isn't clipped by the jitter buffer.
    const tail = setTimeout(leave, 1200);
    return () => clearTimeout(tail);
  }, [exitRequested, isAgentSpeaking, room, onDisconnect]);

  const handleEndCall = () => {
    if (isConcluding) {
      // Second click: force immediate skip to evaluation report
      if (room) room.disconnect();
      if (onDisconnect) onDisconnect();
      return;
    }

    setIsConcluding(true);

    // Mute candidate mic immediately so ambient noise doesn't interrupt closing remarks
    if (room?.localParticipant) {
      try {
        room.localParticipant.setMicrophoneEnabled(false);
        setMicActive(false);
      } catch (me) {
        console.warn("Could not mute microphone:", me);
      }
    }

    // Send signal to Voice Agent to speak a warm concluding goodbye
    if (room?.localParticipant) {
      try {
        const payload = new TextEncoder().encode(JSON.stringify({ type: "END_INTERVIEW" }));
        room.localParticipant.publishData(payload, { reliable: true, topic: "interview_control" });
      } catch (e) {
        console.warn("Could not publish END_INTERVIEW signal:", e);
      }
    }
    // No timer here: we leave only when the agent sends CONCLUSION_COMPLETED and its
    // audio has stopped (see the exitRequested effect). Clicking again skips immediately.
  };

  // Sync mic active state
  useEffect(() => {
    setMicActive(isMicrophoneEnabled);
  }, [isMicrophoneEnabled]);

  // Echo Shield Auto-Gate:
  // When using open speakers, temporarily gate mic while agent speaks so speaker audio
  // does not re-enter the mic and trigger premature barge-in cancellations.
  useEffect(() => {
    if (!echoShield || !localParticipant) return;

    if (isAgentSpeaking) {
      localParticipant.setMicrophoneEnabled(false);
    } else {
      localParticipant.setMicrophoneEnabled(true);
    }
  }, [isAgentSpeaking, echoShield, localParticipant]);

  // Spacebar push-to-interrupt listener
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.code === "Space" && e.target.tagName !== "INPUT") {
        e.preventDefault();
        if (localParticipant) {
          localParticipant.setMicrophoneEnabled(true);
        }
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [localParticipant]);

  // Listen to transcription and data messages from the agent
  useEffect(() => {
    if (!room) return;

    const handleDataReceived = (payload, participant, kind, topic) => {
      try {
        const text = new TextDecoder().decode(payload);
        const data = JSON.parse(text);
        if (data.type === "INTERVIEW_CONCLUDING") {
          setIsConcluding(true);
          if (room?.localParticipant) {
            try {
              room.localParticipant.setMicrophoneEnabled(false);
              setMicActive(false);
            } catch (me) {
              console.warn("Could not mute microphone:", me);
            }
          }
          return;
        }
        if (data.type === "CONCLUSION_COMPLETED") {
          // Don't leave yet: the goodbye audio is still buffered client-side.
          setExitRequested(true);
          return;
        }
        if (data.type === "transcription" || data.message) {
          setTranscripts((prev) => [
            ...prev,
            {
              sender: participant?.isAgent ? "Agent" : "User",
              text: data.message || data.text,
              time: new Date().toLocaleTimeString(),
            },
          ]);
        }
      } catch (e) {
        // Raw text message
        const text = new TextDecoder().decode(payload);
        setTranscripts((prev) => [
          ...prev,
          {
            sender: participant?.isAgent ? "Agent" : "User",
            text,
            time: new Date().toLocaleTimeString(),
          },
        ]);
      }
    };

    room.on("dataReceived", handleDataReceived);
    return () => {
      room.off("dataReceived", handleDataReceived);
    };
  }, [room]);

  // LiveKit Agents 1.x publishes live captions as text streams on "lk.transcription":
  // the agent's speech arrives as incremental chunks, the candidate's (Moonshine STT) as one
  // segment per spoken line. Consecutive segments from the same speaker are one answer, so they
  // share one log entry: each segment's text is kept by id (it updates live) and joined in order.
  useEffect(() => {
    if (!room) return;
    const TOPIC = "lk.transcription";

    const handleTranscription = async (reader, participantInfo) => {
      const attrs = reader.info?.attributes || {};
      const segmentId = attrs["lk.segment_id"] || reader.info?.id;
      const sender = participantInfo?.identity === room.localParticipant?.identity ? "User" : "Agent";
      const time = new Date().toLocaleTimeString();
      let text = "";
      try {
        for await (const chunk of reader) {
          text += chunk;
          const current = text;
          setTranscripts((prev) => {
            const next = prev.slice();
            let idx = next.findIndex((t) => t.order?.includes(segmentId));
            if (idx === -1) {
              const last = next[next.length - 1];
              if (last?.order && last.sender === sender) {
                idx = next.length - 1;  // same speaker still talking: extend their entry
                next[idx] = { ...last, order: [...last.order, segmentId] };
              } else {
                next.push({ id: segmentId, sender, time, order: [segmentId], parts: {} });
                idx = next.length - 1;
              }
            } else {
              next[idx] = { ...next[idx] };
            }
            const entry = next[idx];
            entry.parts = { ...entry.parts, [segmentId]: current };
            entry.text = entry.order.map((s) => entry.parts[s] || "").join(" ").replace(/\s+/g, " ").trim();
            return next;
          });
        }
      } catch (e) {
        console.warn("Transcription stream error:", e);
      }
    };

    room.registerTextStreamHandler(TOPIC, handleTranscription);
    return () => {
      room.unregisterTextStreamHandler(TOPIC);
    };
  }, [room]);

  const toggleMicrophone = async () => {
    if (localParticipant) {
      const nextState = !micActive;
      await localParticipant.setMicrophoneEnabled(nextState);
      setMicActive(nextState);
    }
  };

  const handleManualInterrupt = async () => {
    if (localParticipant) {
      await localParticipant.setMicrophoneEnabled(true);
      setMicActive(true);
    }
  };

  const getStatusText = () => {
    if (connectionState === ConnectionState.Connecting) return "Connecting...";
    switch (agentState) {
      case "listening":
        return "Listening to you...";
      case "thinking":
        return "Interviewer is thinking...";
      case "speaking":
        return "Interviewer is speaking...";
      default:
        return "Agent Ready";
    }
  };

  const getOrbStateClass = () => {
    switch (agentState) {
      case "speaking":
        return "speaking";
      case "thinking":
        return "thinking";
      case "listening":
        return "listening";
      default:
        return "";
    }
  };

  return (
    <div className="agent-room">
      {/* Ensures agent audio is played through browser speakers */}
      <RoomAudioRenderer />

      {/* Top Status & Mode Header */}
      <div style={{ display: "flex", gap: "10px", alignItems: "center", flexWrap: "wrap", justifyContent: "center" }}>
        <div className="status-badge">
          <span className={`status-dot ${agentState || "active"}`} />
          <span>{getStatusText()}</span>
        </div>

        {/* Speaker Mode / Echo Shield Toggle Button */}
        <button
          className={`echo-shield-badge ${echoShield ? "shield-active" : "shield-inactive"}`}
          onClick={() => setEchoShield(!echoShield)}
          title={echoShield ? "Click to switch to Headphone Mode" : "Click to switch to Speaker Mode (Echo Shield)"}
        >
          {echoShield ? <Volume2 size={14} /> : <Headphones size={14} />}
          <span>{echoShield ? "Speaker Mode (Echo Shield ON)" : "Headphone Mode (Full Duplex)"}</span>
        </button>
      </div>

      {/* Center Dynamic AI Orb */}
      <div className="orb-container">
        <div className="orb-ring" />
        <div className={`orb-core ${getOrbStateClass()}`}>
          {agentState === "speaking" ? (
            <Radio size={54} color="#ffffff" />
          ) : agentState === "thinking" ? (
            <Sparkles size={54} color="#ffffff" />
          ) : (
            <Bot size={54} color="#ffffff" />
          )}
        </div>
      </div>

      {/* Live Audio Visualizer for Agent Voice */}
      <AudioVisualizer audioTrack={agentAudioTrack} state={agentState} />

      {/* Barge-in Quick Interrupt Pill (shown when agent is speaking in speaker mode) */}
      {echoShield && isAgentSpeaking && (
        <button
          className="interrupt-pill-btn"
          onClick={handleManualInterrupt}
          title="Interrupt the interviewer and speak"
        >
          <Hand size={14} />
          <span>Tap or press <strong>Space</strong> to interrupt</span>
        </button>
      )}

      {/* Graceful Conclusion Status Banner */}
      {isConcluding && (
        <div className="concluding-callout-banner">
          <Sparkles size={16} className="sparkle-icon" />
          <span>The interviewer is delivering concluding remarks... (Click End Call again to skip directly to evaluation)</span>
        </div>
      )}

      {/* Control Panel */}
      <div className="controls-panel">
        <button
          className={`control-btn ${micActive ? "active" : ""}`}
          onClick={toggleMicrophone}
          disabled={isConcluding}
          title={micActive ? "Mute Microphone" : "Unmute Microphone"}
        >
          {micActive ? <Mic size={20} /> : <MicOff size={20} />}
        </button>

        <button
          className={`control-btn danger ${isConcluding ? "concluding-active" : ""}`}
          onClick={handleEndCall}
          title={isConcluding ? "Click again to skip immediately to evaluation" : "End Conversation & View Evaluation"}
        >
          <PhoneOff size={20} />
        </button>
      </div>

      {/* Transcript container */}
      <div className="transcript-card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.5rem" }}>
          <span style={{ fontSize: "0.75rem", color: "var(--graphite)", fontWeight: "600" }}>
            Conversation Log
          </span>
          <span style={{ fontSize: "0.72rem", color: "var(--graphite)" }}>
            {echoShield ? "AEC + Echo Shield Active" : "Full Duplex (Headphones)"}
          </span>
        </div>

        {transcripts.length === 0 ? (
          <div style={{ color: "var(--graphite)", fontSize: "0.85rem", fontStyle: "italic", textAlign: "center", padding: "1rem" }}>
            Speak into your microphone to talk with the interviewer.
          </div>
        ) : (
          transcripts.map((t, idx) => (
            <div key={t.id || idx} className="transcript-entry">
              <span className={`transcript-sender ${t.sender.toLowerCase()}`}>
                {t.sender} <span style={{ opacity: 0.5 }}>{t.time}</span>
              </span>
              <span className="transcript-text">{t.text}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
