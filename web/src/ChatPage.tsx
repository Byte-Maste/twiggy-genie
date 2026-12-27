// Chat page: talk to Genie. Replies stream in with a visible tool trace; the cart and orders update live.
// Genie decides nothing about safety here: the server and the order guard enforce every rule.

import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, type Cart, type Order, type OrderHistory, type OrderStatus, type Preview, type Profile, type UsualDish } from "./api";
import { CartPanel } from "./CartPanel";
import { sendChat, type GenieEvent } from "./chatStream";
import { OrdersPanel, statusLabel } from "./OrdersPanel";
import { PreviewCard } from "./PreviewCard";
import { ToolTrace, type TraceItem } from "./ToolTrace";

interface ChatMessage {
  id: number;
  role: "user" | "genie" | "status";
  text: string;
  trace: TraceItem[];
  preview?: Preview;
  pending?: boolean;
  error?: boolean;
  stats?: string;
}

const EXAMPLES = [
  "Something spicy under ₹300 that arrives in 30 minutes",
  "Get me a light Jain lunch",
  "Chicken biryani for two",
  "Where is my order?",
];

let nextId = 1;

// Show the model's **bold** markdown as bold text. Built from React elements, never raw HTML.
// While the reply is still streaming, a blinking cursor follows the text.
function RichText({ text, streaming = false }: { text: string; streaming?: boolean }) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return (
    <p>
      {parts.map((part, i) => (i % 2 === 1 ? <strong key={i}>{part}</strong> : part))}
      {streaming && <span className="cursor" aria-hidden="true" />}
    </p>
  );
}

// A new chat message with an id.
function message(role: ChatMessage["role"], text: string, extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id: nextId++, role, text, trace: [], ...extra };
}

