import { useCallback, useEffect, useRef, useState } from "react";
import { getAccessToken, TokenServiceError } from "./api/token";
import {
  listThreads,
  readThread,
  type Quota,
  type ThreadSummary,
} from "./api/threads";
import { mintThreadId, loadThreadId, storeThreadId, useConversation } from "./hooks/useConversation";
import { Composer } from "./components/Composer";
import { MessageView, OutlineCard } from "./components/MessageView";
import { Sidebar } from "./components/Sidebar";

const WELCOME_INTRO =
  "I am PoliticalAgent, a geopolitical research assistant. I can research questions at the level of detail you request, make Delphi council forecasts, and write structured reports from our conversation.";
const WELCOME_POLISH_NOTE = "Możesz rozmawiać ze mną po angielsku lub po polsku.";

type AuthState = "checking" | "ready" | "sign-in" | "error";

export default function App() {
  const [auth, setAuth] = useState<AuthState>("checking");
  const [attempt, setAttempt] = useState(0);
  const {
    messages,
    paused,
    outline,
    progress,
    isLoading,
    document: attachedDocument,
    uploading,
    send,
    reset,
    restore,
    attachDocument,
    detachDocument,
  } = useConversation();
  // The thread list loads alongside authentication; it fails soft — a sidebar
  // that cannot load must never block an ongoing conversation.
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [quota, setQuota] = useState<Quota>({ used: 0, limit: 0 });
  const [activeThread, setActiveThread] = useState<ThreadSummary | null>(null);
  // Below the mobile breakpoint the sidebar is an off-canvas drawer.
  const [drawerOpen, setDrawerOpen] = useState(false);
  const chatsToggleRef = useRef<HTMLButtonElement>(null);
  const drawerWasOpenRef = useRef(false);

  // While the drawer is open: Escape closes it and focus moves into it. When
  // it closes, focus returns to the toggle that opened it.
  useEffect(() => {
    if (!drawerOpen) {
      if (drawerWasOpenRef.current) chatsToggleRef.current?.focus();
      drawerWasOpenRef.current = false;
      return;
    }
    drawerWasOpenRef.current = true;
    // "New conversation" is disabled while a turn streams; the drawer itself
    // takes focus then, so it never stays on the inert <main>.
    const newThread = document.querySelector<HTMLButtonElement>(
      "#chat-sidebar .new-thread",
    );
    (newThread && !newThread.disabled
      ? newThread
      : document.getElementById("chat-sidebar")
    )?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDrawerOpen(false);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [drawerOpen]);

  // Widening past the mobile breakpoint would otherwise leave <main> inert
  // behind a drawer that is no longer shown.
  useEffect(() => {
    const query = window.matchMedia?.("(max-width: 760px)");
    if (!query) return;
    const onChange = (event: MediaQueryListEvent) => {
      if (!event.matches) setDrawerOpen(false);
    };
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);

  // Authenticate on mount, not on the first send: a login redirect that
  // waits for a submitted message would discard that message.
  useEffect(() => {
    let cancelled = false;
    getAccessToken()
      .then(() => {
        if (!cancelled) setAuth("ready");
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        // A 401 redirects to the login page; the thrown error only unwinds
        // the promise. Anything else is a token-service outage, which must
        // not permanently mark the session unauthenticated.
        setAuth(error instanceof TokenServiceError ? "error" : "sign-in");
      });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  // The latest openThread selection wins: a thread read that resolves after a
  // later selection must not overwrite it. The reload restore below shares the
  // counter, so it obeys the same rule.
  const openRequestRef = useRef(0);
  // The reload restore runs once, on the first listing: every later refresh
  // (after each turn) must not re-read the transcript — that would replace the
  // live conversation with a stale copy and erase pause/error states.
  const restoredOnLoadRef = useRef(false);

  const refreshThreads = useCallback(() => {
    listThreads()
      .then((listing) => {
        setThreads(listing.threads);
        setQuota(listing.quota);
        const storedId = loadThreadId();
        // Every refresh after a turn settles the thread the turn actually
        // used, so a conversation started in this tab becomes the active one:
        // without this the heading stays "New conversation" forever and the
        // sidebar never marks the real current thread. `newChat` clears the
        // selection and stores a fresh id, so on an empty thread the match
        // simply fails and the current selection stays.
        setActiveThread(
          (current) =>
            listing.threads.find((thread) => thread.id === storedId) ?? current,
        );
        // The stored id alone only restores the heading, not the transcript:
        // a reload showed the last conversation's title over an empty pane.
        // The first listing that contains the stored thread re-reads it, so a
        // reload restores the messages without a sidebar click.
        if (!restoredOnLoadRef.current) {
          restoredOnLoadRef.current = true;
          if (listing.threads.some((thread) => thread.id === storedId)) {
            const requested = openRequestRef.current + 1;
            openRequestRef.current = requested;
            readThread(storedId)
              .then((stored) => {
                if (requested !== openRequestRef.current) return;
                // `newChat` since the request left must win: it minted a
                // fresh id for an intentionally empty conversation, and
                // replaying the old transcript would undo the reset.
                if (loadThreadId() !== storedId) return;
                restore(storedId, stored.messages, stored.document);
              })
              .catch(() => {
                // The listing advertised the thread but the read failed (a
                // rate limit, a dropped connection): an empty slate beats a
                // half-loaded transcript, and the sidebar row still works.
              });
          }
        }
      })
      .catch((error: unknown) => {
        // The 401 path already navigated; other failures stay silent here.
        if (!(error instanceof Error && error.message.startsWith("Not auth"))) {
          console.error("Thread list refresh failed", error);
        }
      });
  }, []);

  useEffect(() => {
    if (auth === "ready") refreshThreads();
  }, [auth, refreshThreads]);

  const retry = useCallback(() => {
    setAuth("checking");
    setAttempt((n) => n + 1);
  }, []);

  // A fresh conversation key and a clean slate: without this, changing topics
  // keeps feeding every turn to the same LangGraph checkpoint.
  const newChat = useCallback(() => {
    setActiveThread(null);
    storeThreadId(mintThreadId());
    reset();
  }, [reset]);

  const openThread = useCallback(
    (threadId: string) => {
      const requested = openRequestRef.current + 1;
      openRequestRef.current = requested;
      readThread(threadId)
        .then((stored) => {
          if (requested !== openRequestRef.current) return;
          restore(threadId, stored.messages, stored.document);
          const summary = threads.find((thread) => thread.id === threadId) ?? null;
          setActiveThread(summary);
        })
        .catch((error: unknown) => {
          // The selection is a navigation, not a failure state: keep the
          // current conversation and surface nothing worse than a console
          // note; the sidebar stays usable.
          console.error("Could not open that conversation", error);
        });
    },
    [restore, threads],
  );

  if (auth !== "ready") {
    return (
      <div className="app chat-solo">
        <main className="main">
          <div className="scroll">
            <div className="conv">
              <div className="row">
                <div className="gate">
                  <h1 className="wordmark">Political<em>Agent</em></h1>
                  {auth === "checking" ? (
                    <p>Loading…</p>
                  ) : auth === "error" ? (
                    <p>
                      The sign-in check failed.{" "}
                      <button className="btn" onClick={retry}>
                        Retry
                      </button>
                    </p>
                  ) : (
                    <p>Sign in required.</p>
                  )}
                </div>
              </div>
            </div>
          </div>
        </main>
      </div>
    );
  }

  const handleSend = (text: string) => {
    // A turn starts a new conversation generation: any pending reload restore
    // (or in-flight sidebar read) must lose to it, or the late restore would
    // overwrite the live turn — messages and pause/progress state alike.
    openRequestRef.current += 1;
    // The turn's completion also settles the new thread's title and the spent
    // quota — both only exist after the turn finishes (the plan's one-request
    // refresh rule). The refreshed listing is reconciled with the thread the
    // turn actually used, so a conversation started in this tab becomes the
    // active one: without this the heading stays "New conversation" and the
    // sidebar never marks the real current thread.
    void send(text).finally(refreshThreads);
  };

  return (
    <div className="app">
      <Sidebar
        threads={threads}
        quota={quota}
        activeId={activeThread?.id ?? null}
        busy={isLoading}
        open={drawerOpen}
        onOpen={(id) => {
          setDrawerOpen(false);
          openThread(id);
        }}
        onNewChat={() => {
          setDrawerOpen(false);
          newChat();
        }}
      />
      {drawerOpen && (
        <div
          className="side-backdrop"
          data-testid="drawer-backdrop"
          onClick={() => setDrawerOpen(false)}
        />
      )}
      <main className="main" inert={drawerOpen}>
        <div className="main-top">
          <button
            ref={chatsToggleRef}
            className="btn btn--quiet chats-toggle"
            type="button"
            aria-expanded={drawerOpen}
            aria-controls="chat-sidebar"
            onClick={() => setDrawerOpen((open) => !open)}
          >
            Chats
          </button>
          <h1>{activeThread?.title ?? "New conversation"}</h1>
          {/* Below the mobile breakpoint the sidebar is a drawer; this is a
              one-tap shortcut alongside the drawer's "New conversation"
              button. */}
          <button
            className="btn new-thread-mobile"
            type="button"
            disabled={isLoading}
            onClick={newChat}
          >
            New
          </button>
        </div>
        <div className="scroll">
          <section aria-label="Conversation" className="conv">
            {messages.length === 0 && !paused && (
              <div className="row">
                <div className="say">
                  <span className="who">PoliticalAgent</span>
                  <div className="content">
                    <p>{WELCOME_INTRO}</p>
                    <p>{WELCOME_POLISH_NOTE}</p>
                  </div>
                </div>
                <div />
              </div>
            )}
            {messages.map((message, index) => (
              <MessageView key={index} message={message} />
            ))}
            {progress.length > 0 && (
              <div className="row">
                <div className="say">
                  <span className="who">Pipeline</span>
                  <ul aria-label="Progress" className="progress">
                    {progress.map((step, index) => (
                      <li key={index}>{step.label}</li>
                    ))}
                  </ul>
                </div>
              </div>
            )}
            {paused && <OutlineCard outline={outline} />}
          </section>
        </div>
        <Composer
          busy={isLoading}
          uploading={uploading}
          paused={paused}
          document={attachedDocument}
          onSend={handleSend}
          onAttach={(file) => void attachDocument(file)}
          onDetach={() => void detachDocument()}
        />
      </main>
    </div>
  );
}
