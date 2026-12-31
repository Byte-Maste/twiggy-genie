// Password reset: ask for the email with the link ("Forgot password?"), and choose a new password from that link.

import { useState, type FormEvent } from "react";
import { ArrowLeft } from "lucide-react";
import { api } from "./api";

interface Props {
  token: string | null;                // from the emailed link; null = ask for the email first
  onBack: (notice?: string) => void;   // to the sign-in form
}

export function PasswordReset({ token, onBack }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (token) {
        await api("/auth/reset", { method: "POST", body: { token, password } });
        onBack("Your password is changed. Sign in with the new one.");
      } else {
        await api("/auth/forgot", { method: "POST", body: { email } });
        setSent(true);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="auth-card" onSubmit={submit}>
      <button type="button" className="link back" onClick={() => onBack()}>
        <ArrowLeft size={16} aria-hidden="true" /> Back to sign in
      </button>
      <h2>{token ? "Choose a new password" : "Reset your password"}</h2>
      {sent ? (
        <p className="muted" role="status">If {email} has an account, a link is on its way. It works for one hour.
          Check your spam folder too.</p>
      ) : (
        <div className="fields">
          {token ? (
            <label>
              New password
              <input type="password" required minLength={8} maxLength={128} value={password} autoComplete="new-password"
                     onChange={(e) => setPassword(e.target.value)} placeholder="At least 8 characters" />
            </label>
          ) : (
            <label>
              Email
              <input type="email" required value={email} autoComplete="email"
                     onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" />
            </label>
          )}
          {error && <p className="callout danger" role="alert">{error}</p>}
          <button className="primary wide" disabled={busy}>
            {busy ? "Please wait…" : token ? "Save new password" : "Email me a link"}
          </button>
        </div>
      )}
    </form>
  );
}
