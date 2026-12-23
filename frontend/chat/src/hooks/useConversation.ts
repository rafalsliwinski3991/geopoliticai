import { useCallback, useState } from "react";
import { getAccessToken } from "../api/token";
import { removeDocument, uploadDocument } from "../api/documents";
import { HttpError, ServerEvent, streamTurn } from "../lib/sse";

export type Message =
  | { role: "user"; text: string }
  | { role: "assistant"; text: string; streaming?: boolean }
  | { role: "error"; text: string };

const THREAD_ID_KEY = "politicalagent.thread_id";

// Known pipeline failures get the action-oriented copy the deleted frontend
// translated before rendering; 429 keeps the backend's own message because the
// daily-limit text is already user-facing, and any unknown status falls back
// to the raw message.
const PIPELINE_ERROR_COPY: Record<number, string> = {
  422: "I couldn't find enough usable sources for that question. Try rephrasing it.",
  502: "Something went wrong while writing the answer. Please try again.",
  503: "A research service is temporarily unavailable. Please try again in a few minutes.",
};
const GENERIC_ERROR = "Something went wrong. Please try again.";

let memoryThreadId: string | null = null;

export function mintThreadId(): string {
  // `crypto.randomUUID` needs a secure context. Production is HTTPS and local
  // dev is localhost, both of which qualify; the fallback covers reaching a
  // dev box over plain HTTP on a LAN address. This value is a conversation
  // key, never a credential.
  const uuid = window.crypto?.randomUUID?.();
  if (uuid) return uuid;
  return `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function storeThreadId(id: string): void {
  memoryThreadId = id;
  try {
    localStorage.setItem(THREAD_ID_KEY, id);
  } catch {
    // Storage can be unavailable (SecurityError when disabled or sandboxed):
    // the in-memory id above still applies for this session.
  }
}

export function loadThreadId(): string {
  try {
    const existing = localStorage.getItem(THREAD_ID_KEY);
    if (existing) return existing;
    const minted = mintThreadId();
    localStorage.setItem(THREAD_ID_KEY, minted);
    return minted;
  } catch {
    // Same unavailable-storage case: keep one in-memory id so consecutive
    // sends stay in the same conversation.
    memoryThreadId ??= mintThreadId();
    return memoryThreadId;
  }
}

export function useConversation() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [progress, setProgress] = useState<{ node: string; label: string }[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [document, setDocument] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);

  const showError = useCallback((error: unknown) => {
    setMessages((previous) => [
      ...previous,
      { role: "error", text: error instanceof Error ? error.message : GENERIC_ERROR },
    ]);
  }, []);

  // An upload or removal outlives a click on another conversation; its result
  // belongs to the thread it started on, so a late result is dropped.
  const attachDocument = useCallback(
    async (file: File) => {
      const threadId = loadThreadId();
      setUploading(true);
      try {
        const uploaded = await uploadDocument(threadId, file);
        if (loadThreadId() === threadId) setDocument(uploaded.filename);
      } catch (error) {
        if (loadThreadId() === threadId) showError(error);
      } finally {
        setUploading(false);
      }
    },
    [showError],
  );

  const detachDocument = useCallback(async () => {
    const threadId = loadThreadId();
    try {
      await removeDocument(threadId);
      if (loadThreadId() === threadId) setDocument(null);
    } catch (error) {
      if (loadThreadId() === threadId) showError(error);
    }
  }, [showError]);

  const send = useCallback(
    async (text: string) => {
      // A turn owns its progress list: stale steps from earlier turns must
      // not survive into it.
      setProgress([]);
      setIsLoading(true);
      setMessages((previous) => [...previous, { role: "user", text }]);
      try {
        const token = await getAccessToken();
        for await (const event of streamTurn(
          { query: text, thread_id: loadThreadId() },
          token,
        )) {
          handle(event);
        }
      } catch (error) {
        // Transport failure or an HTTP error before the stream opened.
        setMessages((previous) => [
          ...previous,
          {
            role: "error",
            text: error instanceof HttpError && error.status
              ? error.message
              : `Connection error: ${error instanceof Error ? error.message : error}`,
          },
        ]);
      } finally {
        // Every way a turn can end must leave no message claiming to stream:
        // a turn that died mid-answer (dropped connection, timeout or error
        // after tokens) otherwise leaks its flag into the next turn,
        // whose first token would be appended to the old bubble.
        setMessages((previous) =>
          previous.map((message) =>
            message.role === "assistant" && message.streaming
              ? { ...message, streaming: false }
              : message,
          ),
        );
        // The Pipeline log belongs to the running turn only.
        setProgress([]);
        setIsLoading(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const reset = useCallback(() => {
    setMessages([]);
    setProgress([]);
    setIsLoading(false);
    setDocument(null);
  }, []);

  // Re-open a stored conversation from the threads API: the sidebar's
  // selection replaces whatever is on screen.
  const restore = useCallback(
    (
      threadId: string,
      stored: { role: "user" | "assistant"; text: string }[],
      attached: string | null,
    ) => {
      storeThreadId(threadId);
      setMessages(
        stored.map((message) =>
          message.role === "user"
            ? { role: "user" as const, text: message.text }
            : { role: "assistant" as const, text: message.text },
        ),
      );
      setDocument(attached);
      setProgress([]);
      setIsLoading(false);
    },
    [],
  );

  function handle(event: ServerEvent) {
    switch (event.type) {
      case "progress":
        setProgress((previous) => [...previous, { node: event.node, label: event.label }]);
        break;
      case "token":
        // Tokens accumulate into the one assistant message the turn is
        // streaming; a chunk that arrives when no streaming message exists
        // starts it. The `result` frame carries the full text again and
        // replaces the streamed transcript wholesale.
        setMessages((previous) => {
          const last = previous[previous.length - 1];
          if (last && last.role === "assistant" && last.streaming) {
            const copy = previous.slice(0, -1);
            return [
              ...copy,
              { ...last, text: last.text + event.content },
            ];
          }
          return [...previous, { role: "assistant", text: event.content, streaming: true }];
        });
        break;
      case "result":
        setMessages((previous) => {
          const last = previous[previous.length - 1];
          if (last && last.role === "assistant" && last.streaming) {
            const copy = previous.slice(0, -1);
            return [...copy, { ...last, text: event.output, streaming: false }];
          }
          return [...previous, { role: "assistant", text: event.output }];
        });
        break;
      case "error":
        // An error after tokens invalidates the partial answer: a hard
        // pipeline failure must not leave half an answer sitting in the
        // transcript as ordinary output.
        setMessages((previous) => {
          const last = previous[previous.length - 1];
          const kept =
            last && last.role === "assistant" && last.streaming
              ? previous.slice(0, -1)
              : previous;
          return [
            ...kept,
            {
              role: "error" as const,
              text: PIPELINE_ERROR_COPY[event.status ?? -1] ?? event.message ?? GENERIC_ERROR,
            },
          ];
        });
        break;
    }
  }

  return {
    messages,
    progress,
    isLoading,
    document,
    uploading,
    send,
    reset,
    restore,
    attachDocument,
    detachDocument,
  };
}
