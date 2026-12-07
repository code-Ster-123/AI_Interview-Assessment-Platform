import React, { useState, useRef, useEffect } from "react";
import {
  UploadCloud,
  FileText,
  CheckCircle2,
  Clock,
  Sparkles,
  RefreshCw,
  AlertCircle,
  HelpCircle,
  Briefcase,
  Layers,
  ChevronRight,
  ShieldCheck,
  Radio,
} from "lucide-react";

const STAGES = [
  { id: 1, title: "Extracting Resume", desc: "Parsing document structure & page text via PyMuPDF" },
  { id: 2, title: "Building Candidate Profile", desc: "Synthesizing skills, experience & verified evidence" },
  { id: 3, title: "Generating Interview Questions", desc: "Writing situational, behavioural and role-specific questions" },
  { id: 4, title: "Validating Questions", desc: "Checking evidence grounding, relevance & difficulty" },
];

export function ResumeQuestionGenerator({
  backendUrl = "http://localhost:8080",
  onUpdateBackendUrl,
  onStartInterview,
}) {
  const [file, setFile] = useState(null);
  const [fileSizeStr, setFileSizeStr] = useState("");
  const [isDragging, setIsDragging] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [activeStage, setActiveStage] = useState(1);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);
  // Optional: the role being hired for. Left empty, it is inferred from the resume.
  const [roleTitle, setRoleTitle] = useState("");
  const fileInputRef = useRef(null);

  // Animate stages during loading
  useEffect(() => {
    let interval;
    if (isLoading) {
      setActiveStage(1);
      interval = setInterval(() => {
        setActiveStage((prev) => (prev < 4 ? prev + 1 : prev));
      }, 1400);
    }
    return () => clearInterval(interval);
  }, [isLoading]);

  const formatFileSize = (bytes) => {
    if (!bytes) return "0 B";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(2) + " MB";
  };

  const handleFileSelect = (selectedFile) => {
    setError(null);
    if (!selectedFile) return;

    if (!selectedFile.name.toLowerCase().endsWith(".pdf")) {
      setError("Please select a valid PDF file (.pdf).");
      setFile(null);
      return;
    }

    if (selectedFile.size > 10 * 1024 * 1024) {
      setError("File exceeds 10MB limit. Please upload a smaller PDF.");
      setFile(null);
      return;
    }

    setFile(selectedFile);
    setFileSizeStr(formatFileSize(selectedFile.size));
  };

  const handleDrop = (e) => {
    e.preventDefault();
    setIsDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFileSelect(e.dataTransfer.files[0]);
    }
  };

  const handleDragOver = (e) => {
    e.preventDefault();
    setIsDragging(true);
  };

  const handleDragLeave = () => {
    setIsDragging(false);
  };

  const handleGenerate = async () => {
    if (!file) {
      setError("Please select a resume PDF first.");
      return;
    }

    setIsLoading(true);
    setError(null);

    const formData = new FormData();
    formData.append("file", file);
    if (roleTitle.trim()) formData.append("role_title", roleTitle.trim());

    try {
      const trimmedBackend = backendUrl.replace(/\/+$/, "");
      const response = await fetch(`${trimmedBackend}/api/resume/generate-questions`, {
        method: "POST",
        body: formData,
      });

      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.detail || `Server returned HTTP ${response.status}`);
      }

      const contentType = response.headers.get("content-type") || "";
      if (!contentType.includes("application/json")) {
        const textPreview = await response.text();
        if (textPreview.includes("<!doctype") || textPreview.includes("<html")) {
          throw new Error(
            `Backend URL '${trimmedBackend}' returned HTML instead of API JSON. Ensure your frontend's VITE_BACKEND_URL is set to your Railway Python backend domain (e.g. https://backend-production-xxxx.up.railway.app), not the frontend domain.`
          );
        }
        throw new Error(`Server returned non-JSON content (${contentType}).`);
      }

      const data = await response.json();
      if (!data.questions || data.questions.length === 0) {
        throw new Error("No questions returned by the generation engine.");
      }

      setResult(data);
    } catch (err) {
      console.error("Resume generation error:", err);
      setError(err.message || "Failed to process resume and generate questions.");
    } finally {
      setIsLoading(false);
    }
  };

  const handleReset = () => {
    setFile(null);
    setResult(null);
    setError(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const getCategoryBadgeClass = (category) => {
    switch (category) {
      case "Situational":
        return "badge-situational";
      case "Behavioural":
        return "badge-behavioural";
      case "Role-specific":
      case "Technical": // reports generated before the role-agnostic change
        return "badge-technical";
      default:
        return "badge-default";
    }
  };

  const handleLaunchInterview = () => {
    if (onStartInterview && result) {
      onStartInterview({
        sessionId: result.session_id,
        candidateId: result.candidate_id || result.session_id,
        roleTitle: result.role_title,
        filename: result.filename,
        questions: result.questions,
      });
    }
  };

  return (
    <div className="resume-assessment-container">
      {/* Header */}
      <div className="assessment-header">
        <div className="header-badge">
          <Sparkles size={14} className="sparkle-icon" /> Powered by Gemini 3.1 Flash-Lite
        </div>
        <h1 className="assessment-title">Personalised interview questions</h1>
        <p className="assessment-subtitle">
          Upload a candidate's resume (PDF) for any role. You get three questions grounded in
          their experience: situational, behavioural and role-specific.
        </p>

        {/* Backend API Target Bar */}
        <div style={{ marginTop: "12px", display: "inline-flex", alignItems: "center", gap: "8px", background: "var(--sheet)", border: "1px solid var(--rule)", borderRadius: "9999px", padding: "4px 14px", fontSize: "0.8rem", color: "var(--graphite)" }}>
          <span style={{ width: "8px", height: "8px", borderRadius: "50%", background: (backendUrl.includes("localhost") && typeof window !== "undefined" && window.location.hostname !== "localhost") || (typeof window !== "undefined" && backendUrl.replace(/\/+$/, "") === window.location.origin) ? "#8F6310" : "#2E7A57" }} />
          <span>Backend: <strong style={{ color: "var(--accent)", fontFamily: "var(--font-ui)" }}>{backendUrl}</strong></span>
          {onUpdateBackendUrl && (
            <button
              onClick={() => {
                const entered = window.prompt("Enter your deployed Railway Python Backend URL (e.g. https://backend-production-xxxx.up.railway.app):", backendUrl);
                if (entered !== null) onUpdateBackendUrl(entered);
              }}
              style={{ background: "none", border: "none", color: "var(--accent)", textDecoration: "underline", cursor: "pointer", marginLeft: "4px", fontSize: "0.8rem" }}
              title="Click to change target backend URL"
            >
              Change
            </button>
          )}
        </div>

        {/* Warning if misconfigured */}
        {typeof window !== "undefined" && window.location.hostname !== "localhost" && backendUrl.includes("localhost") && (
          <div style={{ marginTop: "10px", fontSize: "0.8rem", color: "var(--caution)", background: "var(--caution-wash)", border: "1px solid var(--caution)", borderRadius: "8px", padding: "6px 12px", display: "inline-block" }}>
            ⚠️ Backend is currently pointing to <code>http://localhost:8080</code>. Click <strong>Change</strong> above to paste your Railway backend URL!
          </div>
        )}
        {typeof window !== "undefined" && backendUrl.replace(/\/+$/, "") === window.location.origin && (
          <div style={{ marginTop: "10px", fontSize: "0.8rem", color: "var(--live)", background: "var(--live-wash)", border: "1px solid var(--live)", borderRadius: "8px", padding: "6px 12px", display: "inline-block" }}>
            ⚠️ Backend URL is pointing to the <strong>frontend itself</strong>! Please click <strong>Change</strong> above and paste your separate Python backend URL.
          </div>
        )}
      </div>

      {/* Error Banner */}
      {error && (
        <div className="assessment-error-card">
          <AlertCircle size={20} className="error-icon" />
          <div className="error-text">
            <strong>Generation Error:</strong> {error}
          </div>
        </div>
      )}

      {/* VIEW STATE 1: INITIAL UPLOAD STATE */}
      {!result && !isLoading && (
        <div className="upload-section">
          <div className="input-group" style={{ width: "100%" }}>
            <label className="input-label" htmlFor="gen-role-title">Role you're hiring for (optional)</label>
            <input
              id="gen-role-title"
              type="text"
              className="input-field"
              value={roleTitle}
              onChange={(e) => setRoleTitle(e.target.value)}
              placeholder="Leave empty to infer it from the resume"
            />
          </div>
          <div
            className={`dropzone-card ${isDragging ? "dropzone-dragging" : ""} ${
              file ? "dropzone-has-file" : ""
            }`}
            onDrop={handleDrop}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onClick={() => fileInputRef.current?.click()}
          >
            <input
              type="file"
              ref={fileInputRef}
              accept=".pdf,application/pdf"
              style={{ display: "none" }}
              onChange={(e) => handleFileSelect(e.target.files?.[0])}
            />

            <div className="dropzone-icon-box">
              <UploadCloud size={40} className="upload-icon" />
            </div>

            <h3 className="dropzone-heading">
              {file ? "Change Selected Resume" : "Click to upload or drag & drop"}
            </h3>
            <p className="dropzone-sub">Accepts digital PDF format only (Max 10MB)</p>

            {file && (
              <div className="selected-file-pill" onClick={(e) => e.stopPropagation()}>
                <FileText size={18} className="file-pill-icon" />
                <span className="file-pill-name">{file.name}</span>
                <span className="file-pill-size">({fileSizeStr})</span>
              </div>
            )}
          </div>

          <div className="action-row">
            <button
              className="generate-btn"
              disabled={!file}
              onClick={handleGenerate}
            >
              <Sparkles size={18} />
              Generate Questions
            </button>
          </div>
        </div>
      )}

      {/* VIEW STATE 2: LOADING PROGRESS STATE */}
      {isLoading && (
        <div className="loading-card">
          <div className="loading-spinner-box">
            <div className="pulse-spinner"></div>
          </div>
          <h3 className="loading-heading">Analyzing Resume & Generating Questions...</h3>
          <p className="loading-sub">
            Grounded in verified experience from <strong>{file?.name}</strong>
          </p>

          <div className="stages-progress-list">
            {STAGES.map((stage) => {
              const isPast = activeStage > stage.id;
              const isCurrent = activeStage === stage.id;
              return (
                <div
                  key={stage.id}
                  className={`stage-item ${isPast ? "stage-past" : ""} ${
                    isCurrent ? "stage-current" : ""
                  }`}
                >
                  <div className="stage-indicator">
                    {isPast ? (
                      <CheckCircle2 size={18} className="stage-check-icon" />
                    ) : (
                      <span className="stage-number">{stage.id}</span>
                    )}
                  </div>
                  <div className="stage-content">
                    <div className="stage-title">{stage.title}</div>
                    <div className="stage-desc">{stage.desc}</div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* VIEW STATE 3: RESULTS STATE */}
      {result && !isLoading && (
        <div className="results-section">
          {/* Top Bar with Profile Summary & Actions */}
          <div className="results-top-bar">
            <div className="profile-quick-info">
              <span className="meta-pill">
                <FileText size={14} /> {result.filename} ({result.page_count} page
                {result.page_count > 1 ? "s" : ""})
              </span>
              {result.role_title && (
                <span className="meta-pill meta-domains">
                  <Briefcase size={14} /> {result.role_title}
                </span>
              )}
              {result.profile?.skills?.length > 0 && (
                <span className="meta-pill meta-skills">
                  <Layers size={14} /> {result.profile.skills.slice(0, 3).join(", ")}
                  {result.profile.skills.length > 3 && ` +${result.profile.skills.length - 3}`}
                </span>
              )}
            </div>

            <div className="results-actions-group">
              <button
                className="start-interview-top-btn"
                onClick={handleLaunchInterview}
                title="Transfer these 3 questions directly into the live Voice Interviewer"
              >
                <Radio size={15} />
                <span>Start Live Voice Interview</span>
                <ChevronRight size={15} />
              </button>
              <button className="reset-btn" onClick={handleReset}>
                <RefreshCw size={14} /> Upload Another
              </button>
            </div>
          </div>

          {/* Exactly 3 Question Cards */}
          <div className="questions-grid">
            {result.questions.map((q, idx) => (
              <div key={q.question_id || idx} className="question-card">
                {/* Card Header */}
                <div className="card-top">
                  <div className="badge-row">
                    <span className={`category-badge ${getCategoryBadgeClass(q.category)}`}>
                      {q.category}
                    </span>
                    <span className="difficulty-badge">{q.difficulty}</span>
                    <span className="topic-badge">{q.topic}</span>
                  </div>
                  <div className="duration-tag">
                    <Clock size={13} /> {Math.round(q.estimated_duration_seconds / 60)}m
                  </div>
                </div>

                {/* Primary Question Prompt */}
                <h3 className="question-text">{q.question}</h3>

                {/* Grounding Evidence pill if available */}
                {(q.source_project || q.source_evidence) && (
                  <div className="evidence-callout">
                    <ShieldCheck size={14} className="evidence-icon" />
                    <span className="evidence-label">Grounded in:</span>
                    <span className="evidence-quote">
                      {q.source_project ? `"${q.source_project}"` : ""}
                      {q.source_evidence ? ` — ${q.source_evidence}` : ""}
                    </span>
                  </div>
                )}

                {/* Expected Concepts */}
                {q.expected_concepts && q.expected_concepts.length > 0 && (
                  <div className="section-block">
                    <div className="section-title">
                      <Sparkles size={13} /> Expected Concepts
                    </div>
                    <div className="concepts-pills">
                      {q.expected_concepts.map((concept, cIdx) => (
                        <span key={cIdx} className="concept-chip">
                          {concept}
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Evaluation Criteria */}
                {q.evaluation_criteria && q.evaluation_criteria.length > 0 && (
                  <div className="section-block">
                    <div className="section-title">
                      <CheckCircle2 size={13} /> Objective Evaluation Criteria
                    </div>
                    <ul className="criteria-list">
                      {q.evaluation_criteria.map((crit, crIdx) => (
                        <li key={crIdx} className="criteria-item">
                          {crit}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Follow-up Probes */}
                {q.follow_up_questions && q.follow_up_questions.length > 0 && (
                  <div className="section-block follow-ups-block">
                    <div className="section-title">
                      <HelpCircle size={13} /> Targeted Follow-up Probes
                    </div>
                    <ul className="followups-list">
                      {q.follow_up_questions.map((probe, pIdx) => (
                        <li key={pIdx} className="followup-item">
                          "{probe}"
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            ))}
          </div>

          {/* Bottom Launch Banner */}
          <div className="launch-interview-banner">
            <div className="launch-banner-info">
              <div className="launch-banner-badge">
                <Sparkles size={14} className="sparkle-icon" /> Live Voice Interview Ready
              </div>
              <h3 className="launch-banner-title">
                Ready to be evaluated on these 3 personalized questions?
              </h3>
              <p className="launch-banner-sub">
                The LiveKit Duplex Voice Agent will ask you these exact questions, probe into your implementation details, and grade your performance against the evaluation rubrics above.
              </p>
            </div>
            <button
              className="launch-banner-btn"
              onClick={handleLaunchInterview}
            >
              <Radio size={18} />
              <span>Launch Live Voice Interview</span>
              <ChevronRight size={18} />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
