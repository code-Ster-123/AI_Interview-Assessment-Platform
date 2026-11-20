import React, { useState, useEffect } from "react";
import {
  Award,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  ArrowLeft,
  Printer,
  User,
  Briefcase,
  FileText,
  BarChart2,
  Clock,
  Sparkles,
  Brain,
  Sliders,
  Check,
} from "lucide-react";

const EVAL_STAGES = [
  { id: 1, title: "Extracting Transcript & Utterances", desc: "Processing speaker turns, timestamps, and candidate answers" },
  { id: 2, title: "Evaluating Mandate Criteria", desc: "Assessing technical assertions and evidence quotes against rubrics" },
  { id: 3, title: "Calibrating Score & Depth", desc: "Benchmarking technical depth and communication clarity (1-5 scale)" },
  { id: 4, title: "Compiling Executive Summary", desc: "Generating final hiring recommendation, critique, and red flags" },
];

export function EvaluationReportView({
  report,
  onBack,
  allReports = [],
  onSelectReport,
  isLoading = false,
}) {
  const [activeStage, setActiveStage] = useState(1);
  const [progressPercent, setProgressPercent] = useState(20);

  // Animate progress percentage and stages while evaluation is generating
  useEffect(() => {
    if (!isLoading) {
      setActiveStage(1);
      setProgressPercent(20);
      return;
    }

    const interval = setInterval(() => {
      setProgressPercent((prev) => {
        if (prev < 90) return prev + Math.floor(Math.random() * 8) + 6;
        return prev;
      });
      setActiveStage((prev) => (prev < 4 ? prev + 1 : prev));
    }, 1800);

    return () => clearInterval(interval);
  }, [isLoading]);

  if (isLoading) {
    return (
      <div className="eval-container">
        <div className="eval-loading-card">
          <div className="eval-loading-badge">
            <Sparkles size={14} className="sparkle-icon" /> AI Evaluation Engine
          </div>

          <h2 className="eval-loading-title">Generating Candidate Evaluation Report</h2>
          <p className="eval-loading-sub">
            Gemini 2.5 Flash is actively reviewing your interview dialogue against the mandate rubrics.
          </p>

          {/* Animated Progress Bar */}
          <div className="eval-progress-container">
            <div className="eval-progress-track">
              <div
                className="eval-progress-fill"
                style={{ width: `${Math.min(progressPercent, 95)}%` }}
              />
            </div>
            <div className="eval-progress-labels">
              <span>Synthesizing Transcript</span>
              <span className="eval-percent-text">{Math.min(progressPercent, 95)}%</span>
            </div>
          </div>

          {/* 4-Stage Step Progress List */}
          <div className="eval-stages-list">
            {EVAL_STAGES.map((stage) => {
              const isPast = activeStage > stage.id;
              const isCurrent = activeStage === stage.id;
              return (
                <div
                  key={stage.id}
                  className={`eval-stage-item ${isPast ? "stage-past" : ""} ${
                    isCurrent ? "stage-current" : ""
                  }`}
                >
                  <div className="eval-stage-icon-box">
                    {isPast ? (
                      <Check size={16} className="eval-check-icon" />
                    ) : (
                      <span className="eval-stage-num">{stage.id}</span>
                    )}
                  </div>
                  <div className="eval-stage-text">
                    <div className="eval-stage-heading">{stage.title}</div>
                    <div className="eval-stage-desc">{stage.desc}</div>
                  </div>
                </div>
              );
            })}
          </div>

          <div className="eval-loading-footer">
            <span className="footer-dot pulse" /> Your full evaluation dashboard will appear here automatically.
          </div>
        </div>
      </div>
    );
  }

  if (!report) {
    return (
      <div className="eval-container" style={{ textAlign: "center", padding: "4rem 1rem" }}>
        <Award size={48} style={{ color: "#64748b", margin: "0 auto 1rem auto" }} />
        <h2 style={{ color: "#f8fafc", marginBottom: "0.5rem" }}>No Evaluation Report Active</h2>
        <p style={{ color: "#94a3b8", marginBottom: "1.5rem" }}>
          Complete an interview session to generate a fresh evaluation, or select a previous report below:
        </p>
        {allReports && allReports.length > 0 && (
          <div style={{ maxWidth: 360, margin: "0 auto 1.5rem auto" }}>
            <select
              className="history-select"
              onChange={(e) => onSelectReport && onSelectReport(e.target.value)}
              defaultValue=""
              style={{
                width: "100%",
                padding: "0.6rem 1rem",
                borderRadius: "8px",
                background: "#1e293b",
                color: "#f1f5f9",
                border: "1px solid #334155",
                fontSize: "0.85rem",
              }}
            >
              <option value="" disabled>-- Select Previous Report from History --</option>
              {allReports.map((r) => (
                <option key={r.filename} value={r.filename}>
                  {r.candidate_id} ({r.role_title || "Report"})
                </option>
              ))}
            </select>
          </div>
        )}
        <button className="btn-secondary" onClick={onBack}>
          <ArrowLeft size={16} /> Back to Setup
        </button>
      </div>
    );
  }

  const getRecommendationBadge = (rec) => {
    switch (rec?.toUpperCase()) {
      case "STRONG HIRE":
        return <span className="rec-badge strong-hire"><CheckCircle2 size={16} /> STRONG HIRE</span>;
      case "HIRE":
        return <span className="rec-badge hire"><CheckCircle2 size={16} /> HIRE</span>;
      case "LEAN HIRE":
        return <span className="rec-badge lean-hire"><AlertTriangle size={16} /> LEAN HIRE</span>;
      case "NO HIRE":
      default:
        return <span className="rec-badge no-hire"><XCircle size={16} /> NO HIRE</span>;
    }
  };

  const getScoreColor = (score) => {
    if (score >= 4) return "#10b981";
    if (score === 3) return "#f59e0b";
    return "#ef4444";
  };

  return (
    <div className="eval-container">
      {/* Action Bar */}
      <div className="eval-top-bar">
        <button className="btn-secondary" onClick={onBack}>
          <ArrowLeft size={16} /> Back to Live Session
        </button>

        <div style={{ display: "flex", gap: "0.75rem", alignItems: "center" }}>
          {allReports.length > 1 && (
            <select
              className="eval-select-dropdown"
              onChange={(e) => onSelectReport && onSelectReport(e.target.value)}
              defaultValue=""
            >
              <option value="" disabled>Switch Candidate Report ({allReports.length})</option>
              {allReports.map((r, idx) => (
                <option key={idx} value={r.filename}>
                  {r.candidate_id} - {r.recommendation} ({r.overall_score}/5)
                </option>
              ))}
            </select>
          )}

          <button className="btn-secondary" onClick={() => window.print()} title="Print / Export Report">
            <Printer size={16} /> Export PDF
          </button>
        </div>
      </div>

      {/* Main Report Card */}
      <div className="eval-header-card">
        <div className="eval-header-info">
          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginBottom: "0.4rem" }}>
            <span className="eval-chip"><User size={13} /> {report.candidate_id}</span>
            <span className="eval-chip"><Briefcase size={13} /> {report.role_title}</span>
          </div>
          <h1 className="eval-title">Technical Assessment Evaluation Report</h1>
          <p className="eval-subtitle">
            Asymmetric multi-turn evaluation synthesized by Gemini 2.5 Flash from LiveKit speech transcripts.
          </p>
        </div>
        <div>
          {getRecommendationBadge(report.recommendation)}
        </div>
      </div>

      {/* Score Cards Grid */}
      <div className="eval-kpi-grid">
        <div className="eval-kpi-card">
          <div className="kpi-label"><Award size={15} /> Overall Score</div>
          <div className="kpi-value" style={{ color: getScoreColor(report.overall_score) }}>
            {report.overall_score} <span className="kpi-scale">/ 5</span>
          </div>
          <div className="kpi-bar-bg">
            <div
              className="kpi-bar-fill"
              style={{
                width: `${(report.overall_score / 5) * 100}%`,
                backgroundColor: getScoreColor(report.overall_score),
              }}
            />
          </div>
        </div>

        <div className="eval-kpi-card">
          <div className="kpi-label"><BarChart2 size={15} /> Technical Depth</div>
          <div className="kpi-value" style={{ color: getScoreColor(report.technical_depth_score) }}>
            {report.technical_depth_score} <span className="kpi-scale">/ 5</span>
          </div>
          <div className="kpi-bar-bg">
            <div
              className="kpi-bar-fill"
              style={{
                width: `${(report.technical_depth_score / 5) * 100}%`,
                backgroundColor: getScoreColor(report.technical_depth_score),
              }}
            />
          </div>
        </div>

        <div className="eval-kpi-card">
          <div className="kpi-label"><FileText size={15} /> Communication</div>
          <div className="kpi-value" style={{ color: getScoreColor(report.communication_score) }}>
            {report.communication_score} <span className="kpi-scale">/ 5</span>
          </div>
          <div className="kpi-bar-bg">
            <div
              className="kpi-bar-fill"
              style={{
                width: `${(report.communication_score / 5) * 100}%`,
                backgroundColor: getScoreColor(report.communication_score),
              }}
            />
          </div>
        </div>

        <div className="eval-kpi-card">
          <div className="kpi-label"><Award size={15} /> Recommendation</div>
          <div className="kpi-value" style={{ fontSize: "1.45rem", marginTop: "0.25rem" }}>
            {report.recommendation}
          </div>
          <span style={{ fontSize: "0.75rem", color: "#64748b" }}>Calibrated by engineering rubric</span>
        </div>
      </div>

      {/* Executive Summary */}
      <div className="eval-section-card">
        <h2 className="section-title"><Briefcase size={18} /> Executive Summary</h2>
        <p className="summary-text">{report.executive_summary}</p>
      </div>

      {/* Red Flags / Anomalies */}
      {report.red_flags_or_anomalies && report.red_flags_or_anomalies.length > 0 && (
        <div className="eval-alert-card">
          <div className="alert-header">
            <AlertTriangle size={20} color="#f87171" />
            <h2 className="alert-title">Identified Red Flags & Anomalies ({report.red_flags_or_anomalies.length})</h2>
          </div>
          <ul className="alert-list">
            {report.red_flags_or_anomalies.map((flag, idx) => (
              <li key={idx} className="alert-item">{flag}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Question Breakdown Section */}
      <div className="eval-section-card">
        <h2 className="section-title"><BarChart2 size={18} /> Detailed Question Breakdown</h2>

        <div className="questions-list">
          {report.question_breakdowns && report.question_breakdowns.map((q, idx) => (
            <div key={idx} className="question-card">
              <div className="question-card-header">
                <div>
                  <span className="question-id-badge">{q.question_id}</span>
                </div>
                <div className="question-score-badge" style={{ color: getScoreColor(q.score) }}>
                  Score: {q.score} / 5
                </div>
              </div>

              {/* Summary Critique */}
              <div className="critique-box">
                <span className="critique-label">Synthesis & Critique:</span>
                <p className="critique-text">{q.summary_critique}</p>
              </div>

              {/* Mandate Criteria Assessment */}
              <div className="criteria-container">
                <span className="criteria-header-label">Mandate Technical Criteria:</span>
                <div className="criteria-list">
                  {q.criteria_met && q.criteria_met.map((crit, cIdx) => (
                    <div key={cIdx} className={`criterion-row ${crit.met ? "met" : "unmet"}`}>
                      <div className="criterion-status-col">
                        {crit.met ? (
                          <span className="icon-met"><CheckCircle2 size={16} /></span>
                        ) : (
                          <span className="icon-unmet"><XCircle size={16} /></span>
                        )}
                      </div>
                      <div className="criterion-content">
                        <div className="criterion-title">
                          {crit.criterion}
                        </div>
                        {crit.evidence_quote && (
                          <div className="evidence-quote-box">
                            <span className="quote-tag">Candidate Quote:</span>
                            <span className="quote-text">"{crit.evidence_quote}"</span>
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
