import { useState, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { api, unwrap, envelopeError } from "../api/client";
import { Header } from "../components/Header";
import { LoadingSpinner } from "../components/LoadingSpinner";
import "./Negotiate.css";

/**
 * Negotiation runs against the clauses extracted from a real uploaded contract,
 * not against pasted JSON. Rewriting a clause that is not in the document is
 * exactly the failure the clause-existence guardrail exists to prevent, so the
 * page makes you pick an indexed document first.
 */
export default function Negotiate() {
    const navigate = useNavigate();
    const [docs, setDocs] = useState([]);
    const [documentId, setDocumentId] = useState("");
    const [result, setResult] = useState(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState(null);

    useEffect(() => {
        api.listDocuments()
            .then((r) => {
                const ready = (r.documents || []).filter((d) => d.status === "INDEXED");
                setDocs(ready);
                if (ready.length) setDocumentId(ready[0].document_id);
            })
            .catch((e) => setError(e.message));
    }, []);

    const negotiate = async () => {
        if (!documentId) return;
        setLoading(true); setError(null); setResult(null);
        try {
            setResult(await api.query("Suggest safer wording and a negotiation strategy for this contract", documentId));
        } catch (e) {
            setError(e.message);
        } finally {
            setLoading(false);
        }
    };

    const negotiation = unwrap(result?.negotiation);
    const risk = unwrap(result?.risk);

    return (
        <>
            <Header title="Negotiation AI" subtitle="Safer wording and negotiation points, grounded in your contract" />
            <div className="page fade-up">
                <div className="card neg-hero">
                    <div className="neg-hero-icon">⚖️</div>
                    <div>
                        <h2 className="neg-hero-title">Strategic Negotiation Engine</h2>
                        <p className="neg-hero-desc">
                            Pick an indexed contract. Risk analysis runs first, then every proposed
                            rewrite is checked against the clauses actually extracted from that document.
                        </p>
                    </div>
                </div>

                {docs.length === 0 && !error && (
                    <div className="empty-state card mt-2">
                        <span style={{ fontSize: "3rem" }}>📂</span>
                        <h3>No indexed documents</h3>
                        <p>Upload a contract and wait for it to finish processing.</p>
                        <button className="btn btn-primary mt-2" onClick={() => navigate("/upload")}>Upload Document</button>
                    </div>
                )}

                {docs.length > 0 && (
                    <div className="card mt-2">
                        <h2 className="section-title">Choose a contract</h2>
                        <div className="flex gap-1" style={{ flexWrap: "wrap", alignItems: "center" }}>
                            <select className="input" value={documentId} onChange={(e) => setDocumentId(e.target.value)} style={{ maxWidth: "420px" }}>
                                {docs.map((d) => (
                                    <option key={d.document_id} value={d.document_id}>{d.filename}</option>
                                ))}
                            </select>
                            <button className="btn btn-primary" onClick={negotiate} disabled={loading}>
                                Generate Strategy →
                            </button>
                        </div>
                    </div>
                )}

                {loading && (
                    <div className="card flex-center" style={{ padding: "3rem" }}>
                        <LoadingSpinner text="Analysing risk, then drafting negotiation points…" />
                    </div>
                )}

                {error && <div className="alert alert-error mt-2">⚠️ {error}</div>}
                {result?.blocked && <div className="alert alert-error mt-2">🚫 {result.message}</div>}
                {envelopeError(result?.negotiation) && (
                    <div className="alert alert-error mt-2">
                        Negotiation unavailable — {envelopeError(result.negotiation)}
                    </div>
                )}

                {risk && (
                    <div className="card mt-2">
                        <h2 className="section-title">Risk Basis</h2>
                        <p style={{ fontSize: "0.85rem" }}>
                            Overall risk score <strong>{(risk.risk_score * 100).toFixed(0)}%</strong> across{" "}
                            {(risk.clause_risks || []).length} flagged clause(s).
                        </p>
                    </div>
                )}

                {negotiation && (
                    <div className="card mt-2">
                        <h2 className="section-title">Amendments</h2>
                        {(negotiation.amendments || []).length === 0 && (
                            <p style={{ fontSize: "0.85rem", color: "var(--text-3)" }}>No amendments proposed.</p>
                        )}
                        {(negotiation.amendments || []).map((a, i) => (
                            <div key={i} className="card" style={{ marginBottom: "0.6rem", padding: "0.8rem" }}>
                                <strong style={{ fontSize: "0.85rem" }}>{a.clause_reference || a.clause_id}</strong>
                                {!a.verified && (
                                    <span style={{ fontSize: "0.7rem", color: "#ef4444", marginLeft: "0.5rem" }}>
                                        unverified clause reference
                                    </span>
                                )}
                                <div style={{ fontSize: "0.78rem", color: "var(--text-3)", margin: "0.4rem 0" }}>
                                    <em>Current:</em> {a.original_clause}
                                </div>
                                <div style={{ fontSize: "0.82rem" }}><em>Suggested:</em> {a.recommended_rewrite}</div>
                                <div style={{ fontSize: "0.75rem", color: "var(--text-3)", marginTop: "0.3rem" }}>{a.rewrite_reason}</div>
                            </div>
                        ))}

                        <h2 className="section-title" style={{ marginTop: "1rem" }}>Negotiation Points</h2>
                        {(negotiation.negotiation_points || []).map((p, i) => (
                            <div key={i} className="card" style={{ marginBottom: "0.6rem", padding: "0.8rem" }}>
                                <div className="flex-between">
                                    <strong style={{ fontSize: "0.85rem" }}>{p.point}</strong>
                                    <span style={{ fontSize: "0.7rem", color: "var(--text-3)" }}>{p.priority}</span>
                                </div>
                                <div style={{ fontSize: "0.78rem", margin: "0.3rem 0" }}>{p.why_it_matters}</div>
                                <div style={{ fontSize: "0.75rem", color: "var(--text-3)" }}>
                                    Aim: {p.desired_outcome} · Fallback: {p.fallback_position}
                                </div>
                            </div>
                        ))}

                        {negotiation.disclaimer && (
                            <div style={{ fontSize: "0.72rem", color: "var(--text-3)", borderTop: "1px solid var(--border)", paddingTop: "0.6rem", marginTop: "0.8rem" }}>
                                ⚖️ {negotiation.disclaimer}
                            </div>
                        )}
                    </div>
                )}
            </div>
        </>
    );
}
