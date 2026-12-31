// Chat page: talk to Genie. Replies stream in with a visible tool trace; the cart and orders update live.
// Genie decides nothing about safety here: the server and the order guard enforce every rule.
// Chats are saved on the server: the open chat comes back after a refresh, and older ones are in the sidebar.

import { useEffect, useRef, useState, type FormEvent } from "react";
import { CloudSun, History, Mic, PanelLeft, SendHorizontal, SquarePen, Sparkles, Square, Volume2, VolumeX } from "lucide-react";
import { ApiError, api, type Cart, type ConversationOut, type Order, type OrderHistory, type OrderStatus, type Preview,
         type Menu, type MenuDish, type Profile, type SearchResult, type Suggestions, type UsualDish } from "./api";
import { CartPanel } from "./CartPanel";
import { MenuCard } from "./MenuCard";
import { RestaurantCards } from "./RestaurantCards";
import { FoodPhoto, dishPhoto } from "./photos";
import { ChatHistory } from "./ChatHistory";
import { sendChat, type GenieEvent } from "./chatStream";
import { OrdersPanel, statusLabel } from "./OrdersPanel";
import { PreviewCard } from "./PreviewCard";
import { ToolTrace, type TraceItem } from "./ToolTrace";
import { canListen, canSpeak, listenErrorMessage, listenOnce, primeSpeech, speak, stopSpeaking } from "./voice";

const SPEAK_KEY = "twiggy_speak_replies";

// Remembered "speak replies" choice. Storage can be blocked, so never let it throw.
function loadSpeakSetting(): boolean {
  try {
    return localStorage.getItem(SPEAK_KEY) === "1";
  } catch {
    return false;
  }
}

function saveSpeakSetting(on: boolean): void {
  try {
    localStorage.setItem(SPEAK_KEY, on ? "1" : "0");
  } catch {
    // not remembered across reloads; that's fine
  }
}

// The open chat's id, so a page refresh shows the same chat again. Cleared on sign-out.
const CONVO_KEY = "twiggy_conversation";

function loadSavedConversation(): string | null {
  try {
    return localStorage.getItem(CONVO_KEY);
  } catch {
    return null;
  }
}

export function saveConversation(id: string | null): void {
  try {
    if (id) localStorage.setItem(CONVO_KEY, id);
    else localStorage.removeItem(CONVO_KEY);
  } catch {
    // a refresh will just start a new chat
  }
}

interface ChatMessage {
  id: number;
  role: "user" | "genie" | "status";
  text: string;
  trace: TraceItem[];
  preview?: Preview;
  results?: { tool: string; data: unknown }[];   // search results and menus, shown as cards
  pending?: boolean;
  error?: boolean;
  stats?: string;
}

const POLL_MS = 2000;   // how often to check on a reply that was still being written when the page opened

const EXAMPLES = [
  "Something spicy under ₹300 that arrives in 30 minutes",
  "Kuch meetha chahiye 200 ke andar",
  "Get me a light Jain lunch",
  "Chicken biryani for two",
  "Where is my order?",
];

let nextId = 1;

// "Lunch time · 26°C, cloudy in Mumbai"
function momentText(s: Suggestions): string {
  const meal = s.meal.charAt(0).toUpperCase() + s.meal.slice(1);
  const sky = s.weather ? ` · ${Math.round(s.weather.temperature_c)}°C, ${s.weather.condition}` : "";
  return `${meal} time${sky} in ${s.city}`;
}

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

// The greeting every chat starts with.
function greeting(profile: Profile): ChatMessage {
  return message("genie", `Hi${profile.name ? " " + profile.name : ""}! What would you like to eat? I'll stick to your `
    + `${profile.diet} diet${profile.allergens.length ? ` and avoid ${profile.allergens.join(", ")}` : ""}.`);
}

// A saved chat from the server -> chat bubbles (after the greeting).
function savedMessages(profile: Profile, convo: ConversationOut): ChatMessage[] {
  return [greeting(profile), ...convo.messages.map((m) =>
    m.role === "error" ? message("genie", m.text, { error: true }) : message(m.role, m.text))];
}

interface Props {
  profile: Profile;
  pendingMessage: string | null;   // e.g. "Order again from ..." from the Orders tab: sent once, then cleared
  onPendingSent: () => void;
}

