// app/chat/page.jsx: the general chat: questions about any stored investigation of this
// environment, or about ShopLite's runbooks. About one incident, use the chat on its page.

import ChatBox from "../../components/ChatBox";
import { requireUser } from "../../lib/session";

export const metadata = { title: "Ask Atlas" };

export default async function ChatPage() {
  await requireUser();
  return (
    <>
      <h1>Ask Atlas</h1>
      <p className="muted">
        Ask about past investigations (by number, e.g. "what did investigation 3 find?") or about ShopLite's
        runbooks. Each answer costs at most $0.10, each conversation $0.50.
      </p>
      <ChatBox />
    </>
  );
}
