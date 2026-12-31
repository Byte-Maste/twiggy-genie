// Auth page: sign in or create an account, with Google or with email and a password.
// Left: a blue panel that says what Twiggy Genie does. Right: the form.
// Creating an account has two steps: the account (Google, or email + password), then the food profile
// (diet, allergens, city) that Genie must respect. A new Google user goes straight to the profile step.

import { useEffect, useState, type FormEvent } from "react";
import { Bike, MessageSquareText, ReceiptText, ShieldCheck, ArrowLeft } from "lucide-react";
import { ApiError, api, setToken } from "./api";
import { emailLink } from "./emailLink";
import { GoogleButton, authConfig } from "./GoogleButton";
import { PasswordReset } from "./PasswordReset";
import { EMPTY_PROFILE, ProfileFields, type ProfileForm } from "./ProfileFields";

// What signing in returns. restored = it cancelled a pending account deletion.
interface Session { token: string; restored: boolean }

type Mode = "signin" | "signup";
type Step = "account" | "profile" | "reset";

const FEATURES = [
  { icon: MessageSquareText, title: "Just say what you're craving", text: "In English or Hinglish, typed or spoken." },
  { icon: ShieldCheck, title: "Your diet and allergies, always", text: "Checked in code on every dish, not left to the AI." },
  { icon: ReceiptText, title: "Nothing is ordered until you say yes", text: "You see the full preview first." },
  { icon: Bike, title: "Live tracking", text: "From the kitchen to your door." },
];

// The profile as the API expects it (an empty address means "my city centre").
function profileBody(profile: ProfileForm) {
  return { ...profile, address_text: profile.address_text || null };
}

