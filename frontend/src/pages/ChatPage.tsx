import { useState, useEffect } from "react";
import {
  getRegistry,
  getStudies,
  createSession,
  type RegistryResponse,
} from "../api/client";
import ChatWindow from "../components/ChatWindow";

export default function ChatPage() {
  const [registry, setRegistry] = useState<RegistryResponse | null>(null);
  const [accountId, setAccountId] = useState("");
  const [studyId, setStudyId] = useState("");
  const [persona, setPersona] = useState<"technical" | "non_technical">(
    "non_technical"
  );
  const [sessionId, setSessionId] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    getRegistry()
      .then(setRegistry)
      .catch(() => {});
  }, []);

  const accounts = registry ? Object.keys(registry.accounts) : [];
  const [studies, setStudies] = useState<string[]>([]);

  useEffect(() => {
    if (!accountId) { setStudies([]); return; }
    getStudies(accountId)
      .then(setStudies)
      .catch(() => setStudies([]));
  }, [accountId]);

  const handleStartSession = async () => {
    if (!accountId) {
      setError("Select an account");
      return;
    }

    setError("");
    setLoading(true);
    try {
      const resp = await createSession(accountId, studyId || undefined);
      setSessionId(resp.session_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start session");
    } finally {
      setLoading(false);
    }
  };

  if (sessionId) {
    return (
      <div className="page">
        <div className="chat-header">
          <h1>SDTM Chat</h1>
          <span className="chat-context">
            {accountId} {studyId ? `/ ${studyId}` : ""} — {persona}
          </span>
          <button
            onClick={() => setSessionId("")}
            className="new-session-btn"
          >
            New Session
          </button>
        </div>
        <ChatWindow sessionId={sessionId} persona={persona} />
      </div>
    );
  }

  return (
    <div className="page">
      <h1>Start Chat Session</h1>

      <div className="session-form">
        <div className="form-group">
          <label htmlFor="chat-account">Account</label>
          <select
            id="chat-account"
            value={accountId}
            onChange={(e) => {
              setAccountId(e.target.value);
              setStudyId("");
            }}
          >
            <option value="">Select account...</option>
            {accounts.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </select>
        </div>

        <div className="form-group">
          <label htmlFor="chat-study">Study</label>
          <select
            id="chat-study"
            value={studyId}
            onChange={(e) => setStudyId(e.target.value)}
            disabled={!accountId}
          >
            <option value="">Select study...</option>
            {studies.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </select>
        </div>

        <div className="form-group">
          <label htmlFor="chat-persona">Persona</label>
          <select
            id="chat-persona"
            value={persona}
            onChange={(e) =>
              setPersona(e.target.value as "technical" | "non_technical")
            }
          >
            <option value="non_technical">Non-Technical</option>
            <option value="technical">Technical</option>
          </select>
        </div>

        {error && <div className="error-banner">{error}</div>}

        <button onClick={handleStartSession} disabled={loading || !accountId}>
          {loading ? "Preparing study context..." : "Start Session"}
        </button>
      </div>
    </div>
  );
}
