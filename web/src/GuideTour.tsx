// Guide tour: a short welcome guide for new users (five steps), shown once after the first sign-in.
// The "?" button in the top bar opens it again. "Seen" is remembered in this browser only.

import { useEffect, useRef, useState } from "react";
import { BadgeCheck, Bike, KeyRound, MessageSquareText, ShieldCheck, Sparkles, X, type LucideIcon } from "lucide-react";

const SEEN_KEY = "twiggy_guide_seen_v1";

interface GuideStep {
  icon: LucideIcon;
  title: string;
  text: string;
  tips: string[];
}

const STEPS: GuideStep[] = [
  {
    icon: Sparkles, title: "Meet Genie",
    text: "Genie is your food-ordering assistant. Chat with it like you'd text a friend who knows every menu in town.",
    tips: ["Your cart and orders stay on the right and update live.", "Tap an idea or your usual dish to start fast."],
  },
  {
    icon: MessageSquareText, title: "Say what you want",
    text: "Mention a dish, a budget, a time or a mood. English or Hinglish both work, and the mic lets you speak.",
    tips: ["\"Something spicy under ₹300 in 30 minutes\"", "\"Kuch meetha chahiye 200 ke andar\"",
           "\"Make it two\" or \"swap it for something less spicy\""],
  },
  {
    icon: ShieldCheck, title: "Safe for you, always",
    text: "Your diet and allergies come from your profile. Dishes that break them are refused in code, even if you insist.",
    tips: ["Closed or far-away restaurants are never used.", "Change your diet or allergies on the Profile page."],
  },
  {
    icon: BadgeCheck, title: "Nothing is ordered until you say yes",
    text: "Genie shows a preview with items, total and delivery time. Only your \"yes\" (or the button) places the order.",
    tips: ["Orders above ₹2,000 need a second yes.", "Change your mind? Tap \"Change something\"."],
  },
  {
    icon: Bike, title: "Track, cancel, reorder",
    text: "Watch the order move from placed to delivered. Cancel before the kitchen starts. Next time, just say \"my usual\".",
    tips: ["Ask \"where is my order?\" any time."],
  },
];

const MCP_TIP = { icon: KeyRound, text: "Power users: the MCP tokens tab lets Claude or Cursor order through Twiggy too." };

// Has this browser already seen the guide? Storage can be blocked, so never throw.
export function guideSeen(): boolean {
  try {
    return localStorage.getItem(SEEN_KEY) === "1";
  } catch {
    return true;  // can't remember it: don't show it on every visit
  }
}

function markGuideSeen(): void {
  try {
    localStorage.setItem(SEEN_KEY, "1");
  } catch {
    // fine: it may show again next time
  }
}

export function GuideTour({ name, onClose }: { name: string; onClose: () => void }) {
  const [index, setIndex] = useState(0);
  const dialog = useRef<HTMLDivElement>(null);
  const step = STEPS[index];
  const last = index === STEPS.length - 1;
  const Icon = step.icon;

  // Close and remember.
  function close() {
    markGuideSeen();
    onClose();
  }

  // Keyboard: Esc closes, arrows move between steps. Focus the dialog when it opens.
  useEffect(() => {
    dialog.current?.focus();
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") close();
      if (event.key === "ArrowRight") setIndex((i) => Math.min(i + 1, STEPS.length - 1));
      if (event.key === "ArrowLeft") setIndex((i) => Math.max(i - 1, 0));
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="overlay" onClick={close}>
      <div className="guide" role="dialog" aria-modal="true" aria-labelledby="guide-title" tabIndex={-1} ref={dialog}
           onClick={(e) => e.stopPropagation()}>
        <button className="icon-only guide-close" onClick={close} aria-label="Close the guide"><X size={18} /></button>
        <div className="guide-icon"><Icon size={26} aria-hidden="true" /></div>
        <p className="guide-count">Step {index + 1} of {STEPS.length}</p>
        <h2 id="guide-title">{index === 0 && name ? `Hi ${name.split(" ")[0]}, meet Genie` : step.title}</h2>
        <p className="guide-text">{step.text}</p>
        <ul className="guide-tips">{step.tips.map((t) => <li key={t}>{t}</li>)}</ul>
        {last && (
          <p className="guide-extra"><MCP_TIP.icon size={15} aria-hidden="true" /> {MCP_TIP.text}</p>
        )}
        <div className="guide-dots" aria-hidden="true">
          {STEPS.map((s, i) => <button key={s.title} className={i === index ? "dot on" : "dot"} onClick={() => setIndex(i)} tabIndex={-1} />)}
        </div>
        <div className="guide-actions">
          {index > 0 ? <button className="secondary" onClick={() => setIndex(index - 1)}>Back</button>
                     : <button className="link" onClick={close}>Skip the tour</button>}
          <button className="primary" onClick={() => (last ? close() : setIndex(index + 1))} autoFocus>
            {last ? "Start ordering" : "Next"}
          </button>
        </div>
      </div>
    </div>
  );
}
