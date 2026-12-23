import { Message } from "../hooks/useConversation";
import { renderMarkdown } from "../lib/markdown";

export function MessageView({ message }: { message: Message }) {
  if (message.role === "user") {
    return (
      <div className="row">
        <div className="ask">
          <span className="who">You</span>
          <p>{message.text}</p>
        </div>
        <div />
      </div>
    );
  }
  if (message.role === "error") {
    return (
      <div className="row">
        <div className="say">
          <span className="who">Error</span>
          <p>{message.text}</p>
        </div>
        <div />
      </div>
    );
  }
  return (
    <div className="row">
      <div className="say">
        <span className="who">PoliticalAgent</span>
        <div
          className="content"
          // A named article lets end-to-end tests find the answer by role, not position.
          role="article"
          aria-label="Answer"
          // The HTML is sanitized by `renderMarkdown` (DOMPurify + the URI
          // allow-list); the raw model text never reaches the DOM directly.
          dangerouslySetInnerHTML={{ __html: renderMarkdown(message.text) }}
        />
      </div>
      <div />
    </div>
  );
}
