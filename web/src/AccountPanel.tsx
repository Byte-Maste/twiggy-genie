// Account panel (on the Profile page): the email address and whether it's confirmed, and deleting the account.

import { useState, type FormEvent } from "react";
import { api, type Account } from "./api";

interface Props {
  account: Account;
  onDeleted: () => void;
}

// "Please confirm your email" with a button to send the link again. Shown at the top of the app too.
export function VerifyNotice({ account }: { account: Account }) {
  const [note, setNote] = useState("");
  if (account.email_verified || !account.email_enabled) return null;

  function sendAgain() {
    api("/auth/verify/send", { method: "POST" })
      .then(() => setNote(`Sent to ${account.email}. Open the link in this browser.`))
      .catch((e) => setNote(e instanceof Error ? e.message : "Could not send the email"));
  }

  return (
    <p className="callout warn" role="status">
      {note || <>Please confirm your email address{account.verification_required && " to chat and order"}: open the link
        we sent to {account.email}. <button type="button" className="link" onClick={sendAgain}>Send it again</button></>}
    </p>
  );
}

export function AccountPanel({ account, onDeleted }: Props) {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function remove(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api("/me/account/delete", { method: "POST", body: { confirm, password: password || null } });
      onDeleted();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not delete the account");
      setBusy(false);
    }
  }

  return (
    <section className="card narrow account-panel">
      <h2>Your account</h2>
      <p className="muted small">{account.email}{account.email_verified && " · confirmed"}</p>
      <VerifyNotice account={account} />
      {!open ? (
        <div><button className="link danger" onClick={() => setOpen(true)}>Delete my account</button></div>
      ) : (
        <form className="fields" onSubmit={remove}>
          <p className="callout danger">
            You are signed out everywhere and your MCP tokens stop working now. Your profile, orders and chats are
            erased for good after {account.retention_days} days. Signing in before then brings the account back.
          </p>
          {account.has_password && (
            <label>
              Your password
              <input type="password" required value={password} autoComplete="current-password"
                     onChange={(e) => setPassword(e.target.value)} />
            </label>
          )}
          <label>
            Type DELETE to confirm
            <input required pattern="DELETE" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
          </label>
          {error && <p className="callout danger" role="alert">{error}</p>}
          <div className="preview-actions">
            <button className="primary" disabled={busy || confirm !== "DELETE"}>{busy ? "Deleting…" : "Delete my account"}</button>
            <button type="button" className="ghost" onClick={() => setOpen(false)}>Keep it</button>
          </div>
        </form>
      )}
    </section>
  );
}
