import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { MessageView } from "./MessageView";
import { renderMarkdown, ALLOWED_URI_REGEXP } from "../lib/markdown";

describe("markdown sanitization (was security.test.mjs)", () => {
  it("strips script tags from model text", () => {
    // Arrange
    const html = renderMarkdown("hello <script>alert(1)</script>");
    // Assert
    expect(html).not.toContain("<script");
    expect(html).toContain("hello");
  });

  it("drops javascript: hrefs via the URI allow-list", () => {
    // Arrange
    const html = renderMarkdown("[click](javascript:alert(1))");
    // Assert
    expect(html).not.toContain("javascript:");
  });

  it("keeps ordinary https links", () => {
    // Assert
    expect(ALLOWED_URI_REGEXP.test("https://reuters.com/x")).toBe(true);
    const html = renderMarkdown("[x](https://reuters.com)");
    expect(html).toContain("https://reuters.com");
  });

  it("escapes the quote in a link title instead of closing the attribute", () => {
    // Arrange
    const html = renderMarkdown('[x](https://a "a\\" onmouseover=\\"alert(1) x=\\"")');
    // The injected quote became an entity inside the title value, so the
    // anchor survives with one attribute and no handler of its own.
    // Assert
    expect(html).toContain('title="a&quot; onmouseover=&quot;alert(1) x=&quot;"');
    expect(html).not.toContain('onmouseover="alert');
  });
});

describe("product copy rules (was ux.test.mjs)", () => {
  const sources = import.meta.glob("./**/*.{ts,tsx}", {
    query: "?raw",
    import: "default",
    eager: true,
  }) as Record<string, string>;

  it("keeps internal vocabulary out of the user-facing copy", () => {
    // Arrange
    for (const [path, text] of Object.entries(sources)) {
      if (path.endsWith(".test.ts") || path.endsWith(".test.tsx")) continue;
      const lower = text.toLowerCase();
      // Assert
      expect(lower.includes("allow-listed"), path).toBe(false);
      expect(lower.includes("brave"), path).toBe(false);
      // No node names leak into user-facing copy either.
      for (const node of ["search_and_fetch", "classify", "expert"]) {
        expect(lower.includes(node), path).toBe(false);
      }
    }
  });
});

describe("message rendering", () => {
  it("renders a user message as text, never as HTML", () => {
    // Act
    render(<MessageView message={{ role: "user", text: '<img src=x onerror="alert(1)">' }} />);
    // The markup is shown literally; no element was created from it.
    // Assert
    expect(document.querySelector("img")).toBeNull();
    screen.getByText('<img src=x onerror="alert(1)">');
  });

  it("names an assistant answer so it can be found by role", () => {
    // Arrange
    const message = {
      role: "assistant" as const,
      text: "Hello [x](https://a.example)",
    };
    // Act
    render(<MessageView message={message} />);
    // Assert
    const article = screen.getByRole("article", { name: "Answer" });
    expect(article.textContent).toContain("Hello");
    expect(within(article).getAllByRole("link")).toHaveLength(1);
  });
});
