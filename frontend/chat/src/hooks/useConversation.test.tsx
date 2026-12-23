import { describe, expect, it, vi } from "vitest";
import { render, screen, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import DOMPurify from "dompurify";
import { storeThreadId } from "./useConversation";

// Re-importing the hook module per test resets its module state; the hook's
// state lives in React, so render a probe component that exposes it.
const renderHookProbe = async () => {
  let latest: unknown;
  vi.resetModules();
  const { useConversation } = await import("./useConversation");
  function Probe() {
    const state = useConversation();
    latest = state;
    return <div />;
  }
  render(<Probe />);
  return () => latest as ReturnType<typeof import("./useConversation").useConversation>;
};

const fetchEvents = (body: object[]) => {
  const stream = new ReadableStream({
    start(controller) {
      for (const event of body) {
        controller.enqueue(
          new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`),
        );
      }
      controller.close();
    },
  });
  return {
    ok: true,
    status: 200,
    body: stream,
  } as unknown as Response;
};

function stubToken() {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      if (url === "/accounts/token/") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ access: "tok", expires_in: 900 }),
        } as unknown as Response);
      }
      return Promise.resolve(streamResponse());
    }),
  );
}

function streamResponse(): Response {
  return {
    ok: true,
    status: 200,
    body: new ReadableStream({
      start(controller) {
        controller.close();
      },
    }),
  } as unknown as Response;
}

// Renders every streamed turn event, recording the wire body of each POST.
function stubStreaming(payloads: object[][], postedBodies: unknown[] = []) {
  let index = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      if (url === "/accounts/token/") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ access: "tok", expires_in: 900 }),
        } as unknown as Response);
      }
      if (init?.body) postedBodies.push(JSON.parse(init.body as string));
      const events = payloads[Math.min(index, payloads.length - 1)];
      index += 1;
      const stream = new ReadableStream({
        start(controller) {
          for (const event of events) {
            controller.enqueue(
              new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`),
            );
          }
          controller.close();
        },
      });
      return Promise.resolve({ ok: true, status: 200, body: stream } as unknown as Response);
    }),
  );
}

describe("streaming token display", () => {
  it("accumulates streamed tokens into one bubble that result replaces with the full output", async () => {
    stubStreaming([
      [
        { type: "token", content: "First half. " },
        { type: "token", content: "Second half." },
        { type: "result", output: "Full answer text.", truncated: false },
      ],
    ]);
    const getLatest = await renderHookProbe();
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("What changed?");
    });
    const { messages } = getLatest() as {
      messages: { role: string; text: string }[];
    };
    const assistants = messages.filter((message) => message.role === "assistant");
    // One streamed bubble, not one per chunk, and no duplicated full text.
    expect(assistants).toHaveLength(1);
    expect(assistants[0]!.text).toBe("Full answer text.");
  });
});