export function ChatPage({ profile }: { profile: Profile }) {
  const [messages, setMessages] = useState<ChatMessage[]>(() => [
    message("genie", `Hi${profile.name ? " " + profile.name : ""}! What would you like to eat? I'll stick to your `
      + `${profile.diet} diet${profile.allergens.length ? ` and avoid ${profile.allergens.join(", ")}` : ""}.`),
  ]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [cart, setCart] = useState<Cart | null>(null);
  const [placedIds, setPlacedIds] = useState<string[]>([]);    // confirmation ids that became orders
  const [ordersVersion, setOrdersVersion] = useState(0);
  const [usual, setUsual] = useState<UsualDish | null>(null);   // the user's usual dish, if still allowed
  const latestPreviewRef = useRef<string | undefined>(undefined);  // the newest confirmation id seen
  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // Preference memory: the user's usual dish (only one the server says they can still have today).
  useEffect(() => {
    api<OrderHistory>("/orders/history")
      .then((h) => setUsual(h.usual.find((u) => u.allowed_for_you) ?? null))
      .catch(() => {});
  }, [ordersVersion]);

  // Show the current cart when the page opens.
  useEffect(() => {
    api<Cart>("/cart").then(setCart).catch(() => {});
  }, []);

  // Keep the newest message in view.
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  // Change one message (the Genie reply that is being built).
  function update(id: number, change: (m: ChatMessage) => ChatMessage) {
    setMessages((current) => current.map((m) => (m.id === id ? change(m) : m)));
  }

  // One streamed event from the server -> update the reply, the trace, the cart or the orders.
  function handleEvent(replyId: number, event: GenieEvent) {
    const data = event.data;
    switch (event.type) {
      case "conversation":
        setConversationId(data.conversation_id);
        break;
      case "token":
        // The reply text, a few words at a time.
        update(replyId, (m) => ({ ...m, text: m.text + data.text }));
        break;
      case "tool_call":
        // Text written before a tool call was the model thinking aloud: clear it, the real answer comes later.
        update(replyId, (m) => ({ ...m, text: "", trace: [...m.trace, { tool: data.tool, args: data.args ?? {} }] }));
        break;
      case "tool_result":
        update(replyId, (m) => {
          const trace = [...m.trace];
          const i = trace.findLastIndex((t) => t.tool === data.tool && t.ok === undefined);
          // Show the arguments that were really sent (Genie cleans up small-model mistakes first).
          if (i >= 0) trace[i] = { ...trace[i], args: data.args ?? trace[i].args, ok: data.ok,
                                   summary: data.summary, latency_ms: data.latency_ms };
          return { ...m, trace };
        });
        break;
      case "cart":
        setCart(data.cart);
        break;
      case "preview":
        latestPreviewRef.current = data.preview.confirmation_id;
        update(replyId, (m) => ({ ...m, preview: data.preview }));
        break;
      case "order": {
        const placed = latestPreviewRef.current;
        if (placed) setPlacedIds((ids) => [...ids, placed]);
        setCart(null);
        setOrdersVersion((v) => v + 1);
        break;
      }
      case "done":
        update(replyId, (m) => ({
          ...m, text: data.reply, pending: false,
          stats: `${data.llm_calls} model call${data.llm_calls === 1 ? "" : "s"} · ${data.latency_s.toFixed(1)}s`,
        }));
        break;
      case "error":
        update(replyId, (m) => ({ ...m, text: data.message, pending: false, error: true }));
        if (data.code === "NOT_FOUND" || data.code === "CONVERSATION_ENDED") setConversationId(null);
        break;
    }
  }

  // The confirmation id of the most recent preview shown in the chat.
  function lastPreviewId(): string | undefined {
    for (let i = messages.length - 1; i >= 0; i--) {
      const preview = messages[i].preview;
      if (preview) return preview.confirmation_id;
    }
    return undefined;
  }

  // Send a message and stream Genie's reply into a new chat bubble.
  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    const reply = message("genie", "", { pending: true });
    setMessages((current) => [...current, message("user", trimmed), reply]);
    setInput("");
    setBusy(true);
    try {
      await sendChat(trimmed, conversationId, (event) => handleEvent(reply.id, event));
    } catch {
      update(reply.id, (m) => ({ ...m, text: "Couldn't reach Genie. Is the server running?", pending: false, error: true }));
    } finally {
      update(reply.id, (m) => (m.pending ? { ...m, pending: false } : m));
      setBusy(false);
      inputRef.current?.focus();
    }
  }

  // Live order updates go into the chat too.
  function onOrderStatus(order: Order, status: OrderStatus) {
    setMessages((current) => [...current, message("status", `${order.restaurant_name}: ${statusLabel(status)}`)]);
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    send(input);
  }

  // Which state a preview card is in: waiting for yes, already ordered, or replaced by a newer preview.
  function previewState(preview: Preview): "waiting" | "placed" | "old" {
    if (placedIds.includes(preview.confirmation_id)) return "placed";
    return preview.confirmation_id === lastPreviewId() ? "waiting" : "old";
  }

  return (
    <div className="chat-layout">
      <section className="chat">
        <div className="messages">
          {messages.map((m) => (
            <div key={m.id} className={`bubble ${m.role}${m.error ? " error" : ""}`}>
              {m.role === "genie" && <ToolTrace items={m.trace} live={!!m.pending} />}
              {m.preview && (
                <PreviewCard preview={m.preview} state={previewState(m.preview)} busy={busy}
                             onConfirm={() => send("yes")}
                             onChange={() => { setInput("Change the order: "); inputRef.current?.focus(); }} />
              )}
              {m.pending && !m.text
                ? <span className="typing">Genie is thinking…</span>
                : <RichText text={m.text} streaming={!!m.pending} />}
              {m.stats && <div className="muted small">{m.stats}</div>}
            </div>
          ))}
          {messages.length === 1 && (
            <div className="examples">
              {usual && (
                <button className="chip usual" onClick={() => send("order my usual")}>
                  Your usual: {usual.name} from {usual.restaurant_name} · ₹{usual.price} (ordered {usual.times_ordered}×)
                </button>
              )}
              {EXAMPLES.map((e) => <button key={e} className="chip" onClick={() => send(e)}>{e}</button>)}
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        <form className="composer" onSubmit={onSubmit}>
          <input ref={inputRef} value={input} onChange={(e) => setInput(e.target.value)} maxLength={2000}
                 placeholder="e.g. paneer biryani under ₹400, no dairy" disabled={busy} autoFocus />
          <button className="primary" disabled={busy || !input.trim()}>Send</button>
        </form>
      </section>

      <aside className="sidebar">
        <CartPanel cart={cart} />
        <OrdersPanel version={ordersVersion} onStatus={onOrderStatus} />
      </aside>
    </div>
  );
}
