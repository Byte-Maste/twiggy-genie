// Email links: the app is opened from an email as /app/#reset=... or /app/#verify=...
// The secret is after the "#", which the browser never sends to a server. Read it once, then clean the address bar.

export interface EmailLink {
  kind: "reset" | "verify";
  token: string;
}

function readLink(): EmailLink | null {
  const match = /^#(reset|verify)=([\w-]{20,100})$/.exec(window.location.hash);
  if (!match) return null;
  window.history.replaceState(null, "", window.location.pathname);
  return { kind: match[1] as EmailLink["kind"], token: match[2] };
}

export const emailLink = readLink();   // read once, when the page loads
