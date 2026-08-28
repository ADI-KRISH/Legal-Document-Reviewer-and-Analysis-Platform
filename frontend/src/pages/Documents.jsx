import { useState, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { Header } from "../components/Header";
import { LoadingSpinner } from "../components/LoadingSpinner";
import "./Documents.css";

const STATUS_STYLE = {
    UPLOADED: { label: "Queued", color: "#f59e0b" },
    PROCESSING: { label: "Processing", color: "#6366f1" },
    INDEXED: { label: "Ready", color: "#22c55e" },
    FAILED: { label: "Failed", color: "#ef4444" },
};

export default function Documents() {
    const navigate = useNavigate();
    const [docs, setDocs] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);

    const load = () => {
        setLoading(true);
        api.listDocuments()
            .then((r) => { setDocs(r.documents || []); setLoading(false); })
            .catch((e) => { setError(e.message); setLoading(false); });
    };

    useEffect(load, []);

    // A document still ingesting will flip to Ready on its own; poll while any are in flight.
    useEffect(() => {
        const pending = docs.some((d) => d.status === "UPLOADED" || d.status === "PROCESSING");
        if (!pending) return;
        const t = setInterval(load, 5000);
        return () => clearInterval(t);
    }, [docs]);

    const remove = async (documentId) => {
        if (!window.confirm("Delete this document and all of its analysis?")) return;
        try {
            await api.deleteDocument(documentId);
            load();
        } catch (e) {
            setError(e.message);
        }
    };

    const ext = (name) => (name || "").split(".").pop().toUpperCase();
    const extColor = { PDF: "#ef4444", TXT: "#22c55e", DOC: "#6366f1", DOCX: "#818cf8" };

    return (
        <>
            <Header title="My Documents" subtitle="All uploaded legal documents" />
            <div className="page fade-up">
                <div className="flex-between mb-top">
                    <div>
                        <span className="doc-count">{docs.length}</span>
                        <span style={{ color: "var(--text-2)", fontSize: "0.875rem" }}> document{docs.length !== 1 ? "s" : ""}</span>
                    </div>
                    <div className="flex gap-1">
                        <button className="btn btn-secondary btn-sm" onClick={load}>↻ Refresh</button>
                        <button className="btn btn-primary btn-sm" onClick={() => navigate("/upload")}>+ Upload</button>
                    </div>
                </div>

                {loading && (
                    <div className="flex-center" style={{ padding: "4rem" }}>
                        <LoadingSpinner text="Loading documents…" />
                    </div>
                )}

                {error && <div className="alert alert-error">⚠️ {error}</div>}

                {!loading && !error && docs.length === 0 && (
                    <div className="empty-state card">
                        <span style={{ fontSize: "3rem" }}>📂</span>
                        <h3>No documents yet</h3>
                        <p>Upload your first legal document to get started.</p>
                        <button className="btn btn-primary mt-2" onClick={() => navigate("/upload")}>Upload Document</button>
                    </div>
                )}

                {!loading && docs.length > 0 && (
                    <div className="doc-grid">
                        {docs.map((d) => {
                            const st = STATUS_STYLE[d.status] || { label: d.status, color: "#818cf8" };
                            const ready = d.status === "INDEXED";
                            return (
                                <div key={d.document_id} className="doc-card card">
                                    <div className="doc-card-header">
                                        <div className="doc-ext-badge" style={{ background: (extColor[ext(d.filename)] || "#6366f1") + "22", color: extColor[ext(d.filename)] || "#818cf8" }}>
                                            {ext(d.filename)}
                                        </div>
                                        <span style={{ fontSize: "0.7rem", fontWeight: 600, color: st.color, background: st.color + "1a", padding: "0.15rem 0.5rem", borderRadius: "999px" }}>
                                            {st.label}
                                        </span>
                                    </div>
                                    <div className="doc-name" title={d.filename}>{d.filename}</div>
                                    <div style={{ fontSize: "0.7rem", color: "var(--text-3)", marginBottom: "0.5rem" }}>
                                        {d.chunk_count > 0 ? `${d.chunk_count} chunks indexed` : "not indexed yet"}
                                    </div>

                                    {d.status === "FAILED" && d.error && (
                                        <div className="alert alert-error" style={{ fontSize: "0.7rem", padding: "0.4rem 0.6rem" }}>
                                            {d.error.slice(0, 120)}
                                        </div>
                                    )}

                                    <div className="doc-actions">
                                        <button className="btn btn-secondary btn-sm" disabled={!ready}
                                            onClick={() => navigate(`/summary/${d.document_id}`)}>📝 Summary</button>
                                        <button className="btn btn-secondary btn-sm" disabled={!ready}
                                            onClick={() => navigate(`/analysis/${d.document_id}`)}>🔍 Analyse</button>
                                        <button className="btn btn-secondary btn-sm" disabled={!ready}
                                            onClick={() => navigate(`/chat/${d.document_id}`)}>💬 Chat</button>
                                        <button className="btn btn-secondary btn-sm"
                                            onClick={() => remove(d.document_id)}>🗑</button>
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                )}
            </div>
        </>
    );
}
