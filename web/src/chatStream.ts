// Chat stream: send a message to Genie (POST /api/chat) and read its Server-Sent Events as they arrive.
// EventSource can only do GET, so we read the response body ourselves and split it into events.

import { authHeaders, sessionExpired } from "./api";

export interface GenieEvent {
  type: string; // conversation | token | tool_call | tool_result | results | cart | preview | order | done | error
  data: any; // each event type has its own shape, see ChatPage.handleEvent
}

// One SSE block ("event: x" + "data: {...}") -> { type, data }.
function parseBlock(block: string): GenieEvent | null {
  let type = "message";
  const dataLines: string[] = [];
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith("event:")) type = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  if (dataLines.length === 0) return null;
  try {
    return { type, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return { type, data: dataLines.join("\n") };
  }
}

// Send one message and call onEvent for every event, until "done" or "error".
export async function sendChat(
  message: string,
  conversationId: string | null,
  onEvent: (event: GenieEvent) => void,
): Promise<void> {
  const response = await fetch("/api/chat", {
    method: "POST",
    headers: { ...authHeaders(), Accept: "text/event-stream" },
    body: JSON.stringify({ message, conversation_id: conversationId }),
  });

  // Errors before streaming starts (busy, not found...) come back as normal JSON.
  if (!response.ok || !response.body) {
    if (response.status === 401) sessionExpired();
    const data = await response.json().catch(() => ({}));
    onEvent({ type: "error", data: { code: data.code ?? "ERROR", message: data.message ?? response.statusText } });
    return;
  }

  let finished = false;
  await readEvents(response.body, (event) => {
    if (event.type === "done" || event.type === "error") finished = true;
    onEvent(event);
  });
  // The server closed the stream without an answer (e.g. it restarted): say so instead of leaving an empty bubble.
  if (!finished) {
    onEvent({ type: "error", data: { code: "DISCONNECTED",
      message: "The connection to Genie was lost. Check Your orders before ordering again." } });
  }
}

// Read an event stream chunk by chunk. Events are separated by a blank line.
export async function readEvents(body: ReadableStream<Uint8Array>, onEvent: (event: GenieEvent) => void): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      const event = parseBlock(block);
      if (event) onEvent(event);
    }
  }
}
