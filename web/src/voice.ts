// Voice: speech in (the browser's speech recognition) and speech out (speechSynthesis).
// Everything runs in the browser; nothing extra on the server. Indian English ("en-IN") copes best with
// Indian dish names and Hinglish. Browsers without speech recognition (e.g. Firefox) simply hide the mic.

// The few parts of the Web Speech API we use (TypeScript's DOM types don't include it yet).
interface RecognitionResultEvent {
  results: ArrayLike<ArrayLike<{ transcript: string }>>;
}
interface Recognition {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((event: RecognitionResultEvent) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
}
type RecognitionConstructor = new () => Recognition;

const VOICE_LANG = "en-IN";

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

// Listen until the user stops talking, then return what they said. `stop` ends listening early.
export function listenOnce(): { result: Promise<string>; stop: () => void } {
  const Class = recognitionClass();
  if (!Class) return { result: Promise.reject(new Error("Speech recognition is not supported here")), stop: () => {} };

  const recognition = new Class();
  recognition.lang = VOICE_LANG;
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;

  const result = new Promise<string>((resolve, reject) => {
    let heard = "";
    recognition.onresult = (event) => {
      heard = Array.from(event.results).map((r) => r[0].transcript).join(" ").trim();
    };
    recognition.onerror = (event) => reject(new Error(event.error));
    recognition.onend = () => resolve(heard);
  });
  recognition.start();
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

// Read a reply aloud (stopping anything still being read).
export function speak(text: string): void {
  if (!canSpeak() || !text) return;
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(speakable(text));
  utterance.lang = VOICE_LANG;
  window.speechSynthesis.speak(utterance);
}

export function stopSpeaking(): void {
  if (canSpeak()) window.speechSynthesis.cancel();
}
