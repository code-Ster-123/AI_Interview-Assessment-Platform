import React, { useState } from "react";
import { LiveKitRoom } from "@livekit/components-react";
import { VoiceRoom } from "./components/VoiceRoom";
import { EvaluationReportView } from "./components/EvaluationReportView";
import { ResumeQuestionGenerator } from "./components/ResumeQuestionGenerator";
import { Mic, Radio, AlertCircle, Sparkles, FileText, CheckCircle2, X } from "lucide-react";
import "./App.css";

const AUDIO_CAPTURE_CONSTRAINTS = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
  channelCount: 1,
  sampleRate: 48000,
  googEchoCancellation: true,
  googAutoGainControl: true,
  googNoiseSuppression: true,
  googHighpassFilter: true,
};

function App() {
  const [backendUrl, setBackendUrl] = useState("http://localhost:8080");
  const [roomName, setRoomName] = useState("gemini-voice-room");
  const [identity, setIdentity] = useState(`candidate-${Math.floor(Math.random() * 1000)}`);

  const [token, setToken] = useState(null);
  const [livekitUrl, setLivekitUrl] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState(null);

  // App navigation state: "assessment" | "interview" | "evaluation"
  const [viewMode, setViewMode] = useState("assessment");
  const [currentReport, setCurrentReport] = useState(null);
  const [availableReports, setAvailableReports] = useState([]);
  const [loadingReport, setLoadingReport] = useState(false);

  // Bridge state: Stores custom question bank generated from resume
  const [customSession, setCustomSession] = useState(null);

  const connectToAgent = async () => {
    setIsLoading(true);
    setError(null);
    try {
      const trimmedBackend = backendUrl.replace(/\/+$/, "");
      const sessionParam = customSession?.sessionId
        ? `&session_id=${encodeURIComponent(customSession.sessionId)}`
        : "";
      const res = await fetch(
        `${trimmedBackend}/api/token?room_name=${encodeURIComponent(roomName)}&identity=${encodeURIComponent(identity)}${sessionParam}`
      );

      if (!res.ok) {
        const errorData = await res.json().catch(() => ({}));
        throw new Error(errorData.detail || `Server returned HTTP ${res.status}`);
      }

      const data = await res.json();
      if (!data.token || !data.server_url) {
        throw new Error("Invalid token response from backend");
      }

      setToken(data.token);
      setLivekitUrl(data.server_url);
    } catch (err) {
      console.error("Connection error:", err);
      setError(err.message || "Failed to fetch token from backend server.");
    } finally {
      setIsLoading(false);
    }
  };

  const pollAndLoadEvaluation = async (candidateIdentity) => {
    setLoadingReport(true);
    setError(null);
    const trimmedBackend = backendUrl.replace(/\/+$/, "");

    // Poll every 1.5s for up to 18 attempts (~27 seconds max)
    let attempts = 0;
    const maxAttempts = 18;

    while (attempts < maxAttempts) {
      attempts++;
      try {
        // 1. Check if specific candidate status is completed
        const statusRes = await fetch(
          `${trimmedBackend}/api/evaluations/status/${encodeURIComponent(candidateIdentity)}`
        );
        if (statusRes.ok) {
          const statusData = await statusRes.json();
          if (statusData.status === "COMPLETED" && statusData.filename) {
            const reportRes = await fetch(
              `${trimmedBackend}/api/evaluations/${encodeURIComponent(statusData.filename)}`
            );
            if (reportRes.ok) {
              const reportJson = await reportRes.json();
              const listRes = await fetch(`${trimmedBackend}/api/evaluations`);
              const listData = listRes.ok ? await listRes.json() : [];
              setCurrentReport(reportJson.report);
              setAvailableReports(listData);
              setLoadingReport(false);
              return;
            }
          }
        }

        // 2. Also check /api/evaluations/latest
        const latestRes = await fetch(`${trimmedBackend}/api/evaluations/latest`);
        if (latestRes.ok) {
          const latestData = await latestRes.json();
          if (
            latestData?.report?.candidate_id === candidateIdentity ||
            attempts >= 3 // If several seconds passed, accept latest report
          ) {
            const listRes = await fetch(`${trimmedBackend}/api/evaluations`);
            const listData = listRes.ok ? await listRes.json() : [];
            setCurrentReport(latestData.report);
            setAvailableReports(listData);
            setLoadingReport(false);
            return;
          }
        }
      } catch (err) {
        console.warn("Polling evaluation error:", err);
      }

      await new Promise((resolve) => setTimeout(resolve, 1500));
    }

    // Fallback if polling timed out: attempt one final fetch of latest report
    try {
      const latestRes = await fetch(`${trimmedBackend}/api/evaluations/latest`);
      if (latestRes.ok) {
        const latestData = await latestRes.json();
        const listRes = await fetch(`${trimmedBackend}/api/evaluations`);
        setCurrentReport(latestData.report);
        setAvailableReports(listRes.ok ? await listRes.json() : []);
      } else {
        setError("Evaluation report is still generating. Click 'Evaluation' in a moment to refresh.");
      }
    } catch (e) {
      setError("Evaluation report is still generating. Click 'Evaluation' in a moment to refresh.");
    } finally {
      setLoadingReport(false);
    }
  };

  const handleDisconnect = async () => {
    const candidateIdentity = identity;
    setToken(null);
    setLivekitUrl(null);
    setViewMode("evaluation");
    await pollAndLoadEvaluation(candidateIdentity);
  };

  const loadLatestReport = async () => {
    setLoadingReport(true);
    setError(null);
    try {
      const trimmedBackend = backendUrl.replace(/\/+$/, "");
      const [latestRes, listRes] = await Promise.all([
        fetch(`${trimmedBackend}/api/evaluations/latest`),
        fetch(`${trimmedBackend}/api/evaluations`),
      ]);

      if (!latestRes.ok) {
        throw new Error("No evaluation report found yet. Complete an interview first!");
      }

      const latestData = await latestRes.json();
      const listData = listRes.ok ? await listRes.json() : [];

      setCurrentReport(latestData.report);
      setAvailableReports(listData);
      setViewMode("evaluation");
    } catch (err) {
      console.error("Error loading evaluation:", err);
      setError(err.message || "Failed to load evaluation report.");
    } finally {
      setLoadingReport(false);
    }
  };

  const loadSpecificReport = async (filename) => {
    setLoadingReport(true);
    setError(null);
    try {
      const trimmedBackend = backendUrl.replace(/\/+$/, "");
      const res = await fetch(`${trimmedBackend}/api/evaluations/${filename}`);
      if (!res.ok) throw new Error(`Could not load report ${filename}`);
      const data = await res.json();
      setCurrentReport(data.report);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoadingReport(false);
    }
  };

  const handleStartInterviewWithResume = (sessionData) => {
    setCustomSession(sessionData);
    if (sessionData.candidateId) {
      setIdentity(sessionData.candidateId);
    }
    setViewMode("interview");
  };

  return (
    <div className="app-container">
      {/* Global Header */}
      <header className="header">
        <div className="brand">
          <div className="brand-icon">
            <Radio size={20} color="#ffffff" />
          </div>
          <div>
            <div className="brand-title">AI Technical Interview Suite</div>
            <div className="brand-subtitle">Gemini 3.1 Flash-Lite & Live Duplex Voice</div>
          </div>
        </div>

        {/* Navigation Tabs */}
        <div style={{ display: "flex", alignItems: "center", gap: "1rem" }}>
          <div className="nav-tabs">
            <button
              className={`nav-tab ${viewMode === "assessment" ? "active" : ""}`}
              onClick={() => setViewMode("assessment")}
              title="Personalized Resume Question Generator"
            >
              <Sparkles size={15} />
              <span>Question Generator</span>
            </button>
            <button
              className={`nav-tab ${viewMode === "interview" ? "active" : ""}`}
              onClick={() => setViewMode("interview")}
              title="Real-time Full-Duplex Voice Interview"
            >
              <Radio size={15} />
              <span>Voice Interview</span>
              {customSession && <span className="active-bank-indicator-dot" title="Personalized bank loaded" />}
            </button>
            <button
              className={`nav-tab ${viewMode === "evaluation" ? "active" : ""}`}
              onClick={loadLatestReport}
              disabled={loadingReport}
              title="View Post-Interview Hiring Reports"
            >
              <FileText size={15} />
              <span>{loadingReport ? "Loading..." : "Evaluation"}</span>
            </button>
          </div>

          <span style={{ fontSize: "0.8rem", color: "#64748b" }}>
            {token ? (
              <span style={{ color: "#34d399", display: "inline-flex", alignItems: "center", gap: "6px" }}>
                <span className="status-dot active" /> Interview Live
              </span>
            ) : (
              "Ready"
            )}
          </span>
        </div>
      </header>

      {/* Main Content Area */}
      <main className="main-content">
        {error && (
          <div className="error-banner">
            <AlertCircle size={18} />
            <span>{error}</span>
          </div>
        )}

        {/* 1. Resume Assessment Question Generator View */}
        {viewMode === "assessment" && (
          <ResumeQuestionGenerator
            backendUrl={backendUrl}
            onStartInterview={handleStartInterviewWithResume}
          />
        )}

        {/* 2. Hiring Evaluation Report View */}
        {viewMode === "evaluation" && (
          <EvaluationReportView
            report={currentReport}
            onBack={() => setViewMode("assessment")}
            allReports={availableReports}
            onSelectReport={loadSpecificReport}
            isLoading={loadingReport}
          />
        )}

        {/* 3. Live Voice Interview View */}
        {viewMode === "interview" && (
          !token ? (
            <div className="glass-card">
              <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "0.25rem" }}>
                <Sparkles size={20} color="#818cf8" />
                <h2 className="card-title" style={{ margin: 0 }}>Start Technical Interview</h2>
              </div>
              <p className="card-desc">
                Real-time duplex technical assessment with adaptive mandate probing, injection defense, and automated hiring evaluation reports.
              </p>

              {/* Personalized Question Bank Active Callout */}
              {customSession ? (
                <div className="custom-bank-active-card">
                  <div className="custom-bank-header">
                    <div className="custom-bank-title">
                      <CheckCircle2 size={16} className="bank-check-icon" />
                      <span>Personalized Resume Question Bank Active</span>
                    </div>
                    <button
                      className="clear-bank-btn"
                      onClick={() => setCustomSession(null)}
                      title="Revert back to default ML Engineer questions"
                    >
                      <X size={14} /> Clear
                    </button>
                  </div>
                  <div className="custom-bank-body">
                    Grounded in <strong>{customSession.filename}</strong> (Role: <em>{customSession.roleTitle}</em>)
                    <div className="bank-phases-row">
                      <span className="phase-pill situational">1. Situational</span>
                      <span className="phase-pill behavioural">2. Behavioural</span>
                      <span className="phase-pill technical">3. Technical</span>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="default-bank-notice">
                  <span>ℹ️ Using default question bank (Senior Machine Learning Engineer).</span>
                  <button
                    className="switch-to-generator-link"
                    onClick={() => setViewMode("assessment")}
                  >
                    Upload Resume for Personalized Questions →
                  </button>
                </div>
              )}

              <div className="input-group">
                <label className="input-label">Backend Token Server URL</label>
                <input
                  type="text"
                  className="input-field"
                  value={backendUrl}
                  onChange={(e) => setBackendUrl(e.target.value)}
                  placeholder="http://localhost:8080"
                />
              </div>

              <div className="input-group">
                <label className="input-label">Room Identifier</label>
                <input
                  type="text"
                  className="input-field"
                  value={roomName}
                  onChange={(e) => setRoomName(e.target.value)}
                  placeholder="gemini-voice-room"
                />
              </div>

              <div className="input-group">
                <label className="input-label">Candidate Identity</label>
                <input
                  type="text"
                  className="input-field"
                  value={identity}
                  onChange={(e) => setIdentity(e.target.value)}
                  placeholder="candidate-001"
                />
              </div>

              <div style={{ background: "rgba(99, 102, 241, 0.08)", border: "1px solid rgba(99, 102, 241, 0.2)", borderRadius: "8px", padding: "0.75rem", marginBottom: "1.25rem" }}>
                <div style={{ fontSize: "0.8rem", color: "#a5b4fc", fontWeight: 600, marginBottom: "4px" }}>
                  💡 Open Speaker AEC Calibration
                </div>
                <div style={{ fontSize: "0.75rem", color: "#cbd5e1", lineHeight: 1.4 }}>
                  Client acoustic cancellation is enforced. If running over laptop speakers, push Spacebar or mute to interrupt smoothly.
                </div>
              </div>

              <button
                className="btn-primary"
                onClick={connectToAgent}
                disabled={isLoading}
              >
                {isLoading ? (
                  <>
                    <span className="spinner" />
                    <span>Connecting...</span>
                  </>
                ) : (
                  <>
                    <Mic size={18} />
                    <span>
                      {customSession
                        ? "Join Voice Interview (Resume Bank Loaded)"
                        : "Join Voice Interview Room"}
                    </span>
                  </>
                )}
              </button>
            </div>
          ) : (
            <LiveKitRoom
              serverUrl={livekitUrl}
              token={token}
              connect={true}
              audio={AUDIO_CAPTURE_CONSTRAINTS}
              video={false}
              options={{
                publishDefaults: {
                  audioCaptureDefaults: AUDIO_CAPTURE_CONSTRAINTS,
                },
              }}
              onDisconnected={handleDisconnect}
              data-lk-theme="default"
            >
              <VoiceRoom onDisconnect={handleDisconnect} />
            </LiveKitRoom>
          )
        )}
      </main>
    </div>
  );
}

export default App;
