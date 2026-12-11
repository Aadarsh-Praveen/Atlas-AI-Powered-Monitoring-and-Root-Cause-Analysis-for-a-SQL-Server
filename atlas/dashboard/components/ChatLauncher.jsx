"use client";
// components/ChatLauncher.jsx: the round chat button (Atlas's mark) at the bottom right of every page. It opens
// a panel with the Assistant (the general chat: any stored investigation, the runbooks). It closes
// with the ✕ or Esc, and gives focus back to the button. Not shown on /chat, which is the chat.
//
// The panel stays mounted while closed, so a conversation survives closing and reopening it
// (until the page is reloaded).

import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import ChatBox from "./ChatBox";
import { AtlasMark, CloseIcon } from "./Icons";

export default function ChatLauncher() {
  const pathname = usePathname() || "/";
  const [open, setOpen] = useState(false);
  const [used, setUsed] = useState(false);
  const button = useRef(null);
  const panel = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    panel.current?.querySelector("textarea")?.focus();
    function onKey(event) {
      if (event.key === "Escape") close();
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  function close() {
    setOpen(false);
    button.current?.focus();
  }

  if (pathname.startsWith("/chat")) return null;

  return (
    <>
      {used && (
        <div
          ref={panel}
          className="chat-panel"
          role="dialog"
          aria-label="Ask Atlas"
          aria-modal="false"
          hidden={!open}
        >
          <button className="chat-close" type="button" onClick={close} aria-label="Close the chat">
            <CloseIcon size={20} />
          </button>
          <ChatBox />
        </div>
      )}
      <button
        ref={button}
        className="chat-launcher"
        type="button"
        aria-label={open ? "Close Ask Atlas" : "Ask Atlas"}
        aria-expanded={open}
        onClick={() => {
          setUsed(true);
          if (open) close();
          else setOpen(true);
        }}
      >
        {open ? <CloseIcon size={26} /> : <AtlasMark size={30} light />}
      </button>
    </>
  );
}
