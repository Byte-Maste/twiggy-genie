// Google button: Google's official "Continue with Google" button (Google Identity Services).
// Google gives us a signed ID token ("credential"); the server checks it. The client id comes from
// GET /api/auth/config, so the button simply doesn't appear when the server has no GOOGLE_CLIENT_ID.

import { useEffect, useRef, useState } from "react";
import { api } from "./api";

const SCRIPT_URL = "https://accounts.google.com/gsi/client";

// The small part of Google's script that we use.
interface GoogleIdentity {
  initialize(options: { client_id: string; callback: (response: { credential: string }) => void;
                        ux_mode?: "popup"; auto_select?: boolean; context?: string }): void;
  renderButton(parent: HTMLElement, options: Record<string, unknown>): void;
}
type GoogleWindow = Window & { google?: { accounts: { id: GoogleIdentity } } };

let scriptPromise: Promise<void> | null = null;

// Load Google's script once for the whole page.
function loadGoogleScript(): Promise<void> {
  if (!scriptPromise) {
    scriptPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = SCRIPT_URL;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => { scriptPromise = null; reject(new Error("Couldn't load Google sign-in")); };
      document.head.appendChild(script);
    });
  }
  return scriptPromise;
}

// What the server offers on the sign-in page, asked once.
interface AuthConfig { google_client_id: string | null; password_reset: boolean }
let configPromise: Promise<AuthConfig> | null = null;
export function authConfig(): Promise<AuthConfig> {
  configPromise ??= api<AuthConfig>("/auth/config").catch(() => ({ google_client_id: null, password_reset: false }));
  return configPromise;
}

// The public client id. null = Google sign-in is off on this server.
export function googleClientId(): Promise<string | null> {
  return authConfig().then((c) => c.google_client_id);
}

interface Props {
  text: "signin_with" | "signup_with" | "continue_with";
  onCredential: (credential: string) => void;
  onUnavailable?: () => void;   // Google sign-in is off, or its script didn't load
}

export function GoogleButton({ text, onCredential, onUnavailable }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const callback = useRef(onCredential);   // always call the newest handler
  callback.current = onCredential;
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const clientId = await googleClientId();
      if (!clientId) { onUnavailable?.(); return; }
      try {
        await loadGoogleScript();
      } catch {
        onUnavailable?.();
        return;
      }
      const google = (window as GoogleWindow).google;
      if (cancelled || !google || !box.current) return;
      google.accounts.id.initialize({
        client_id: clientId, ux_mode: "popup", auto_select: false,
        callback: (response) => callback.current(response.credential),
      });
      google.accounts.id.renderButton(box.current, {
        type: "standard", theme: "outline", size: "large", shape: "rectangular", text,
        logo_alignment: "center", width: Math.min(box.current.offsetWidth || 360, 400),
      });
      setReady(true);
    })();
    return () => { cancelled = true; };
  }, [text]);

  return <div className={ready ? "google-button" : "google-button loading"} ref={box} aria-busy={!ready} />;
}