export function ChatPage({ profile, pendingMessage, onPendingSent }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>(() => [greeting(profile)]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [conversationId, setConversationIdState] = useState<string | null>(null);
  const convoRef = useRef<string | null>(null);   // the same id, for code that runs after a state change
  const [ended, setEnded] = useState(false);       // an ended chat can be read but not continued
  const [historyVersion, setHistoryVersion] = useState(0);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [cart, setCart] = useState<Cart | null>(null);
  const [placedIds, setPlacedIds] = useState<string[]>([]);    // confirmation ids that became orders
  const [ordersVersion, setOrdersVersion] = useState(0);
  const [usual, setUsual] = useState<UsualDish | null>(null);   // the user's usual dish, if still allowed
  const [ideas, setIdeas] = useState<Suggestions | null>(null);  // time-of-day and weather ideas
  const [listening, setListening] = useState(false);
  const [speakReplies, setSpeakReplies] = useState(loadSpeakSetting);
  const speakRef = useRef(speakReplies);                         // read by the stream handler
  const stopListeningRef = useRef<(() => void) | null>(null);
  const latestPreviewRef = useRef<string | undefined>(undefined);  // the newest confirmation id seen
  const pollRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const streamingRef = useRef(false);   // sendChat is running
  const closedRef = useRef(false);      // this page was closed (another tab, or signed out)
  const sentRef = useRef(false);   // a message was sent while a saved chat was loading

  // Set the open chat (state, ref and the saved id for refreshes).
  function setConversationId(id: string | null) {
    convoRef.current = id;
    setConversationIdState(id);
    saveConversation(id);
  }

  // Show a saved chat and continue it. A chat that's gone (or someone else's) just starts a new one.
  async function openConversation(id: string) {
    setHistoryOpen(false);
    if (busy) return;
    sentRef.current = false;
    try {
      const convo = await api<ConversationOut>(`/chat/${encodeURIComponent(id)}/messages`);
      if (sentRef.current) return;   // the user already wrote something while this was loading: keep that chat
      setConversationId(convo.id);
      setEnded(convo.ended);
      latestPreviewRef.current = undefined;
      showSaved(convo);
    } catch (e) {
      // Only a chat that's really gone starts a new one; a network problem keeps it for the next refresh.
      if (e instanceof ApiError && e.status === 404) newChat();
      else setMessages([greeting(profile), message("genie", "Couldn't load this chat. Refresh to try again.", { error: true })]);
    }
  }

  // Show a saved chat. If Genie is still answering (the page was refreshed or the tab changed mid-reply), show that
  // and look again every two seconds until the answer is there.
  function showSaved(convo: ConversationOut) {
    const saved = savedMessages(profile, convo);
    setMessages(convo.busy ? [...saved, message("genie", "", { pending: true })] : saved);
    setBusy(convo.busy);
    if (convo.busy) pollRef.current = setTimeout(() => checkAgain(convo), POLL_MS);
  }

  async function checkAgain(previous: ConversationOut) {
    try {
      const convo = await api<ConversationOut>(`/chat/${encodeURIComponent(previous.id)}/messages`);
      if (closedRef.current || convoRef.current !== convo.id) return;
      if (convo.busy) {
        pollRef.current = setTimeout(() => checkAgain(convo), POLL_MS);
        return;
      }
      showSaved(convo);
      refreshCart();
      setOrdersVersion((v) => v + 1);
      setHistoryVersion((v) => v + 1);
    } catch {
      if (!closedRef.current) pollRef.current = setTimeout(() => checkAgain(previous), POLL_MS);
    }
  }

  // Stop checking when the page closes.
  useEffect(() => {
    closedRef.current = false;
    return () => {
      closedRef.current = true;
      clearTimeout(pollRef.current);
    };
  }, []);

  function refreshCart() {
    api<Cart>("/cart").then(setCart).catch(() => {});
  }

  // Start a fresh chat (the old one stays in the sidebar).
  function newChat() {
    setHistoryOpen(false);
    clearTimeout(pollRef.current);
    if (!streamingRef.current) setBusy(false);   // a reply being streamed right now still has to finish
    setMessages([greeting(profile)]);
    setConversationId(null);
    setEnded(false);
    setPlacedIds([]);
    latestPreviewRef.current = undefined;
    inputRef.current?.focus();
  }

  // After a refresh: reopen the chat that was open.
  useEffect(() => {
    const saved = loadSavedConversation();
    if (saved) openConversation(saved);
  }, []);

  // "Order again" from the Orders tab: send it once (in a new chat if this one has ended).
  useEffect(() => {
    if (!pendingMessage || busy) return;
    if (ended) newChat();
    send(pendingMessage);
    onPendingSent();
  }, [pendingMessage, busy]);   // if Genie was busy, this runs again when it's free

  // Preference memory: the user's usual dish (only one the server says they can still have today).
  useEffect(() => {
    api<OrderHistory>("/orders/history")
      .then((h) => setUsual(h.usual.find((u) => u.allowed_for_you) ?? null))
      .catch(() => {});
  }, [ordersVersion]);

  // Ideas for right now (time of day and weather), shown on the start screen.
  useEffect(() => {
    api<Suggestions>("/suggestions").then(setIdeas).catch(() => {});
  }, []);

  // Show the current cart when the page opens.
  useEffect(() => {
    refreshCart();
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
      case "results":
        // Restaurants or a menu from Genie's tools, shown as cards with photos.
        update(replyId, (m) => ({ ...m, results: [...(m.results ?? []), { tool: data.tool, data: data.data }] }));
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
        if (speakRef.current) speak(data.reply);   // voice out: read the final reply aloud
        setHistoryVersion((v) => v + 1);             // the sidebar shows this chat at the top
        break;
      case "error":
        update(replyId, (m) => ({ ...m, text: data.message, pending: false, error: true }));
        if (data.code === "NOT_FOUND" || data.code === "CONVERSATION_ENDED") setConversationId(null);
        setHistoryVersion((v) => v + 1);
        refreshCart();                               // the turn may have changed the cart or placed the order
        setOrdersVersion((v) => v + 1);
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
    sentRef.current = true;
    streamingRef.current = true;
    const reply = message("genie", "", { pending: true });
    setMessages((current) => [...current, message("user", trimmed), reply]);
    setInput("");
    setBusy(true);
    try {
      await sendChat(trimmed, convoRef.current, (event) => handleEvent(reply.id, event));
    } catch {
      update(reply.id, (m) => ({ ...m, text: "Couldn't reach Genie. Is the server running?", pending: false, error: true }));
    } finally {
      update(reply.id, (m) => (m.pending ? { ...m, pending: false } : m));
      streamingRef.current = false;
      setBusy(false);
      inputRef.current?.focus();
    }
  }

  // "Add" on a menu card: ask Genie in the chat (the server checks the dish again; the preview still comes first).
  function addFromMenu(dish: MenuDish, restaurantName: string) {
    send(`Add 1 × ${dish.name} (${dish.id}) from ${restaurantName}`);
  }

  // Live order updates go into the chat too.
  function onOrderStatus(order: Order, status: OrderStatus) {
    setMessages((current) => [...current, message("status", `${order.restaurant_name}: ${statusLabel(status)}`)]);
  }

  // Voice in: listen once, then send what was heard as a normal message. Tap again to stop early.
  async function toggleListening() {
    if (listening) {
      stopListeningRef.current?.();
      return;
    }
    // Firefox has no speech recognition: say so instead of doing nothing.
    if (!canListen()) {
      showVoiceProblem("unsupported");
      return;
    }
    stopSpeaking();
    const { result, stop } = listenOnce((partial) => setInput(partial));  // show the words while speaking
    stopListeningRef.current = stop;
    setListening(true);
    try {
      const heard = await result;
      if (heard) send(heard);
    } catch (e) {
      setInput("");
      showVoiceProblem(e instanceof Error ? e.message : "unknown");
    } finally {
      setListening(false);
      stopListeningRef.current = null;
    }
  }

  // A voice problem, explained in the chat (red), e.g. "Microphone access is blocked...".
  function showVoiceProblem(code: string) {
    const text = code === "unsupported"
      ? "This browser can't listen (Firefox has no speech recognition). Use Chrome, Edge or Safari, or type instead."
      : listenErrorMessage(code);
    setMessages((current) => [...current, message("status", text, { error: true })]);
  }

  // Voice out: turn reading replies aloud on or off (remembered on this device).
  function toggleSpeaking() {
    const on = !speakReplies;
    setSpeakReplies(on);
    speakRef.current = on;
    saveSpeakSetting(on);
    if (on) primeSpeech();  // inside the click, so the browser lets this page speak the next replies
    else stopSpeaking();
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
      <ChatHistory activeId={conversationId} version={historyVersion} open={historyOpen}
                   onClose={() => setHistoryOpen(false)} onOpen={openConversation} onNew={newChat}
                   onDeleted={(id) => { if (id === convoRef.current) newChat(); }} />
      <section className="chat">
        <div className="chat-toolbar">
          <button className="ghost" onClick={() => setHistoryOpen(true)}><PanelLeft size={16} aria-hidden="true" /> History</button>
          <button className="ghost" onClick={newChat}><SquarePen size={16} aria-hidden="true" /> New chat</button>
        </div>
        <div className="messages">
          {messages.map((m) => (
            <div key={m.id} className={`bubble ${m.role}${m.error ? " error" : ""}${m.results?.length ? " wide" : ""}`}>
              {m.role === "genie" && <ToolTrace items={m.trace} live={!!m.pending} />}
              {m.results?.map((r, i) => r.tool === "search_restaurants"
                ? <RestaurantCards key={i} result={r.data as SearchResult} busy={busy} onAdd={addFromMenu} />
                : <MenuCard key={i} menu={r.data as Menu} busy={busy}
                            onAdd={(dish) => addFromMenu(dish, (r.data as Menu).restaurant.name)} />)}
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
            <div className="start">
              {usual && (
                <div className="start-group">
                  <h4><History size={15} aria-hidden="true" /> Order again</h4>
                  <button className="chip usual with-photo" onClick={() => send("order my usual")}>
                    <FoodPhoto src={dishPhoto(usual.name)} label={usual.name} className="chip-photo" />
                    Your usual: {usual.name} from {usual.restaurant_name} · ₹{usual.price} (ordered {usual.times_ordered}×)
                  </button>
                </div>
              )}
              {ideas && ideas.suggestions.length > 0 && (
                <div className="start-group">
                  <h4><CloudSun size={15} aria-hidden="true" /> {momentText(ideas)}</h4>
                  <div className="chips">
                    {ideas.suggestions.map((s) => {
                      const dish = s.dishes[0];
                      return (
                        <button key={s.title} className="chip idea with-photo" title={s.reason}
                                onClick={() => send(`I'd like the ${dish.name} from ${dish.restaurant_name}`)}>
                          <FoodPhoto src={dishPhoto(dish.name)} label={dish.name} className="chip-photo" />
                          {s.title}: {dish.name} · ₹{dish.price}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}
              <div className="start-group">
                <h4><Sparkles size={15} aria-hidden="true" /> Try asking</h4>
                <div className="chips">
                  {EXAMPLES.map((e) => <button key={e} className="chip" onClick={() => send(e)}>{e}</button>)}
                </div>
              </div>
            </div>
          )}
          {ended && (
            <div className="ended-note">
              This chat has ended. <button className="link" onClick={newChat}>Start a new one</button>
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        <form className="composer" onSubmit={onSubmit} aria-disabled={ended}>
          <button type="button" className={listening ? "icon-button listening" : "icon-button"} onClick={toggleListening}
                  disabled={busy} aria-pressed={listening} aria-label={listening ? "Stop listening" : "Speak your order"}
                  title={!canListen() ? "Voice input needs Chrome, Edge or Safari"
                         : listening ? "Listening… tap to stop" : "Speak your order"}>
            {listening ? <Square size={16} aria-hidden="true" /> : <Mic size={18} aria-hidden="true" />}
          </button>
          <input ref={inputRef} value={input} onChange={(e) => setInput(e.target.value)} maxLength={2000}
                 placeholder={ended ? "This chat has ended" : listening ? "Listening…" : "e.g. paneer biryani under ₹400, no dairy"}
                 disabled={busy || ended} autoFocus />
          {canSpeak() && (
            <button type="button" className={speakReplies ? "icon-button on" : "icon-button"} onClick={toggleSpeaking}
                    aria-pressed={speakReplies} aria-label="Speak replies"
                    title={speakReplies ? "Replies are read aloud (tap to turn off)" : "Read replies aloud"}>
              {speakReplies ? <Volume2 size={18} aria-hidden="true" /> : <VolumeX size={18} aria-hidden="true" />}
            </button>
          )}
          <button className="primary send" disabled={busy || !input.trim()} aria-label="Send">
            <SendHorizontal size={18} aria-hidden="true" /> <span>Send</span>
          </button>
        </form>
      </section>

      <aside className="sidebar">
        <CartPanel cart={cart} />
        <OrdersPanel version={ordersVersion} onStatus={onOrderStatus} />
      </aside>
    </div>
  );
}
