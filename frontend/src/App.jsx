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
  const [backendUrl, setBackendUrl] = useState(() => {
    return (
      localStorage.getItem("interview_backend_url") ||
      import.meta.env.VITE_BACKEND_URL ||
      "http://localhost:8080"
    );
  });

  const handleUpdateBackendUrl = (newUrl) => {
    const trimmed = (newUrl || "").trim().replace(/\/+$/, "");
    if (trimmed) {
      setBackendUrl(trimmed);
      localStorage.setItem("interview_backend_url", trimmed);
    }
  };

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
  const [sessionStartTime, setSessionStartTime] = useState(null);

  // Bridge state: Stores custom question bank generated from resume
  const [customSession, setCustomSession] = useState(null);
  // Role used when there is no resume-based question bank (any profession)
  const [roleTitle, setRoleTitle] = useState("");

  const connectToAgent = async () => {
    setIsLoading(true);
    setError(null);
    setCurrentReport(null); // Clear previous reports before joining call
    const now = Date.now() / 1000;
    setSessionStartTime(now);

    try {
      const trimmedBackend = backendUrl.replace(/\/+$/, "");
      const sessionParam = customSession?.sessionId
        ? `&session_id=${encodeURIComponent(customSession.sessionId)}`
        : "";
      const roleParam = !customSession && roleTitle.trim()
        ? `&role_title=${encodeURIComponent(roleTitle.trim())}`
        : "";
      const res = await fetch(
        `${trimmedBackend}/api/token?room_name=${encodeURIComponent(roomName)}&identity=${encodeURIComponent(identity)}${sessionParam}${roleParam}`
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

  const pollAndLoadEvaluation = async (candidateIdentity, startTime) => {
    setLoadingReport(true);
    setCurrentReport(null); // Never display a stale report while waiting
    setError(null);
    const trimmedBackend = backendUrl.replace(/\/+$/, "");

    // Poll every 1.5s for up to 30 attempts (~45 seconds max)
    let attempts = 0;
    const maxAttempts = 30;

    while (attempts < maxAttempts) {
      attempts++;
      try {
        const sinceParam = startTime ? `?since=${startTime}` : "";
        const statusRes = await fetch(
          `${trimmedBackend}/api/evaluations/status/${encodeURIComponent(candidateIdentity)}${sinceParam}`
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
      } catch (err) {
        console.warn("Polling evaluation error:", err);
      }

      await new Promise((resolve) => setTimeout(resolve, 1500));
    }

    setLoadingReport(false);
    setError("Evaluation report is still generating in the background. Please wait a moment and refresh.");
  };

  const handleDisconnect = async () => {
    const candidateIdentity = identity;
    const startTime = sessionStartTime || (Date.now() / 1000 - 90);
    setToken(null);
    setLivekitUrl(null);
    setCurrentReport(null); // Clear previous reports immediately
    setViewMode("evaluation");
    await pollAndLoadEvaluation(candidateIdentity, startTime);
  };

  const handleOpenEvaluationTab = async () => {
    setViewMode("evaluation");
    // Refresh history list for manual selection, but DO NOT overwrite currentReport with stale data
    try {
      const trimmedBackend = backendUrl.replace(/\/+$/, "");
      const listRes = await fetch(`${trimmedBackend}/api/evaluations`);
      if (listRes.ok) {
        const listData = await listRes.json();
        setAvailableReports(listData);
      }
    } catch (e) {
      console.warn("Could not load reports list:", e);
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
            <div className="brand-title">AI Interview Suite</div>
            <div className="brand-subtitle">Gemini LLM with self-hosted Parakeet STT and Kitten TTS</div>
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
              title="Live voice interview"
            >
              <Radio size={15} />
              <span>Voice Interview</span>
              {customSession && <span className="active-bank-indicator-dot" title="Personalized bank loaded" />}
            </button>
            <button
              className={`nav-tab ${viewMode === "evaluation" ? "active" : ""}`}
              onClick={handleOpenEvaluationTab}
              disabled={loadingReport}
              title="View Post-Interview Hiring Reports"
            >
              <FileText size={15} />
              <span>{loadingReport ? "Loading..." : "Evaluation"}</span>
            </button>
          </div>

          <span style={{ fontSize: "0.8rem", color: "var(--graphite)" }}>
            {token ? (
              <span style={{ color: "var(--live)", display: "inline-flex", alignItems: "center", gap: "6px" }}>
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
            onUpdateBackendUrl={handleUpdateBackendUrl}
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
                <Sparkles size={20} color="#2B4C7E" />
                <h2 className="card-title" style={{ margin: 0 }}>Start an interview</h2>
              </div>
              <p className="card-desc">
                A live voice interview for any role. The interviewer adapts its follow-ups to the role, and you get an evaluation report when it ends.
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
                      title="Switch back to the general question bank"
                    >
                      <X size={14} /> Clear
                    </button>
                  </div>
                  <div className="custom-bank-body">
                    Grounded in <strong>{customSession.filename}</strong> (Role: <em>{customSession.roleTitle}</em>)
                    <div className="bank-phases-row">
                      <span className="phase-pill situational">1. Situational</span>
                      <span className="phase-pill behavioural">2. Behavioural</span>
                      <span className="phase-pill technical">3. Role-specific</span>
                    </div>
                  </div>
                </div>
              ) : (
                <>
                  <div className="input-group">
                    <label className="input-label" htmlFor="role-title">Role you're hiring for</label>
                    <input
                      id="role-title"
                      type="text"
                      className="input-field"
                      value={roleTitle}
                      onChange={(e) => setRoleTitle(e.target.value)}
                      placeholder="e.g. Registered Nurse, Account Executive, Backend Engineer"
                    />
                  </div>
                  <div className="default-bank-notice">
                    <span>
                      Using the general question bank{roleTitle.trim() ? `, tailored to ${roleTitle.trim()}` : ""}.
                    </span>
                    <button
                      className="switch-to-generator-link"
                      onClick={() => setViewMode("assessment")}
                    >
                      Upload a resume for personalised questions
                    </button>
                  </div>
                </>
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

              <div style={{ background: "var(--accent-wash)", border: "1px solid var(--accent-line)", borderRadius: "8px", padding: "0.75rem", marginBottom: "1.25rem" }}>
                <div style={{ fontSize: "0.8rem", color: "var(--accent)", fontWeight: 600, marginBottom: "4px" }}>
                  💡 Open Speaker AEC Calibration
                </div>
                <div style={{ fontSize: "0.75rem", color: "var(--ink)", lineHeight: 1.4 }}>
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
