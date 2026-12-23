// Speech in and out with what the browser already has. No keys and no server of ours.
type Recognition = {
  lang: string; interimResults: boolean; start(): void; abort(): void; stop(): void;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onerror: ((e: { error: string }) => void) | null; onend: (() => void) | null;
};

const recognizer = (): (new () => Recognition) | undefined => {
  const w = globalThis as unknown as Record<string, new () => Recognition>;
  return w.SpeechRecognition ?? w.webkitSpeechRecognition;
};
export const canListen = () => Boolean(recognizer());
export const canSpeak = () => "speechSynthesis" in globalThis;

const PROBLEMS: Record<string, string> = {
  "not-allowed": "Allow the microphone for this site to talk to Genie.",
  "service-not-allowed": "This browser does not allow speech input here. Please type instead.",
  "audio-capture": "No microphone was found.",
  "no-speech": "I did not hear anything. Tap the microphone and try again.",
  network: "The browser's speech service could not be reached. Please type instead.",
};

/** Listen to one sentence. Returns a function that stops listening and keeps what was heard. */
export function listen(lang: string, on: { heard: (text: string) => void; end: (text: string) => void; problem: (message: string) => void }) {
  const recognition = new (recognizer()!)();
  let text = "";
  recognition.lang = lang;
  recognition.interimResults = true;
  recognition.onresult = (e) => { text = Array.from(e.results, (r) => r[0].transcript).join(""); on.heard(text); };
  recognition.onerror = (e) => { if (e.error !== "aborted") on.problem(PROBLEMS[e.error] ?? "Speech input failed. Please type instead."); };
  recognition.onend = () => on.end(text.trim());
  recognition.start();
  return () => recognition.stop();
}

/** Text as it should be read out: "₹1,200" is spoken as rupees and "2 × Dosa" as "2 Dosa". */
export function spoken(text: string): string {
  const hindi = /[\u0900-\u097f]/.test(text);
  return text.replace(/₹\s?([\d,]*\d)/g, (_, n: string) => `${n.replaceAll(",", "")} ${hindi ? "रुपये" : "rupees"}`)
    .replace(/\s×\s/g, " ").replace(/\n+/g, ". ").replace(/([.!?।:])\. /g, "$1 ").trim();
}

export const quiet = () => { if (canSpeak()) speechSynthesis.cancel(); };

/** Phones only speak after a tap, so call this from the tap that turns speech on. */
export const unlock = () => { if (canSpeak()) speechSynthesis.speak(new SpeechSynthesisUtterance("")); };

export function speak(text: string) {
  if (!canSpeak() || !text) return;
  quiet();
  const lang = /[\u0900-\u097f]/.test(text) ? "hi-IN" : "en-IN";
  // One sentence at a time: Chrome cuts off long utterances.
  for (const sentence of spoken(text).split(/(?<=[.!?।])\s+/)) {
    const words = new SpeechSynthesisUtterance(sentence);
    words.lang = lang;
    const voices = speechSynthesis.getVoices();
    words.voice = voices.find((v) => v.lang.replace("_", "-") === lang) ?? voices.find((v) => v.lang.startsWith(lang.slice(0, 2))) ?? null;
    speechSynthesis.speak(words);
  }
}
