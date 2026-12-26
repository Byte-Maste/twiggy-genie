// Auth page: log in, or sign up with a profile (diet, allergens, city, budget).

import { useState, type FormEvent } from "react";
import { api, setToken } from "./api";
import { EMPTY_PROFILE, ProfileFields, type ProfileForm } from "./ProfileFields";

export function AuthPage({ onSignedIn }: { onSignedIn: () => void }) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [profile, setProfile] = useState<ProfileForm>(EMPTY_PROFILE);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // Send the form. Both endpoints answer with { token } on success.
  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const body = mode === "login"
        ? { email, password }
        : { email, password, ...profile, address_text: profile.address_text || null };
      const result = await api<{ token: string }>(`/auth/${mode}`, { method: "POST", body });
      setToken(result.token);
      onSignedIn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth">
      <form className="card auth-card" onSubmit={submit}>
        <div className="brand big"><span className="brand-mark">T</span> Twiggy <span className="muted">Genie</span></div>
        <p className="muted">Order food by chatting. Genie respects your diet and allergies, and always asks before ordering.</p>

        <div className="tabs">
          <button type="button" className={mode === "login" ? "tab active" : "tab"} onClick={() => setMode("login")}>Log in</button>
          <button type="button" className={mode === "signup" ? "tab active" : "tab"} onClick={() => setMode("signup")}>Sign up</button>
        </div>

        <label>
          Email
          <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
        </label>
        <label>
          Password
          <input type="password" required minLength={mode === "signup" ? 8 : undefined} value={password}
                 onChange={(e) => setPassword(e.target.value)}
                 autoComplete={mode === "login" ? "current-password" : "new-password"} />
        </label>

        {mode === "signup" && <ProfileFields value={profile} onChange={setProfile} />}
        {error && <p className="error">{error}</p>}

        <button className="primary" disabled={busy}>{busy ? "Please wait…" : mode === "login" ? "Log in" : "Create account"}</button>
      </form>
    </div>
  );
}
