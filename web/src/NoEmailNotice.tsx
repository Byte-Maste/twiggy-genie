// No-email notice: a popup for new accounts while this server has no email provider. No confirmation email will come,
// and a forgotten password can't be reset. Shown once per browser; it stops by itself once SMTP is set up.

import { useEffect, useRef, useState } from "react";
import { MailX } from "lucide-react";
import type { Account } from "./api";

const SEEN_KEY = "twiggy_no_email_notice_v1";

// Has this browser already seen the notice? Storage can be blocked, so never throw.
function noticeSeen(): boolean {
  try {
    return localStorage.getItem(SEEN_KEY) === "1";
  } catch {
    return false;
  }
}

export function NoEmailNotice({ account }: { account: Account }) {
  const [open, setOpen] = useState(() => !noticeSeen());
  const dialog = useRef<HTMLDivElement>(null);
  const needed = !account.email_enabled && !account.email_verified && account.has_password;
  const visible = open && needed;

  // Close and remember.
  function close() {
    try {
      localStorage.setItem(SEEN_KEY, "1");
    } catch {
      // fine: it may show again next time
    }
    setOpen(false);
  }

  // Focus the popup when it opens; Esc closes it.
  useEffect(() => {
    if (!visible) return;
    dialog.current?.focus();
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") close(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [visible]);

  if (!visible) return null;
  return (
    <div className="overlay" onClick={close}>
      <div className="guide" role="dialog" aria-modal="true" aria-labelledby="no-email-title" tabIndex={-1} ref={dialog}
           onClick={(e) => e.stopPropagation()}>
        <div className="guide-icon"><MailX size={26} aria-hidden="true" /></div>
        <h2 id="no-email-title">You won't get a verification email</h2>
        <p className="guide-text">This is a demo and it doesn't send emails yet. Your account is ready, so you can start
          using it now.</p>
        <ul className="guide-tips">
          <li>Keep your password safe: we can't send a reset link if you forget it.</li>
          <li>Orders are simulated. No real food is delivered and no money is charged.</li>
        </ul>
        <div className="guide-actions end"><button className="primary" onClick={close}>Got it</button></div>
      </div>
    </div>
  );
}
