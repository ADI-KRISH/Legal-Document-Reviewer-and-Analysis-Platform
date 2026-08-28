import { useState, useEffect } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { api, unwrap, envelopeError } from "../api/client";
import { Header } from "../components/Header";
import { LoadingSpinner } from "../components/LoadingSpinner";
import "./Analysis.css";

const SAMPLE_QUERIES = [
    "Give me a full review of this contract",
    "What are the key risks in this contract?",
    "Suggest safer wording for the risky clauses",
    "Generate the review report",
];

const SEVERITY_COLOR = { High: "#ef4444", Medium: "#f59e0b", Low: "#22c55e" };

export default function Analysis() {
    const { documentId } = useParams();
    const navigate = useNavigate();
    const [name, setName] = useState(documentId);

    const [query, setQuery] = useState("");
    const [result, setResult] = useState(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState(null);

    useEffect(() => {
        api.getDocument(documentId).then((d) => setName(d.filename)).catch(() => {});
    }, [documentId]);

    const analyse = async (q) => {
        const q2 = q || query;
        if (!q2.trim()) return;
        setLoading(true); setError(null); setResult(null);
        try {
            setResult(await api.query(q2, documentId));
        } catch (e) {
            setError(e.message);
        } finally {
            setLoading(false);
        }
    };

    const risk = unwrap(result?.risk);
    const negotiation = unwrap(result?.negotiation);
    const report = unwrap(result?.report);
    const research = unwrap(result?.research);

    return (
        <>
            <Header title="Document Analysis" subtitle={name} />
            <div className="page fade-up">
                <button className="btn btn-secondary btn-sm" style={{ marginBottom: "1.25rem" }} onClick={() => navigate("/documents")}>
                    ← Back
                </button>

                <div className="card analysis-card">
                    <h2 className="section-title">Ask about this contract</h2>
                    <p style={{ color: "var(--text-2)", fontSize: "0.85rem", marginBottom: "1rem" }}>
                        Your request is classified into one intent, then a fixed sequence of agents runs in code.
                    </p>
                    <div className="analysis-input-row">
                        <input
                            className="input"
                            placeholder="e.g. What are the key risks in this contract?"
                            value={query}
                            onChange={(e) => setQuery(e.target.value)}
                            onKeyDown={(e) => e.key === "Enter" && analyse()}
                        />
                        <button className="btn btn-primary" onClick={() => analyse()}>Analyse →</button>
                    </div>
                    <div className="sample-queries">
                        {SAMPLE_QUERIES.map((q) => (
                            <button key={q} className="sample-chip" onClick={() => { setQuery(q); analyse(q); }}>{q}</button>
                        ))}
                    </div>
                </div>

                {loading && (
                    <div className="card flex-center" style={{ padding: "3rem" }}>
                        <LoadingSpinner text="Running the analysis…" />
                    </div>
                )}

                {error && <div className="alert alert-error mt-2">⚠️ {error}</div>}

                {result?.blocked && (
                    <div className="alert alert-error mt-2">🚫 {result.message}</div>
                )}

                {result && !result.blocked && (
                    <div className="fade-up" style={{ marginTop: "1.25rem", display: "flex", flexDirection: "column", gap: "1.25rem" }}>
                        <div className="card" style={{ padding: "0.75rem 1rem", fontSize: "0.8rem", color: "var(--text-2)" }}>
                            Intent: <strong style={{ color: "var(--accent)" }}>{result.intent}</strong>
                            {result.router_reason ? ` — ${result.router_reason}` : ""}
                        </div>

                        {result.degraded && (
                            <div className="alert alert-error">
                                ⚠️ Some steps did not complete: {(result.degraded_steps || []).join(", ")}.
                                The rest of the analysis is shown, and the report notes what is missing.
                            </div>
                        )}

                        {envelopeError(result.risk) && (
                            <div className="alert alert-error">Risk analysis unavailable — {envelopeError(result.risk)}</div>
                        )}

                        {risk && (
                            <div className="card">
                                <h2 className="section-title">Risk Findings</h2>
                                <div style={{ marginBottom: "1rem" }}>
                                    <span style={{ fontSize: "2rem", fontWeight: 700, color: "var(--accent)" }}>
                                        {(risk.risk_score * 100).toFixed(0)}%
                                    </span>
                                    <span style={{ color: "var(--text-3)", fontSize: "0.8rem" }}> overall risk score</span>
                                </div>

                                {(risk.clause_risks || []).map((c, i) => (
                                    <div key={i} className="card" style={{ marginBottom: "0.6rem", padding: "0.8rem" }}>
                                        <div className="flex-between">
                                            <strong style={{ fontSize: "0.85rem" }}>{c.clause_reference || c.clause_id}</strong>
                                            <span style={{ fontSize: "0.7rem", fontWeight: 600, color: SEVERITY_COLOR[c.severity] }}>
                                                {c.severity}
                                            </span>
                                        </div>
                                        <div style={{ fontSize: "0.82rem", margin: "0.4rem 0" }}>{c.finding}</div>
                                        <div style={{ fontSize: "0.75rem", color: "var(--text-3)" }}>{c.rationale}</div>
                                        {!c.verified && (
                                            <div style={{ fontSize: "0.7rem", color: "#ef4444", marginTop: "0.35rem" }}>
                                                ⚠️ unverified — this clause reference could not be matched to the contract
                                            </div>
                                        )}
                                    </div>
                                ))}

                                {risk.missing_clauses?.length > 0 && (
                                    <p style={{ fontSize: "0.8rem" }}><strong>Possibly missing:</strong> {risk.missing_clauses.join(", ")}</p>
                                )}
                                {risk.disclaimer && <Disclaimer text={risk.disclaimer} />}
                            </div>
                        )}

                        {negotiation && (
                            <div className="card">
                                <h2 className="section-title">Suggested Amendments</h2>
                                {(negotiation.amendments || []).map((a, i) => (
                                    <div key={i} className="card" style={{ marginBottom: "0.6rem", padding: "0.8rem" }}>
                                        <strong style={{ fontSize: "0.85rem" }}>{a.clause_reference || a.clause_id}</strong>
                                        {!a.verified && (
                                            <span style={{ fontSize: "0.7rem", color: "#ef4444", marginLeft: "0.5rem" }}>unverified clause</span>
                                        )}
                                        <div style={{ fontSize: "0.78rem", color: "var(--text-3)", margin: "0.4rem 0" }}>
                                            <em>Current:</em> {a.original_clause}
                                        </div>
                                        <div style={{ fontSize: "0.82rem" }}><em>Suggested:</em> {a.recommended_rewrite}</div>
                                        <div style={{ fontSize: "0.75rem", color: "var(--text-3)", marginTop: "0.3rem" }}>{a.rewrite_reason}</div>
                                    </div>
                                ))}
                                {negotiation.disclaimer && <Disclaimer text={negotiation.disclaimer} />}
                            </div>
                        )}

                        {report && (
                            <div className="card">
                                <h2 className="section-title">Review Report</h2>
                                {report.unavailable_sections?.length > 0 && (
                                    <div className="alert alert-error" style={{ fontSize: "0.78rem" }}>
                                        Unavailable in this report: {report.unavailable_sections.join(", ")}
                                    </div>
                                )}
                                <pre className="analysis-raw" style={{ whiteSpace: "pre-wrap" }}>{report.report}</pre>
                                {report.disclaimer && <Disclaimer text={report.disclaimer} />}
                            </div>
                        )}

                        {/* External research is a separate channel and must never read as
                            a statement about the user's own contract. */}
                        {research && (
                            <div className="card" style={{ borderLeft: "3px solid #f59e0b" }}>
                                <h2 className="section-title">General Legal Background</h2>
                                <p style={{ fontSize: "0.78rem", color: "var(--text-3)", marginBottom: "0.8rem" }}>
                                    This is external research about the law in general. It is <strong>not</strong> a
                                    statement about what your contract says.
                                </p>
                                {(research.findings || []).map((f, i) => (
                                    <div key={i} style={{ marginBottom: "0.8rem" }}>
                                        <strong style={{ fontSize: "0.85rem" }}>{f.topic}</strong>
                                        <span style={{ fontSize: "0.7rem", color: "var(--text-3)" }}> · confidence {f.confidence}</span>
                                        <div style={{ fontSize: "0.82rem", margin: "0.3rem 0" }}>{f.summary}</div>
                                        {(f.evidence || []).map((e, j) => (
                                            <a key={j} href={e.source_url} target="_blank" rel="noreferrer"
                                               style={{ fontSize: "0.72rem", display: "block", color: "var(--accent)" }}>
                                                🔗 {e.source_title}
                                            </a>
                                        ))}
                                    </div>
                                ))}
                                {(research.citation_checks || []).length > 0 && (
                                    <div style={{ fontSize: "0.75rem", marginTop: "0.6rem" }}>
                                        <strong>Citations:</strong>
                                        {research.citation_checks.map((c, i) => (
                                            <div key={i} style={{ color: c.status === "Verified" ? "#22c55e" : "#ef4444" }}>
                                                {c.status === "Verified" ? "✓" : "⚠️"} {c.citation} — {c.status}
                                            </div>
                                        ))}
                                    </div>
                                )}
                                {(research.warnings || []).map((w, i) => (
                                    <div key={i} className="alert alert-error" style={{ fontSize: "0.72rem", marginTop: "0.5rem" }}>{w}</div>
                                ))}
                            </div>
                        )}
                    </div>
                )}
            </div>
        </>
    );
}

function Disclaimer({ text }) {
    return (
        <div style={{ fontSize: "0.72rem", color: "var(--text-3)", borderTop: "1px solid var(--border)", paddingTop: "0.6rem", marginTop: "0.8rem" }}>
            ⚖️ {text}
        </div>
    );
}
