// App: signed out -> the sign-in page. Signed in -> the header with Chat / Profile / MCP tokens.

import { useEffect, useState } from "react";
import { ApiError, api, getToken, setToken, type Profile } from "./api";
import { AuthPage } from "./AuthPage";
import { ChatPage } from "./ChatPage";
import { ProfilePage } from "./ProfilePage";
import { TokensPage } from "./TokensPage";

type Page = "chat" | "profile" | "tokens";

export function App() {
  const [signedIn, setSignedIn] = useState(getToken() !== null);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [page, setPage] = useState<Page>("chat");

  // Load the profile after signing in. A 401 means the saved token is no longer valid.
  useEffect(() => {
    if (!signedIn) return;
    api<Profile>("/me/profile")
      .then(setProfile)
      .catch((error) => {
        if (error instanceof ApiError && error.status === 401) signOut();
      });
  }, [signedIn]);

  // Log out on the server (the session is revoked), then forget the token here.
  async function signOut() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      // already invalid: nothing to revoke
    }
    setToken(null);
    setProfile(null);
    setSignedIn(false);
  }

  if (!signedIn) return <AuthPage onSignedIn={() => setSignedIn(true)} />;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">T</span> Twiggy <span className="muted">Genie</span>
        </div>
        <nav className="tabs">
          <button className={page === "chat" ? "tab active" : "tab"} onClick={() => setPage("chat")}>Chat</button>
          <button className={page === "profile" ? "tab active" : "tab"} onClick={() => setPage("profile")}>Profile</button>
          <button className={page === "tokens" ? "tab active" : "tab"} onClick={() => setPage("tokens")}>MCP tokens</button>
        </nav>
        <div className="topbar-right">
          {profile && <span className="muted small">{profile.city} · {profile.diet}</span>}
          <button className="ghost" onClick={signOut}>Sign out</button>
        </div>
      </header>

      <main className="content">
        {!profile && <p className="muted center">Loading…</p>}
        {profile && page === "chat" && <ChatPage profile={profile} />}
        {profile && page === "profile" && <ProfilePage profile={profile} onSaved={setProfile} />}
        {profile && page === "tokens" && <TokensPage />}
      </main>
    </div>
  );
}
