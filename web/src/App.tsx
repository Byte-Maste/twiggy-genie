// App: signed out -> the sign-in page. Signed in -> the top bar (Chat / Orders / Profile / MCP tokens) and the page.
// New users see the welcome guide once; the "?" button opens it again.

import { useEffect, useState } from "react";
import { CircleHelp, KeyRound, LogOut, MessageSquareText, Package, UserRound } from "lucide-react";
import { ApiError, api, getToken, setToken, type Profile } from "./api";
import { AuthPage } from "./AuthPage";
import { ChatPage, saveConversation } from "./ChatPage";
import { GuideTour, guideSeen } from "./GuideTour";
import { OrdersPage } from "./OrdersPage";
import { ProfilePage } from "./ProfilePage";
import { TokensPage } from "./TokensPage";

type Page = "chat" | "orders" | "profile" | "tokens";

const TABS = [
  { page: "chat" as const, label: "Chat", icon: MessageSquareText },
  { page: "orders" as const, label: "Orders", icon: Package },
  { page: "profile" as const, label: "Profile", icon: UserRound },
  { page: "tokens" as const, label: "MCP tokens", icon: KeyRound },
];

const DIET_LABEL: Record<string, string> = { veg: "Vegetarian", jain: "Jain", eggetarian: "Eggetarian", nonveg: "Non-veg" };

export function App() {
  const [signedIn, setSignedIn] = useState(getToken() !== null);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [page, setPage] = useState<Page>("chat");
  const [guideOpen, setGuideOpen] = useState(false);
  const [pendingMessage, setPendingMessage] = useState<string | null>(null);   // "Order again", for the chat

  // "Order again": open a new chat and let Genie take it from there (preview and "yes" still needed).
  function orderAgain(message: string) {
    saveConversation(null);
    setPendingMessage(message);
    setPage("chat");
  }

  // Load the profile after signing in. A 401 means the saved token is no longer valid.
  useEffect(() => {
    if (!signedIn) return;
    api<Profile>("/me/profile")
      .then((p) => {
        setProfile(p);
        if (!guideSeen()) setGuideOpen(true);  // first time here: show the welcome guide
      })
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
    saveConversation(null);   // the next person on this browser starts with a new chat
    setProfile(null);
    setPage("chat");
    setSignedIn(false);
  }

  if (!signedIn) return <AuthPage onSignedIn={() => setSignedIn(true)} />;

  const initial = (profile?.name || "?").trim().charAt(0).toUpperCase();

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand"><span className="brand-mark">T</span> Twiggy <span className="muted">Genie</span></div>
        <nav className="tabs" aria-label="Main">
          {TABS.map(({ page: p, label, icon: Icon }) => (
            <button key={p} className={page === p ? "tab active" : "tab"} onClick={() => setPage(p)}
                    aria-current={page === p ? "page" : undefined} aria-label={label} title={label}>
              <Icon size={16} aria-hidden="true" /> <span>{label}</span>
            </button>
          ))}
        </nav>
        <div className="topbar-right">
          {profile && (
            <span className="pill blue" title="Genie follows this on every order">
              {profile.city} · {DIET_LABEL[profile.diet] ?? profile.diet}
              {profile.allergens.length > 0 && ` · no ${profile.allergens.join(", ").replaceAll("_", " ")}`}
            </span>
          )}
          <button className="icon-only" onClick={() => setGuideOpen(true)} aria-label="How Twiggy Genie works"
                  title="How it works">
            <CircleHelp size={20} />
          </button>
          <span className="avatar" title={profile?.name || "You"}>{initial}</span>
          <button className="icon-only" onClick={signOut} aria-label="Sign out" title="Sign out">
            <LogOut size={18} />
          </button>
        </div>
      </header>

      <main className="content">
        {!profile && <div className="loading-page"><span className="spinner" /> Loading your profile…</div>}
        {profile && page === "chat" && (
          <ChatPage profile={profile} pendingMessage={pendingMessage} onPendingSent={() => setPendingMessage(null)} />
        )}
        {profile && page === "orders" && <OrdersPage onOrderAgain={orderAgain} />}
        {profile && page === "profile" && <ProfilePage profile={profile} onSaved={setProfile} />}
        {profile && page === "tokens" && <TokensPage />}
      </main>

      {guideOpen && profile && <GuideTour name={profile.name} onClose={() => setGuideOpen(false)} />}
    </div>
  );
}
