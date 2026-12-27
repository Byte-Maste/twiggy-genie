// Voice: speech in (the browser's speech recognition) and speech out (speechSynthesis).
// Everything runs in the browser; nothing extra on the server. Indian English ("en-IN") copes best with
// Indian dish names and Hinglish.
// Speech recognition works in Chrome, Edge and Safari. Chrome sends the audio to Google's speech service, so it
// needs the internet; Brave (and some locked-down browsers) block that service and fail with a "network" error.
// Firefox has no speech recognition at all. Speech needs a secure page: https, or http://localhost.

// The few parts of the Web Speech API we use (TypeScript's DOM types don't include it yet).
interface RecognitionResultEvent {
  resultIndex: number;
  results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }>;
}
interface Recognition {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onresult: ((event: RecognitionResultEvent) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
}
type RecognitionConstructor = new () => Recognition;

const VOICE_LANG = "en-IN";

// What each recognition error means, in plain words (shown in the chat).
const LISTEN_ERRORS: Record<string, string> = {
  "not-allowed": "Microphone access is blocked. Click the lock icon in the address bar, allow the microphone, then try again.",
  "service-not-allowed": "This browser doesn't allow speech recognition here. Try Chrome or Edge, or type instead.",
  "audio-capture": "No microphone was found. Plug one in (or check your sound settings) and try again.",
  "network": "This browser can't reach its speech service (Brave and some privacy settings block it). Try Chrome, or type instead.",
  "no-speech": "I didn't hear anything. Tap the mic and start speaking straight away.",
  "language-not-supported": "This browser can't recognise Indian English. Try Chrome, or type instead.",
  "insecure": "The microphone only works on a secure page (https, or http://localhost).",
};

// A friendly message for a recognition error code.
export function listenErrorMessage(code: string): string {
  return LISTEN_ERRORS[code] ?? `Voice input stopped (${code}). Try again, or type instead.`;
}

// The browser's speech recognition class, if it has one (Chrome and Edge call it webkitSpeechRecognition).
function recognitionClass(): RecognitionConstructor | null {
  const w = window as unknown as { SpeechRecognition?: RecognitionConstructor; webkitSpeechRecognition?: RecognitionConstructor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function canListen(): boolean {
  return recognitionClass() !== null;
}

export function canSpeak(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window;
}

// Listen until the user stops talking, then return what they said. `onPartial` gets the words so far
// (to show them in the message box while the user speaks). `stop` ends listening early.
export function listenOnce(onPartial?: (text: string) => void): { result: Promise<string>; stop: () => void } {
  const Class = recognitionClass();
  if (!Class) return { result: Promise.reject(new Error("service-not-allowed")), stop: () => {} };
  if (!window.isSecureContext) return { result: Promise.reject(new Error("insecure")), stop: () => {} };

  const recognition = new Class();
  recognition.lang = VOICE_LANG;
  recognition.interimResults = true;
  recognition.continuous = false;
  recognition.maxAlternatives = 1;

  const result = new Promise<string>((resolve, reject) => {
    let heard = "";
    let failed = false;
    recognition.onresult = (event) => {
      heard = Array.from(event.results).map((r) => r[0].transcript).join(" ").replace(/\s+/g, " ").trim();
      onPartial?.(heard);
    };
    recognition.onerror = (event) => {
      if (event.error === "aborted") return;  // we stopped it ourselves
      failed = true;
      console.warn("speech recognition error:", event.error);
      reject(new Error(event.error));
    };
    recognition.onend = () => {
      if (!failed) resolve(heard);
    };
  });
  try {
    recognition.start();
  } catch {
    return { result: Promise.reject(new Error("busy")), stop: () => {} };
  }
  return { result, stop: () => recognition.stop() };
}

// Make a reply sound natural: "₹272" -> "272 rupees", and drop markdown stars.
export function speakable(text: string): string {
  return text
    .replace(/₹\s?(\d[\d,]*)/g, "$1 rupees")
    .replace(/\*+/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

// The best installed voice: Indian English, then any English, else the browser's default.
function pickVoice(): SpeechSynthesisVoice | null {
  const voices = window.speechSynthesis.getVoices();
  return voices.find((v) => v.lang.replace("_", "-") === VOICE_LANG)
      ?? voices.find((v) => v.lang.toLowerCase().startsWith("en"))
      ?? null;
}

// Keep a reference to the utterance being read: Chrome can drop one that has no other reference.
let current: SpeechSynthesisUtterance | null = null;

// Read a reply aloud (stopping anything still being read).
export function speak(text: string): void {
  if (!canSpeak() || !text) return;
  const synth = window.speechSynthesis;
  const utterance = new SpeechSynthesisUtterance(speakable(text));
  const voice = pickVoice();
  utterance.lang = voice?.lang ?? VOICE_LANG;
  if (voice) utterance.voice = voice;
  utterance.onerror = (event) => console.warn("speech synthesis error:", event.error);
  current = utterance;
  // Chrome often drops a speak() that comes right after cancel(), so wait a moment after cancelling.
  if (synth.speaking || synth.pending) {
    synth.cancel();
    setTimeout(() => { if (current === utterance) synth.speak(utterance); }, 120);
  } else {
    synth.speak(utterance);
  }
  if (synth.paused) synth.resume();  // Chrome can get stuck "paused"
}

export function stopSpeaking(): void {
  current = null;
  if (canSpeak()) window.speechSynthesis.cancel();
}

// Load the voice list early (Chrome fills it in asynchronously), and say a short "Voice replies on"
// while the user's click still counts, so the browser lets this page speak later replies.
export function primeSpeech(): void {
  if (!canSpeak()) return;
  window.speechSynthesis.getVoices();
  speak("Voice replies on");
}