describe("turn boundaries", () => {
  it("an error frame after tokens drops the streaming draft and its status copy is friendly", async () => {
    // Arrange
    stubStreaming([
      [
        { type: "token", content: "Partial" },
        { type: "error", status: 503, message: "raw server text" },
      ],
      [
        { type: "token", content: "Fresh." },
        { type: "result", output: "Fresh.", truncated: false },
      ],
    ]);
    const getLatest = await renderHookProbe();
    // Act
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("one");
    });
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("two");
    });
    // Assert
    const { messages } = getLatest() as {
      messages: { role: string; text: string }[];
    };
    const errors = messages.filter((message) => message.role === "error");
    const assistants = messages.filter((message) => message.role === "assistant");
    // Known statuses get the translated copy, not the raw message. A 503 comes
    // from the news search or the code sandbox, so the copy names neither.
    expect(errors).toHaveLength(1);
    expect(errors[0]!.text).toBe(
      "A research service is temporarily unavailable. Please try again in a few minutes.",
    );
    // The interrupted turn's partial answer is gone and the next turn's
    // answer is its own bubble in the right place.
    expect(assistants).toHaveLength(1);
    expect(assistants[0]!.text).toBe("Fresh.");
  });

  it("a dropped connection leaves the flag cleared so the retry starts a fresh bubble", async () => {
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url === "/accounts/token/") {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ access: "tok", expires_in: 900 }),
          } as unknown as Response);
        }
        calls += 1;
        if (calls === 1) {
          return Promise.resolve({
            ok: true,
            status: 200,
            body: new ReadableStream({
              start(controller) {
                controller.enqueue(
                  new TextEncoder().encode(
                    `data: ${JSON.stringify({ type: "token", content: "Partial" })}\n\n`,
                  ),
                );
                controller.error(new Error("dropped"));
              },
            }),
          } as unknown as Response);
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          body: new ReadableStream({
            start(controller) {
              controller.enqueue(
                new TextEncoder().encode(
                  `data: ${JSON.stringify({ type: "token", content: "Fresh." })}\n\ndata: ${JSON.stringify({ type: "result", output: "Fresh.", truncated: false })}\n\n`,
                ),
              );
              controller.close();
            },
          }),
        } as unknown as Response);
      }),
    );
    const getLatest = await renderHookProbe();
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("one");
    });
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("retry");
    });
    const { messages } = getLatest() as {
      messages: { role: string; text: string }[];
    };
    const errors = messages.filter((message) => message.role === "error");
    const assistants = messages.filter((message) => message.role === "assistant");
    expect(errors).toHaveLength(1);
    expect(errors[0]!.text).toContain("Connection error");
    expect(assistants).toHaveLength(1);
    expect(assistants[0]!.text).toBe("Fresh.");
  });

  it("progress lists the running turn's steps", async () => {
    const frame = (event: object) =>
      new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`);
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url === "/accounts/token/") {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({ access: "tok", expires_in: 900 }),
          } as unknown as Response);
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          // Stays open after the progress frame: the turn is still running.
          body: new ReadableStream<Uint8Array>({
            start(controller) {
              stream = controller;
              controller.enqueue(frame({ type: "progress", node: "a", label: "Step" }));
            },
          }),
        } as unknown as Response);
      }),
    );
    const getLatest = await renderHookProbe();
    let turn!: Promise<void>;
    act(() => {
      turn = getLatest().send("one");
    });
    await vi.waitFor(() =>
      expect(getLatest().progress).toEqual([{ node: "a", label: "Step" }]),
    );
    await act(async () => {
      stream.enqueue(frame({ type: "result", output: "A", truncated: false }));
      stream.close();
      await turn;
    });
    expect(getLatest().progress).toEqual([]);
  });

  it("progress never carries a finished turn's steps", async () => {
    stubStreaming([
      [
        { type: "progress", node: "a", label: "Turn one step" },
        { type: "result", output: "A", truncated: false },
      ],
      [
        { type: "progress", node: "b", label: "Turn two step" },
        { type: "result", output: "B", truncated: false },
      ],
    ]);
    const seen: string[][] = [];
    let latest: unknown;
    vi.resetModules();
    const { useConversation } = await import("./useConversation");
    function Probe() {
      const state = useConversation();
      latest = state;
      seen.push(state.progress.map((step) => step.label));
      return <div />;
    }
    render(<Probe />);
    const send = (text: string) =>
      (latest as ReturnType<typeof useConversation>).send(text);
    await act(async () => {
      await send("one");
    });
    expect((latest as ReturnType<typeof useConversation>).progress).toEqual([]);
    const turnOneRenders = seen.length;
    await act(async () => {
      await send("two");
    });
    expect((latest as ReturnType<typeof useConversation>).progress).toEqual([]);
    expect(seen.slice(turnOneRenders).flat()).not.toContain("Turn one step");
  });

  it("progress clears when the turn's answer arrives", async () => {
    stubStreaming([
      [
        { type: "progress", node: "a", label: "Step" },
        { type: "result", output: "A", truncated: false },
      ],
    ]);
    const getLatest = await renderHookProbe();
    await act(async () => {
      await getLatest().send("one");
    });
    expect(getLatest().progress).toEqual([]);
  });

  it("progress clears when a turn ends in an error frame", async () => {
    stubStreaming([
      [
        { type: "progress", node: "a", label: "Step" },
        { type: "error", status: 502, message: "bad" },
      ],
    ]);
    const getLatest = await renderHookProbe();
    await act(async () => {
      await getLatest().send("one");
    });
    expect(getLatest().progress).toEqual([]);
  });

  it("a 429 error frame keeps the backend's own message", async () => {
    stubStreaming([
      [{ type: "error", status: 429, message: "Daily limit of 20 research turns reached." }],
    ]);
    const getLatest = await renderHookProbe();
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("one");
    });
    const { messages } = getLatest() as {
      messages: { role: string; text: string }[];
    };
    expect(messages.at(-1)).toEqual({
      role: "error",
      text: "Daily limit of 20 research turns reached.",
    });
  });

  it("falls back to one in-memory thread id when localStorage is unavailable", async () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new DOMException("denied", "SecurityError");
      },
      setItem: () => {
        throw new DOMException("denied", "SecurityError");
      },
    });
    const postedBodies: unknown[] = [];
    stubStreaming(
      [
        [{ type: "result", output: "A", truncated: false }],
        [{ type: "result", output: "B", truncated: false }],
      ],
      postedBodies,
    );
    const getLatest = await renderHookProbe();
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("one");
    });
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("two");
    });
    vi.unstubAllGlobals();
    const bodies = postedBodies as { thread_id?: string }[];
    expect(bodies[0]!.thread_id).toBeTruthy();
    expect(bodies[1]!.thread_id).toBe(bodies[0]!.thread_id);
  });

  it("storeThreadId switches the conversation key for the next turn", async () => {
    localStorage.removeItem("politicalagent.thread_id");
    const postedBodies: unknown[] = [];
    stubStreaming(
      [
        [{ type: "result", output: "A", truncated: false }],
        [{ type: "result", output: "B", truncated: false }],
      ],
      postedBodies,
    );
    const getLatest = await renderHookProbe();
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("one");
    });
    await act(async () => {
      storeThreadId("t-brand-new");
    });
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("two");
    });
    const bodies = postedBodies as { thread_id?: string }[];
    expect(bodies[1]!.thread_id).toBe("t-brand-new");
  });

  it("reset clears the conversation state", async () => {
    stubStreaming([[{ type: "result", output: "A", truncated: false }]]);
    const getLatest = await renderHookProbe();
    await act(async () => {
      await (getLatest() as { send: (t: string) => Promise<void> }).send("one");
    });
    await act(async () => {
      (getLatest() as { reset: () => void }).reset();
    });
    const state = getLatest() as {
      messages: unknown[];
      progress: unknown[];
    };
    expect(state.messages).toEqual([]);
    expect(state.progress).toEqual([]);
  });
});

describe("the DOMPurify version floor (was security.test.mjs)", () => {
  it("is above the floor and is not a known-bad release", () => {
    const version = DOMPurify.version;
    const knownBad = new Set(["3.4.0", "3.2.6"]);
    // Anything strictly later than 3.2.6 in semver order is acceptable; the
    // known-bad releases must never reappear.
    expect(knownBad.has(version)).toBe(false);
    expect(versionGreater(version, "3.2.6")).toBe(true);
  });
});

function versionGreater(actual: string, floor: string): boolean {
  const [a, b, c] = actual.split(".").map(Number);
  const [x, y, z] = floor.split(".").map(Number);
  if ((a ?? 0) !== (x ?? 0)) return (a ?? 0) > (x ?? 0);
  if ((b ?? 0) !== (y ?? 0)) return (b ?? 0) > (y ?? 0);
  return (c ?? 0) > (z ?? 0);
}

describe("the attached document", () => {
  const REPORT = new File(["Q3 revenue was 41 million"], "report.txt", { type: "text/plain" });
  type DocumentProbe = {
    document: string | null;
    uploading: boolean;
    messages: { role: string; text: string }[];
    attachDocument: (file: File) => Promise<void>;
    detachDocument: () => Promise<void>;
    restore: (id: string, messages: [], document: string | null) => void;
    reset: () => void;
  };

  function probe(getLatest: () => unknown): DocumentProbe {
    return getLatest() as DocumentProbe;
  }

  function stubDocumentApi(upload: { ok: boolean; status: number; body: object }) {
    const calls: { url: string; method?: string }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: { method?: string }) => {
        calls.push({ url, method: init?.method });
        const body = url === "/accounts/token/" ? { access: "tok", expires_in: 900 } : upload.body;
        const ok = url === "/accounts/token/" ? true : upload.ok;
        const status = url === "/accounts/token/" ? 200 : upload.status;
        return Promise.resolve({ ok, status, json: async () => body } as unknown as Response);
      }),
    );
    return calls;
  }

  it("attaching a file uploads it for the current thread and remembers its name", async () => {
    // Arrange
    storeThreadId("t-doc");
    const calls = stubDocumentApi({ ok: true, status: 200, body: { filename: "report.txt", chunks: 1 } });
    const getLatest = await renderHookProbe();
    // Act
    await act(async () => {
      await probe(getLatest).attachDocument(REPORT);
    });
    // Assert
    expect(probe(getLatest).document).toBe("report.txt");
    expect(probe(getLatest).uploading).toBe(false);
    expect(calls.map((c) => `${c.method} ${c.url}`)).toContain(
      "POST /api/threads/t-doc/document?filename=report.txt",
    );
  });

  it("a rejected upload shows the backend's text as an error message and attaches nothing", async () => {
    // Arrange
    storeThreadId("t-doc");
    stubDocumentApi({ ok: false, status: 422, body: { detail: "That file has no readable text." } });
    const getLatest = await renderHookProbe();
    // Act
    await act(async () => {
      await probe(getLatest).attachDocument(REPORT);
    });
    // Assert
    const state = probe(getLatest);
    expect(state.document).toBeNull();
    expect(state.uploading).toBe(false);
    expect(state.messages).toEqual([{ role: "error", text: "That file has no readable text." }]);
  });

  it("detaching deletes the document and clears the name", async () => {
    // Arrange
    storeThreadId("t-doc");
    const calls = stubDocumentApi({ ok: true, status: 200, body: { filename: "report.txt", chunks: 1 } });
    const getLatest = await renderHookProbe();
    await act(async () => {
      await probe(getLatest).attachDocument(REPORT);
    });
    // Act
    await act(async () => {
      await probe(getLatest).detachDocument();
    });
    // Assert
    expect(probe(getLatest).document).toBeNull();
    expect(calls.map((c) => `${c.method} ${c.url}`)).toContain("DELETE /api/threads/t-doc/document");
  });

  it("restore sets the document of a reopened conversation", async () => {
    // Arrange
    const getLatest = await renderHookProbe();
    // Act
    await act(async () => {
      probe(getLatest).restore("t-old", [], "old.pdf");
    });
    // Assert
    expect(probe(getLatest).document).toBe("old.pdf");
  });

  it("reset clears the document of the conversation before", async () => {
    // Arrange
    const getLatest = await renderHookProbe();
    await act(async () => {
      probe(getLatest).restore("t-old", [], "old.pdf");
    });
    // Act
    await act(async () => {
      probe(getLatest).reset();
    });
    // Assert
    expect(probe(getLatest).document).toBeNull();
  });

  // The user can leave a conversation while its upload or removal is in
  // flight. The late result belongs to the thread they left; showing it on the
  // thread they are in would attach the wrong file or print a stray error.
  function stubSlowDocumentApi() {
    let finish: (response: Response) => void = () => {};
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        url === "/accounts/token/"
          ? Promise.resolve({
              ok: true,
              status: 200,
              json: async () => ({ access: "tok", expires_in: 900 }),
            } as unknown as Response)
          : pending,
      ),
    );
    return finish;
  }

  const UPLOADED = {
    ok: true,
    status: 200,
    json: async () => ({ filename: "report.txt", chunks: 1 }),
  } as unknown as Response;
  const REJECTED = {
    ok: false,
    status: 422,
    json: async () => ({ detail: "That file has no readable text." }),
  } as unknown as Response;

  it("an upload that finishes after the user opened another conversation attaches nothing", async () => {
    // Arrange
    storeThreadId("t-first");
    const finish = stubSlowDocumentApi();
    const getLatest = await renderHookProbe();
    let upload: Promise<void> = Promise.resolve();
    await act(async () => {
      upload = probe(getLatest).attachDocument(REPORT);
    });
    await act(async () => {
      probe(getLatest).restore("t-second", [], null);
    });
    // Act
    await act(async () => {
      finish(UPLOADED);
      await upload;
    });
    // Assert
    expect(probe(getLatest).document).toBeNull();
  });

  it("a failed upload that finishes after the user left shows no error on the new conversation", async () => {
    // Arrange
    storeThreadId("t-first");
    const finish = stubSlowDocumentApi();
    const getLatest = await renderHookProbe();
    let upload: Promise<void> = Promise.resolve();
    await act(async () => {
      upload = probe(getLatest).attachDocument(REPORT);
    });
    await act(async () => {
      probe(getLatest).restore("t-second", [], null);
    });
    // Act
    await act(async () => {
      finish(REJECTED);
      await upload;
    });
    // Assert
    expect(probe(getLatest).messages).toEqual([]);
  });

  it("a removal that finishes after the user opened another conversation keeps that conversation's document", async () => {
    // Arrange
    storeThreadId("t-first");
    const finish = stubSlowDocumentApi();
    const getLatest = await renderHookProbe();
    let removal: Promise<void> = Promise.resolve();
    await act(async () => {
      removal = probe(getLatest).detachDocument();
    });
    await act(async () => {
      probe(getLatest).restore("t-second", [], "second.pdf");
    });
    // Act
    await act(async () => {
      finish({ ok: true, status: 204, json: async () => ({}) } as unknown as Response);
      await removal;
    });
    // Assert
    expect(probe(getLatest).document).toBe("second.pdf");
  });
});
