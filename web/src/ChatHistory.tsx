// Chat history: the left sidebar with your saved chats (newest first) and a "New chat" button.
// Chats are saved on the server after every message, so they're here after a refresh or on another device.
// On narrow screens the list opens as a drawer from the "History" button in the chat.

import { useEffect, useState } from "react";
import { MessageSquareText, SquarePen, Trash2, X } from "lucide-react";
import { api, type ConversationSummary } from "./api";

// "just now", "5 min ago", "3 h ago", "yesterday", "12 Dec"
export function timeAgo(iso: string): string {
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  if (seconds < 2 * 86400) return "yesterday";
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

interface Props {
  activeId: string | null;      // the chat on screen
  version: number;              // bump to reload the list (after each reply)
  open: boolean;                // drawer open (narrow screens)
  onClose: () => void;
  onOpen: (id: string) => void;
  onNew: () => void;
  onDeleted: (id: string) => void;
}

export function ChatHistory({ activeId, version, open, onClose, onOpen, onNew, onDeleted }: Props) {
  const [chats, setChats] = useState<ConversationSummary[] | null>(null);

  // Load the list when the page opens and after every reply.
  useEffect(() => {
    api<ConversationSummary[]>("/chat").then(setChats).catch(() => setChats([]));
  }, [version]);

  // Delete one chat, after asking. It disappears now; the server erases it after the retention period.
  async function remove(chat: ConversationSummary) {
    if (!confirm(`Delete the chat "${chat.title}"? You can't get it back.`)) return;
    try {
      await api(`/chat/${encodeURIComponent(chat.id)}/messages`, { method: "DELETE" });
      setChats((current) => current?.filter((c) => c.id !== chat.id) ?? null);
      onDeleted(chat.id);
    } catch (e) {
      alert(e instanceof Error ? e.message : "Could not delete the chat");
    }
  }

  return (
    <>
      {open && <div className="history-backdrop" onClick={onClose} />}
      <aside className={open ? "history open" : "history"} aria-label="Your chats">
        <div className="history-head">
          <button className="primary wide" onClick={onNew}><SquarePen size={16} aria-hidden="true" /> New chat</button>
          <button className="icon-only history-close" onClick={onClose} aria-label="Close chat history"><X size={18} /></button>
        </div>
        <h4 className="history-label">Your chats</h4>
        {chats === null && <p className="muted small history-note">Loading…</p>}
        {chats?.length === 0 && <p className="muted small history-note">Your chats will appear here.</p>}
        <ul className="history-list">
          {chats?.map((c) => (
            <li key={c.id} className="history-row">
              <button className={c.id === activeId ? "history-item active" : "history-item"} onClick={() => onOpen(c.id)}
                      aria-current={c.id === activeId ? "true" : undefined}>
                <MessageSquareText size={15} aria-hidden="true" />
                <span className="history-text">
                  <span className="history-title">{c.title}</span>
                  <span className="muted small">
                    {timeAgo(c.updated_at)}{c.ended && " · ended"}
                  </span>
                </span>
              </button>
              <button className="icon-only history-delete" onClick={() => remove(c)} aria-label={`Delete chat: ${c.title}`}
                      title="Delete chat"><Trash2 size={15} aria-hidden="true" /></button>
            </li>
          ))}
        </ul>
      </aside>
    </>
  );
}
