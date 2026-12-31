// Order stream: live status of one order (GET /api/orders/{id}/events, Server-Sent Events).
// Read with fetch instead of EventSource, because EventSource can't send headers and the login token must never be
// in a URL (URLs end up in server logs). If the connection drops, it connects again after a few seconds.

import { authHeaders, sessionExpired, type OrderStatus } from "./api";
import { readEvents } from "./chatStream";

const RETRY_MS = 3000;
const FINISHED: OrderStatus[] = ["DELIVERED", "CANCELLED"];

// Call onStatus for every status, until the order is finished. Returns a function that stops listening.
export function watchOrder(orderId: string, onStatus: (status: OrderStatus) => void): () => void {
  const abort = new AbortController();
  let finished = false;

  // One connection, from open to close. Returns false when trying again makes no sense.
  async function listen(): Promise<boolean> {
    const response = await fetch(`/api/orders/${encodeURIComponent(orderId)}/events`, {
      headers: { ...authHeaders(), Accept: "text/event-stream" }, signal: abort.signal,
    });
    if (response.status === 401) sessionExpired();
    if (response.status >= 400 && response.status < 500) return false;
    if (!response.ok || !response.body) return true;
    await readEvents(response.body, (event) => {
      if (event.type !== "status" || abort.signal.aborted) return;
      const status = event.data.status as OrderStatus;
      onStatus(status);
      if (FINISHED.includes(status)) finished = true;
    });
    return !finished;
  }

  (async () => {
    while (!abort.signal.aborted && !finished) {
      try {
        if (!(await listen())) return;
      } catch {
        // the connection dropped (or we stopped it): the loop decides
      }
      await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
    }
  })();
  return () => abort.abort();
}
