import { useState, useRef, useEffect } from "react";
import { sendMessage, type ChatMessageResponse } from "../api/client";
import MessageBubble from "./MessageBubble";

interface Message {
  role: "user" | "assistant";
  text: string;
  sql?: string | null;
  phiWarning?: string[] | null;
  awaitingConfirmation?: boolean;
  executedResults?: Record<string, unknown>[] | null;
  truncated?: boolean;
  totalCount?: number | null;
  visualConfig?: ChatMessageResponse["visual_config"];
  logId?: string | null;
  executionMode?: string | null;
  transparencyCopy?: string | null;
  nextActions?: string[] | null;
}

interface ChatWindowProps {
  sessionId: string;
  persona: "technical" | "non_technical";
}

const EXAMPLE_PROMPTS = [
  "What data domains are available?",
  "Show me all studies",
  "List patients with adverse events",
];

export default function ChatWindow({ sessionId, persona }: ChatWindowProps) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);
  const visibleStart = Math.max(0, messages.length - 20);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const handleResponse = (resp: ChatMessageResponse) => {
    const newMessages: Message[] = [
      {
        role: "assistant",
        text: resp.response,
        sql: resp.sql,
        phiWarning: resp.phi_warning,
        awaitingConfirmation: resp.awaiting_confirmation,
        executedResults: resp.executed_results,
        truncated: resp.truncated,
        totalCount: resp.total_count,
        visualConfig: resp.visual_config,
        logId: resp.log_id,
        executionMode: resp.execution_mode,
        transparencyCopy: resp.transparency_copy,
        nextActions: resp.next_actions,
      },
    ];

    // Append followup as a second assistant bubble if present
    if (resp.followup_response) {
      newMessages.push({
        role: "assistant",
        text: resp.followup_response,
        sql: resp.followup_sql,
        awaitingConfirmation: resp.followup_awaiting_confirmation,
      });
    }

    setMessages((prev) => [...prev, ...newMessages]);
  };

  const handleSend = async (overrideMessage?: string) => {
    const text = overrideMessage || input.trim();
    if (!text || loading) return;

    setError("");
    if (!overrideMessage) setInput("");
    setMessages((prev) => [...prev, { role: "user", text }]);
    setLoading(true);

    try {
      const resp = await sendMessage(sessionId, text, persona);
      handleResponse(resp);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send message");
    } finally {
      setLoading(false);
    }
  };

  const handleConfirm = () => {
    handleSend("yes");
  };

  const handleReject = () => {
    setMessages((prev) =>
      prev.map((msg, i) =>
        i === prev.length - 1 ? { ...msg, awaitingConfirmation: false } : msg
      )
    );
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  return (
    <div className="chat-window">
      <div className="messages-container">
        {messages.length === 0 && (
          <div className="chat-empty-state">
            <h2>What would you like to explore?</h2>
            <p>Ask about clinical trial data, SDTM domains, or request a query.</p>
            <div className="example-prompts">
              {EXAMPLE_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  className="example-prompt"
                  onClick={() => handleSend(prompt)}
                >
                  {prompt}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((msg, i) => {
          if (i < visibleStart) return null;
          const isLastAwaitingConfirm =
            msg.awaitingConfirmation &&
            !messages.slice(i + 1).some((m) => m.awaitingConfirmation) &&
            !loading;
          return (
            <MessageBubble
              key={`msg-${i}`}
              role={msg.role}
              text={msg.text}
              sql={msg.sql}
              phiWarning={msg.phiWarning}
              executedResults={msg.executedResults}
              truncated={msg.truncated}
              totalCount={msg.totalCount}
              visualConfig={msg.visualConfig}
              awaitingConfirmation={isLastAwaitingConfirm}
              onConfirm={handleConfirm}
              onReject={handleReject}
              logId={msg.logId}
              executionMode={msg.executionMode}
              transparencyCopy={msg.transparencyCopy}
              nextActions={msg.nextActions}
              onDrillDown={(action) => handleSend(action)}
            />
          );
        })}
        {loading && (
          <div className="loading-indicator">
            <div className="loading-dots">
              <span /><span /><span />
            </div>
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      {error && <div className="error-banner">{error}</div>}

      <div className="chat-input-area">
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ask about clinical trial data..."
          rows={2}
          disabled={loading}
        />
        <button onClick={() => handleSend()} disabled={loading || !input.trim()}>
          Send
        </button>
      </div>

      <div className="session-footer">{sessionId}</div>
    </div>
  );
}
