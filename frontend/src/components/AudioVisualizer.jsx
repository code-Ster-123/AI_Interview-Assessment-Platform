import React, { useEffect, useRef } from "react";
import { useVoiceAssistant, BarVisualizer } from "@livekit/components-react";

export function AudioVisualizer({ audioTrack, state }) {
  const canvasRef = useRef(null);

  return (
    <div className="visualizer-wrapper">
      {audioTrack ? (
        <BarVisualizer
          state={state}
          barCount={15}
          trackRef={audioTrack}
          options={{ minHeight: 8, maxHeight: 42 }}
          style={{ width: "100%", height: "100%" }}
        />
      ) : (
        <div style={{ display: "flex", gap: "6px", alignItems: "center", height: "100%" }}>
          {Array.from({ length: 15 }).map((_, i) => (
            <div
              key={i}
              style={{
                width: "4px",
                height: `${8 + Math.sin(i) * 6}px`,
                backgroundColor: "rgba(255, 255, 255, 0.15)",
                borderRadius: "3px",
              }}
            />
          ))}
        </div>
      )}
    </div>
  );
}
