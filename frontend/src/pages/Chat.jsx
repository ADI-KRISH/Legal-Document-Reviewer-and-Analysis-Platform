import { useState, useRef, useEffect } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { api, unwrap, envelopeError } from "../api/client";
import { Header } from "../components/Header";
import "./Chat.css";

function ChatBubble({ msg }) {
    const isUser = msg.role === "user";
    return (
        <div className={`bubble-row ${isUser ? "bubble-row--user" : "bubble-row--ai"}`}>
            <div className={`bubble ${isUser ? "bubble--user" : "bubble--ai"}`}>
                <div className="bubble-text">{msg.text}</div>

                {/* Claims the model could not ground are shown as unverified, never as fact. */}
                {msg.claims?.some((c) => !c.verified) && (
                    <div className="alert alert-error" style={{ marginTop: "0.6rem", fontSize: "0.75rem", padding: "0.5rem 0.7rem" }}>
                        ⚠️ Some statements could not be traced to the document and are marked unverified:
                        <ul style={{ margin: "0.4rem 0 0 1rem" }}>
                            {msg.claims.filter((c) => !c.verified).map((c, i) => (
                                <li key={i}>{c.text}</li>
                            ))}
                        </ul>
                    </div>
                )}

                {msg.sources?.length > 0 && (
                    <div className="bubble-citations">
                        {msg.sources.map((s, i) => (
                            <span key={i} className="citation-chip" title={s.text}>
                                📎 {s.section_ref || s.chunk_id}
                                {s.char_start != null ? ` (chars ${s.char_start}–${s.char_end})` : ""}
                            </span>
                        ))}
                    </div>
                )}
            </div>
        </div>
    );
}

export default function Chat() {
    const { documentId } = useParams();
    const navigate = useNavigate();
    const [name, setName] = useState(documentId);

    const [messages, setMessages] = useState([
        {
            role: "ai",
            text: "Ask a question about this contract. Answers are drawn only from the document, and every statement is checked against the passage it came from. If the document does not contain the answer, you will be told that instead of getting a guess.",
            sources: [],
        },
    ]);
    const [input, setInput] = useState("");
    const [loading, setLoading] = useState(false);
    const bottomRef = useRef(null);

    useEffect(() => {
        api.getDocument(documentId).then((d) => setName(d.filename)).catch(() => {});
    }, [documentId]);

    useEffect(() => {
        bottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }, [messages, loading]);

    const send = async () => {
        const q = input.trim();
        if (!q || loading) return;
        setInput("");
        setMessages((m) => [...m, { role: "user", text: q, sources: [] }]);
        setLoading(true);

        try {
            const data = await api.query(q, documentId);

            // Out-of-scope or still-processing requests are refused with a reason.
            if (data.blocked) {
                setMessages((m) => [...m, { role: "ai", text: data.message, sources: [] }]);
                return;
            }

            if (data.intent !== "qna") {
                setMessages((m) => [...m, {
                    role: "ai",
                    text: `That reads as a "${data.intent}" request rather than a question about the text. Open the Analysis page to run it.`,
                    sources: [],
                }]);
                return;
            }

            const payload = unwrap(data.qna);
            const failure = envelopeError(data.qna);
            if (failure) {
                setMessages((m) => [...m, { role: "ai", text: `⚠️ ${failure}`, sources: [] }]);
                return;
            }

            setMessages((m) => [...m, {
                role: "ai",
                text: payload.answer,
                claims: payload.claims || [],
                sources: payload.gated ? [] : payload.sources || [],
            }]);
        } catch (e) {
            setMessages((m) => [...m, { role: "ai", text: `⚠️ Error: ${e.message}`, sources: [] }]);
        } finally {
            setLoading(false);
        }
    };

    const STARTERS = [
        "Who are the parties in this agreement?",
        "What is the governing law?",
        "What are the termination conditions?",
        "How long do confidentiality obligations last?",
    ];

    return (
        <>
            <Header title="Document Chat" subtitle={name} />
            <div className="chat-layout">
                <div className="chat-sidebar-panel card">
                    <div className="chat-doc-info">
                        <div style={{ fontSize: "1.5rem" }}>📄</div>
                        <div>
                            <div className="chat-doc-name">{name}</div>
                            <div className="chat-doc-label">Active Document</div>
                        </div>
                    </div>
                    <hr className="divider" />
                    <div className="chat-starters-title">Suggested Questions</div>
                    {STARTERS.map((s) => (
                        <button key={s} className="chat-starter" onClick={() => setInput(s)}>
                            {s}
                        </button>
                    ))}
                    <hr className="divider" />
                    <button className="btn btn-secondary btn-sm" onClick={() => navigate("/documents")}>
                        ← Documents
                    </button>
                    <button className="btn btn-secondary btn-sm mt-1" onClick={() => navigate(`/summary/${documentId}`)}>
                        📝 Summary
                    </button>
                </div>

                <div className="chat-main">
                    <div className="chat-messages">
                        {messages.map((msg, i) => <ChatBubble key={i} msg={msg} />)}
                        {loading && (
                            <div className="bubble-row bubble-row--ai">
                                <div className="bubble bubble--ai bubble--typing">
                                    <span /><span /><span />
                                </div>
                            </div>
                        )}
                        <div ref={bottomRef} />
                    </div>

                    <div className="chat-input-bar">
                        <input
                            className="input chat-input"
                            placeholder="Ask a question about your document…"
                            value={input}
                            onChange={(e) => setInput(e.target.value)}
                            onKeyDown={(e) => e.key === "Enter" && send()}
                            disabled={loading}
                        />
                        <button className="btn btn-primary chat-send" onClick={send} disabled={!input.trim() || loading}>
                            <svg width="18" height="18" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                                <path strokeLinecap="round" strokeLinejoin="round" d="M12 19l9 2-9-18-9 18 9-2zm0 0v-8" />
                            </svg>
                        </button>
                    </div>
                </div>
            </div>
        </>
    );
}
