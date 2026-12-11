// The client components: the decision panel (a note when required; the person's choice goes to
// the action; errors shown) and the chat box (answers as text with citations, the Assistant's
// own message when there's no answer, errors, starting over). Stand-ins for the server action,
// the router and fetch.

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import AskPanel from "../components/AskPanel";
import ChatBox from "../components/ChatBox";
import ChatLauncher from "../components/ChatLauncher";
import DecisionPanel from "../components/DecisionPanel";

// vi.mock runs before the imports, so the stand-in it uses must be created with vi.hoisted.
const { refresh, nav } = vi.hoisted(() => ({ refresh: vi.fn(), nav: { pathname: "/" } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh, replace: vi.fn() }), usePathname: () => nav.pathname }));

afterEach(() => {
  cleanup();
  refresh.mockClear();
});

describe("DecisionPanel", () => {
  it("needs a note to reject, then sends the decision and refreshes", async () => {
    const action = vi.fn(async () => ({ ok: true }));
    render(<DecisionPanel incidentId={4} investigationId={3} action={action} />);
    const submit = screen.getByRole("button", { name: "Record decision" });
    expect(submit.disabled).toBe(true);                       // nothing chosen yet

    fireEvent.click(screen.getByLabelText("Reject fix"));
    expect(submit.disabled).toBe(true);                       // a rejection needs a reason
    expect(screen.getByText("Reject fix needs a note.")).toBeTruthy();

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "wrong index" } });
    expect(submit.disabled).toBe(false);
    fireEvent.click(submit);
    await waitFor(() => expect(screen.getByText("Recorded.")).toBeTruthy());
    expect(action).toHaveBeenCalledWith({ incidentId: 4, investigationId: 3, decision: "reject_fix", note: "wrong index" });
    expect(refresh).toHaveBeenCalled();
  });

  it("approving needs no note; an error is shown, nothing refreshed", async () => {
    const action = vi.fn(async () => ({ ok: false, error: "atlas-api is unreachable." }));
    render(<DecisionPanel incidentId={4} investigationId={null} action={action} />);
    fireEvent.click(screen.getByLabelText("Approve fix"));
    fireEvent.click(screen.getByRole("button", { name: "Record decision" }));
    await waitFor(() => expect(screen.getByText("atlas-api is unreachable.")).toBeTruthy());
    expect(refresh).not.toHaveBeenCalled();
  });
});

function chatReply(turn, extra = {}) {
  return { ok: true, status: 200, json: async () => ({ conversation_id: 5, turn, spent_usd: 0.012, max_cost_usd: 0.5, ...extra }) };
}