export function AuthPage({ onSignedIn, notice: firstNotice }: { onSignedIn: (restored: boolean) => void; notice?: string }) {
  const [mode, setMode] = useState<Mode>("signin");
  const [step, setStep] = useState<Step>(emailLink?.kind === "reset" ? "reset" : "account");
  const [resetToken, setResetToken] = useState(emailLink?.kind === "reset" ? emailLink.token : null);
  const [resetOn, setResetOn] = useState(false);   // the server can send the "forgot password" email
  const [notice, setNotice] = useState(
    firstNotice || (emailLink?.kind === "verify" ? "Sign in to confirm your email address." : ""));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [profile, setProfile] = useState<ProfileForm>(EMPTY_PROFILE);
  const [googleCredential, setGoogleCredential] = useState<string | null>(null);  // a new Google user
  const [googleOn, setGoogleOn] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { authConfig().then((c) => setResetOn(c.password_reset)); }, []);

  // Keep the token and enter the app.
  function finish(session: Session) {
    setToken(session.token);
    onSignedIn(session.restored);
  }

  // Run one request with the busy flag and a readable error.
  async function attempt(work: () => Promise<void>) {
    setError("");
    setBusy(true);
    try {
      await work();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  // Google said who this is. Known person: signed in. New person: ask for their food profile next.
  function onGoogle(credential: string) {
    setError("");
    setBusy(true);
    api<Session>("/auth/google", { method: "POST", body: { credential } })
      .then((r) => finish(r))
      .catch((e) => {
        if (e instanceof ApiError && e.code === "PROFILE_REQUIRED") {
          const name = typeof e.details?.name === "string" ? e.details.name : "";
          setProfile((p) => ({ ...p, name: p.name || name }));
          setGoogleCredential(credential);
          setStep("profile");
        } else {
          setError(e instanceof Error ? e.message : "Google sign-in failed");
        }
      })
      .finally(() => setBusy(false));
  }

  // Email form: sign in, or (sign up) move on to the profile step.
  function submitAccount(event: FormEvent) {
    event.preventDefault();
    if (mode === "signup") {
      setError("");
      setStep("profile");
      return;
    }
    attempt(async () => {
      const r = await api<Session>("/auth/login", { method: "POST", body: { email, password } });
      finish(r);
    });
  }

  // Profile step: create the account (with Google, or with the email and password from step 1).
  function submitProfile(event: FormEvent) {
    event.preventDefault();
    attempt(async () => {
      const r = googleCredential
        ? await api<Session>("/auth/google", {
            method: "POST", body: { credential: googleCredential, profile: profileBody(profile) } })
        : await api<Session>("/auth/signup", {
            method: "POST", body: { email, password, ...profileBody(profile) } });
      finish(r);
    });
  }

  // Switch between "Sign in" and "Create account".
  function switchMode(next: Mode) {
    setMode(next);
    setStep("account");
    setGoogleCredential(null);
    setError("");
  }

  return (
    <div className="auth">
      <section className="auth-hero" aria-hidden="false">
        <div className="brand on-dark"><span className="brand-mark">T</span> Twiggy <span>Genie</span></div>
        <div className="auth-hero-body">
          <h1>Food you can trust, ordered by chat.</h1>
          <p>Tell Genie what you feel like eating. It finds dishes that fit your diet, allergies and budget, shows
             you the order, and only places it when you say yes.</p>
          <ul className="auth-flow">
            {FEATURES.map(({ icon: Icon, title, text }) => (
              <li key={title}>
                <span className="auth-flow-icon"><Icon size={18} aria-hidden="true" /></span>
                <span><strong>{title}</strong><span>{text}</span></span>
              </li>
            ))}
          </ul>
        </div>
        <p className="auth-hero-foot">Also works inside Claude and other AI apps, through MCP.</p>
      </section>

      <section className="auth-panel">
        <div className="brand auth-panel-brand"><span className="brand-mark">T</span> Twiggy <span className="muted">Genie</span></div>
        {step === "reset" ? (
          <PasswordReset token={resetToken} onBack={(message) => {
            setResetToken(null); setStep("account"); setMode("signin"); setNotice(message ?? "");
          }} />
        ) : step === "account" ? (
          <div className="auth-card">
            <h2>{mode === "signin" ? "Welcome back" : "Create your account"}</h2>
            <p className="muted">{mode === "signin" ? "Sign in to keep ordering with Genie."
                                                   : "It takes a minute. Then tell Genie what you'd like."}</p>
            {notice && <p className="callout" role="status">{notice}</p>}

            {googleOn && (
              <>
                <GoogleButton text={mode === "signin" ? "signin_with" : "signup_with"} onCredential={onGoogle}
                              onUnavailable={() => setGoogleOn(false)} />
                <div className="or-divider">or {mode === "signin" ? "sign in" : "sign up"} with email</div>
              </>
            )}

            {/* Email and password: always offered, for people who'd rather not use Google. */}
            <form className="fields" onSubmit={submitAccount}>
              <label>
                Email
                <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)}
                       autoComplete="email" placeholder="you@example.com" />
              </label>
              <label>
                Password
                <input type="password" required minLength={mode === "signup" ? 8 : undefined} value={password}
                       onChange={(e) => setPassword(e.target.value)} placeholder={mode === "signup" ? "At least 8 characters" : ""}
                       autoComplete={mode === "signin" ? "current-password" : "new-password"} />
              </label>
              {mode === "signin" && resetOn && (
                <button type="button" className="link small" onClick={() => setStep("reset")}>Forgot password?</button>
              )}
              {error && <p className="callout danger" role="alert">{error}</p>}
              <button className="primary wide" disabled={busy}>
                {busy ? "Please wait…" : mode === "signin" ? "Sign in" : "Continue"}
                </button>
            </form>

            <p className="auth-switch">
              {mode === "signin" ? "New to Twiggy? " : "Already have an account? "}
              <button type="button" className="link" onClick={() => switchMode(mode === "signin" ? "signup" : "signin")}>
                {mode === "signin" ? "Create an account" : "Sign in"}
              </button>
            </p>
          </div>
        ) : (
          <form className="auth-card wide-card" onSubmit={submitProfile}>
            <button type="button" className="link back" onClick={() => { setStep("account"); setGoogleCredential(null); }}>
              <ArrowLeft size={16} aria-hidden="true" /> Back
            </button>
            <div className="stepper" aria-label="Step 2 of 2"><span className="done" /><span className="done" /></div>
            <h2>{profile.name ? `Almost there, ${profile.name.split(" ")[0]}` : "Your food profile"}</h2>
            <p className="muted">Genie uses this on every order. Dishes with your allergens, or outside your diet, are
               never added. You can change it any time.</p>
            <ProfileFields value={profile} onChange={setProfile} />
            {error && <p className="callout danger" role="alert">{error}</p>}
            <button className="primary wide" disabled={busy}>{busy ? "Creating your account…" : "Create account"}</button>
          </form>
        )}
      </section>
    </div>
  );
}
