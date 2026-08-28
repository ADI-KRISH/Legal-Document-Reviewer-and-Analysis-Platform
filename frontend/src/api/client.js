const BASE_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";

async function request(method, path, body, isForm = false) {
    const opts = { method, headers: {} };
    if (body) {
        if (isForm) {
            opts.body = body;
        } else {
            opts.headers["Content-Type"] = "application/json";
            opts.body = JSON.stringify(body);
        }
    }
    const res = await fetch(`${BASE_URL}${path}`, opts);
    if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        // Rejections from the input guardrails arrive as {reason, message}.
        const detail = err.detail;
        if (detail && typeof detail === "object" && detail.message) {
            throw new Error(detail.message);
        }
        throw new Error(typeof detail === "string" ? detail : "Request failed");
    }
    return res.json();
}

export const api = {
    /** GET / */
    health: () => request("GET", "/"),

    /** GET /health — includes ingestion queue depth */
    status: () => request("GET", "/health"),

    /** GET /documents */
    listDocuments: () => request("GET", "/documents"),

    /** POST /documents — returns { document_id, status, job_id, reused } */
    uploadDocument: (file) => {
        const fd = new FormData();
        fd.append("file", file);
        return request("POST", "/documents", fd, true);
    },

    /** GET /documents/{id} — status machine: UPLOADED | PROCESSING | INDEXED | FAILED */
    getDocument: (documentId) => request("GET", `/documents/${documentId}`),

    /** GET /documents/{id}/summary */
    getSummary: (documentId) => request("GET", `/documents/${documentId}/summary`),

    /** GET /documents/{id}/clauses — read-only; extracted at ingestion */
    getClauses: (documentId) => request("GET", `/documents/${documentId}/clauses`),

    /** DELETE /documents/{id} — removes artifacts and vectors too */
    deleteDocument: (documentId) => request("DELETE", `/documents/${documentId}`),

    /**
     * POST /query — the whole query lane.
     * Free-form text goes in the body, never the URL, so slashes and spaces
     * in a question cannot break routing.
     * Returns { blocked, intent, qna?, risk?, negotiation?, report?, research? }
     */
    query: (query, documentId) =>
        request("POST", "/query", { query, document_id: documentId || null }),
};

/** Unwrap the standard agent envelope: { status, data, error }. */
export function unwrap(envelope) {
    if (!envelope) return null;
    return envelope.status === "ok" ? envelope.data : null;
}

export function envelopeError(envelope) {
    if (!envelope) return null;
    return envelope.status === "failed" ? envelope.error : null;
}