describe("ChatBox", () => {
  it("sends the question and shows the answer as text, with a link to a step on this page", async () => {
    const fetchImpl = vi.fn(async () =>
      chatReply({ seq: 1, question: "Who blocked?", status: "answered", cost_usd: 0.012, duration_ms: 8000, tool_calls: 2,
        answer: { answer: "<b>Session 67</b> held the locks.", unknowns: [],
          citations: [{ kind: "step", ref: "3/7" }, { kind: "knowledge", ref: "runbooks/shoplite-production.md" }] } }),
    );
    render(<ChatBox incidentId={4} investigationId={3} fetchImpl={fetchImpl} />);
    fireEvent.change(screen.getByPlaceholderText(/auditor/), { target: { value: "Who blocked?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));

    await waitFor(() => expect(screen.getByText("<b>Session 67</b> held the locks.")).toBeTruthy()); // text, not HTML
    expect(screen.getByRole("link", { name: "step 7" }).getAttribute("href")).toBe("?tab=steps#step-7");
    expect(screen.getByText("knowledge: runbooks/shoplite-production.md")).toBeTruthy();
    const body = JSON.parse(fetchImpl.mock.calls[0][1].body);
    expect(body).toEqual({ message: "Who blocked?", conversationId: null, incidentId: 4 });
    expect(screen.getByText(/This conversation: \$0.012 of \$0.50/)).toBeTruthy();
  });

  it("continues the conversation, and shows the Assistant's message when there's no answer", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(chatReply({ seq: 1, question: "q1", status: "answered", answer: { answer: "a1", citations: [] } }))
      .mockResolvedValueOnce(chatReply({ seq: 2, question: "q2", status: "timeout", answer: null,
        message: "The Assistant ran out of time (90 s) before answering." }));
    render(<ChatBox fetchImpl={fetchImpl} />);
    const box = screen.getByPlaceholderText(/auditor/);
    fireEvent.change(box, { target: { value: "q1" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(screen.getByText("a1")).toBeTruthy());
    fireEvent.change(box, { target: { value: "q2" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(screen.getByText(/ran out of time/)).toBeTruthy());
    expect(JSON.parse(fetchImpl.mock.calls[1][1].body).conversationId).toBe(5);
  });

  it("shows the dashboard's error (e.g. a spent conversation) and can start over", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(chatReply({ seq: 1, question: "q", status: "answered", answer: { answer: "a", citations: [] } }))
      .mockResolvedValueOnce({ ok: false, status: 409, json: async () => ({ error: "this conversation has spent its $0.50" }) });
    render(<ChatBox fetchImpl={fetchImpl} />);
    const box = screen.getByPlaceholderText(/auditor/);
    fireEvent.change(box, { target: { value: "q" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(screen.getByText("a")).toBeTruthy());
    fireEvent.change(box, { target: { value: "again" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/spent its \$0.50/));
    fireEvent.click(screen.getByRole("button", { name: "New conversation" }));
    expect(screen.queryByText("a")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});


describe("ChatLauncher", () => {
  it("opens the Assistant at the bottom right, and closes with the button or Esc", () => {
    nav.pathname = "/incidents/3";
    render(<ChatLauncher />);
    const launcher = screen.getByRole("button", { name: "Ask Atlas" });
    expect(screen.queryByRole("dialog")).toBeNull();               // nothing loaded until first used

    fireEvent.click(launcher);
    expect(screen.getByRole("dialog", { name: "Ask Atlas" })).toBeTruthy();
    expect(launcher.getAttribute("aria-expanded")).toBe("true");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();               // hidden (kept, with its conversation)
    expect(document.activeElement).toBe(launcher);

    fireEvent.click(launcher);
    fireEvent.click(screen.getByRole("button", { name: "Close the chat" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("isn't shown on the chat page itself", () => {
    nav.pathname = "/chat";
    render(<ChatLauncher />);
    expect(screen.queryByRole("button", { name: "Ask Atlas" })).toBeNull();
    nav.pathname = "/";
  });
});

describe("dictation (the browser's Web Speech API)", () => {
  const made = [];
  class FakeRecognition {
    constructor() {
      made.push(this);
    }
    start() {
      this.started = true;
    }
    stop() {
      this.onend?.();
    }
    abort() {}
  }

  afterEach(() => {
    delete window.SpeechRecognition;
    delete window.webkitSpeechRecognition;
    made.length = 0;
  });

  it("isn't shown where the browser has no speech recognition", () => {
    render(<ChatBox fetchImpl={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Dictate your question" })).toBeNull();
    expect(screen.getByRole("button", { name: "Ask" })).toBeTruthy();
  });

  it("puts the words in the question box (prefixed API too) and sends nothing by itself", async () => {
    window.webkitSpeechRecognition = FakeRecognition;
    const fetchImpl = vi.fn();
    render(<ChatBox fetchImpl={fetchImpl} />);
    const box = screen.getByPlaceholderText(/auditor/);
    fireEvent.change(box, { target: { value: "Incident 3:" } });
    fireEvent.click(screen.getByRole("button", { name: "Dictate your question" }));
    await waitFor(() => expect(made).toHaveLength(1));
    expect([made[0].lang, made[0].started]).toEqual(["en-US", true]);
    expect(screen.getByRole("button", { name: "Stop dictation" }).getAttribute("aria-pressed")).toBe("true");

    made[0].onresult({ results: [[{ transcript: "why did the" }], [{ transcript: " fix fail" }]] });
    await waitFor(() => expect(box.value).toBe("Incident 3: why did the fix fail"));
    fireEvent.click(screen.getByRole("button", { name: "Stop dictation" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Dictate your question" })).toBeTruthy());
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("explains a blocked microphone", async () => {
    window.SpeechRecognition = FakeRecognition;
    render(<ChatBox fetchImpl={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Dictate your question" }));
    await waitFor(() => expect(made).toHaveLength(1));
    made[0].onerror({ error: "not-allowed" });
    await waitFor(() => expect(screen.getByText(/Microphone access was blocked/)).toBeTruthy());
  });
});

describe("ChatBox suggestions", () => {
  it("fill the box when clicked, send nothing, and go away after the first question", async () => {
    const fetchImpl = vi.fn(async () => chatReply({ seq: 1, question: "q", status: "answered", answer: { answer: "a", citations: [] } }));
    render(<ChatBox fetchImpl={fetchImpl} suggestions={["What caused this incident?"]} />);
    fireEvent.click(screen.getByRole("button", { name: "What caused this incident?" }));
    expect(screen.getByPlaceholderText(/auditor/).value).toBe("What caused this incident?");
    expect(fetchImpl).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(screen.getByText("a")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "What caused this incident?" })).toBeNull();
  });
});

describe("AskPanel (the incident's Ask Atlas tab)", () => {
  const TURN = {
    seq: 1, question: "What caused this incident?", status: "answered", cost_usd: 0.055, duration_ms: 12000, tool_calls: 3,
    answer: {
      answer: "Session 67 left an inventory transaction open.\n\nIts locks blocked cart and product reads.",
      citations: [{ kind: "step", ref: "3/4", note: "head blocker" }, { kind: "knowledge", ref: "runbooks/shoplite-production.md" },
                  { kind: "step", ref: "9/2" }],
      unknowns: ["Whether checkout writes were blocked"],
    },
  };
  const okFetch = () => vi.fn(async () => chatReply(TURN));

  it("shows the answer in the report layout, with its sources and the stored fix", async () => {
    const fetchImpl = okFetch();
    render(<AskPanel incidentId={1} investigationId={3} fetchImpl={fetchImpl}
                     stepsIndex={{ 4: { tool: "blocking_chains", agent: "database_specialist", kind: "tool_call" } }}
                     fix={{ action: "Ask the owner of session 67 to commit or roll back." }}
                     snapshotTime="2026-12-10T01:02:00Z" suggestions={["What caused this incident?"]} />);
    expect(screen.getByText("The sources of the latest answer appear here.")).toBeTruthy();
    expect(screen.getByText(/As of 2026-12-10 01:02 UTC/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "What caused this incident?" }));
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "What caused this incident?" })).toBeTruthy());

    expect(screen.getByText("Session 67 left an inventory transaction open.").closest(".lead")).toBeTruthy();
    expect(screen.getByText("Its locks blocked cart and product reads.").closest(".lead")).toBeNull();
    expect(screen.getByText("Ask the owner of session 67 to commit or roll back.")).toBeTruthy();
    expect(screen.getByText("Whether checkout writes were blocked")).toBeTruthy();
    expect(screen.getByText("Answer cost $0.055 · 12 seconds · 3 lookups")).toBeTruthy();

    // sources: a step on this page links to its row; another investigation's step and a file don't link
    expect(screen.getByText("blocking_chains")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Step 4/ }).getAttribute("href")).toBe("?tab=steps#step-4");
    expect(screen.getByText("runbooks/shoplite-production.md")).toBeTruthy();
    expect(screen.getByText("Step 2 of investigation 9")).toBeTruthy();
    expect(screen.getByText("Ask a follow-up")).toBeTruthy();
  });

  it("shows the Assistant's own message when there's no answer, and no fix box", async () => {
    const fetchImpl = vi.fn(async () => chatReply({ seq: 1, question: "Why?", status: "timeout", answer: null, cost_usd: 0,
      duration_ms: 90000, tool_calls: 0, message: "The Assistant ran out of time (90 s) before answering." }));
    render(<AskPanel incidentId={1} investigationId={3} fetchImpl={fetchImpl} fix={{ action: "Do the thing." }} />);
    fireEvent.change(screen.getByPlaceholderText(/evidence supports/), { target: { value: "Why?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(screen.getByText(/ran out of time/)).toBeTruthy());
    expect(screen.getByText("No answer")).toBeTruthy();
    expect(screen.queryByText("Do the thing.")).toBeNull();
  });
});
