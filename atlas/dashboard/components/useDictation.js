"use client";
// components/useDictation.js: speak a question instead of typing it (Phase 8 decision 9). The
// browser's Web Speech API turns speech into text in the question box; nothing is sent until you
// read it and press Ask, so the Assistant only ever receives text. Dictation only: Atlas doesn't
// speak back.
//
// Where the audio goes is the BROWSER's choice: MDN says some browsers use a server-based
// recognition service (the vendor's), others recognize on the device. The dashboard README says so.
// Where the browser has no speech recognition at all, the mic button isn't shown.
//
// States: unsupported | idle | listening | error.

import { useCallback, useEffect, useRef, useState } from "react";

const LANG = "en-US";

const ERRORS = {
  "not-allowed": "Microphone access was blocked. Allow it for this site in the browser, then try again.",
  "service-not-allowed": "This browser's speech recognition isn't available here.",
  "audio-capture": "No microphone was found.",
  "no-speech": "No speech was heard. Try again.",
  "language-not-supported": "This browser can't transcribe English.",
  network: "Speech recognition needs the network in this browser, and it couldn't reach it.",
};

// The browser's speech recognition (standard or webkit-prefixed), or null.
export function speechRecognition(win = typeof window === "undefined" ? undefined : window) {
  return win?.SpeechRecognition || win?.webkitSpeechRecognition || null;
}

export default function useDictation(onText) {
  const [state, setState] = useState("idle");
  const [message, setMessage] = useState(null);
  const recognition = useRef(null);

  useEffect(() => {
    if (!speechRecognition()) setState("unsupported");
    return () => recognition.current?.abort();
  }, []);

  const start = useCallback(() => {
    const Recognition = speechRecognition();
    if (!Recognition) return setState("unsupported");
    setMessage(null);
    try {
      const r = new Recognition();
      r.lang = LANG;
      r.interimResults = true; // words appear while you speak
      r.continuous = false; // one question, then it stops by itself
      r.onresult = (event) => {
        const text = Array.from(event.results)
          .map((result) => result[0]?.transcript || "")
          .join("");
        onText(text.trim());
      };
      r.onerror = (event) => {
        if (event.error === "aborted") return;
        setState("error");
        setMessage(ERRORS[event.error] || "Dictation stopped. Try again.");
      };
      r.onend = () => setState((s) => (s === "listening" ? "idle" : s));
      recognition.current = r;
      r.start();
      setState("listening");
    } catch {
      setState("error");
      setMessage("Dictation couldn't start in this browser.");
    }
  }, [onText]);

  const stop = useCallback(() => {
    recognition.current?.stop(); // returns what was heard so far
  }, []);

  return { state, message, start, stop };
}
