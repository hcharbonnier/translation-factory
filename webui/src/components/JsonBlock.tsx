import { useMemo } from "react";
import { cn } from "../ui";

/**
 * Dependency-free JSON syntax highlighting.
 *
 * The component takes no HTML: it splits the text into tokens and renders
 * each category in a `span` carrying `data-json-token` (key, string,
 * number, boolean, null, punctuation), which stays testable and safe. Text
 * that is not valid JSON is rendered as-is, in preformatted text.
 */

type JsonTokenKind = "key" | "string" | "number" | "boolean" | "null" | "punctuation";

interface JsonToken {
  kind: JsonTokenKind;
  text: string;
}

interface PlainToken {
  kind: "plain";
  text: string;
}

type Token = JsonToken | PlainToken;

/** Beyond this, highlighting is abandoned: a bounded payload can still be heavy. */
const MAX_HIGHLIGHT_CHARS = 120_000;

const NUMBER_PATTERN = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/;
const PUNCTUATION = new Set(["{", "}", "[", "]", ",", ":"]);

const TOKEN_CLASSES: Record<JsonTokenKind, string> = {
  key: "text-accent-ink",
  string: "text-ok",
  number: "text-run",
  boolean: "text-warn",
  null: "text-ink-mute",
  punctuation: "text-ink-mute",
};

/**
 * Splits already-indented JSON into tokens. Returns `null` if the text is not
 * valid JSON (the component then falls back to a raw text render).
 */
export function tokenizeJson(source: string): Token[] | null {
  if (source.length > MAX_HIGHLIGHT_CHARS) return null;
  try {
    JSON.parse(source);
  } catch {
    return null;
  }

  const tokens: Token[] = [];
  let index = 0;
  while (index < source.length) {
    const char = source[index];

    if (char === '"') {
      const start = index;
      index += 1;
      while (index < source.length) {
        if (source[index] === "\\") {
          index += 2;
          continue;
        }
        if (source[index] === '"') {
          index += 1;
          break;
        }
        index += 1;
      }
      const text = source.slice(start, index);
      // A string followed by `:` is an object key, not a value.
      let lookahead = index;
      while (lookahead < source.length && /\s/.test(source[lookahead])) lookahead += 1;
      tokens.push({ kind: source[lookahead] === ":" ? "key" : "string", text });
      continue;
    }

    if (char === "-" || (char >= "0" && char <= "9")) {
      const match = NUMBER_PATTERN.exec(source.slice(index));
      if (match) {
        tokens.push({ kind: "number", text: match[0] });
        index += match[0].length;
        continue;
      }
    }

    if (source.startsWith("true", index) || source.startsWith("false", index)) {
      const text = source.startsWith("true", index) ? "true" : "false";
      tokens.push({ kind: "boolean", text });
      index += text.length;
      continue;
    }

    if (source.startsWith("null", index)) {
      tokens.push({ kind: "null", text: "null" });
      index += 4;
      continue;
    }

    if (PUNCTUATION.has(char)) {
      tokens.push({ kind: "punctuation", text: char });
      index += 1;
      continue;
    }

    // Whitespace, line breaks and any unexpected character: raw text.
    const start = index;
    index += 1;
    while (
      index < source.length &&
      !PUNCTUATION.has(source[index]) &&
      source[index] !== '"' &&
      source[index] !== "-" &&
      !(source[index] >= "0" && source[index] <= "9") &&
      !source.startsWith("true", index) &&
      !source.startsWith("false", index) &&
      !source.startsWith("null", index)
    ) {
      index += 1;
    }
    tokens.push({ kind: "plain", text: source.slice(start, index) });
  }
  return tokens;
}

/**
 * Read-only JSON block: highlighting if the text is valid JSON,
 * soft line wrapping (no horizontal scroll) and preserved indentation.
 */
export function JsonBlock({ source, className }: { source: string; className?: string }) {
  const tokens = useMemo(() => tokenizeJson(source), [source]);

  return (
    <pre
      className={cn(
        "ui-scroll max-h-80 overflow-y-auto overflow-x-hidden whitespace-pre-wrap [overflow-wrap:anywhere] rounded-control border border-line bg-surface-2 p-3 text-xs text-ink-soft",
        className,
      )}
    >
      <code>
        {tokens === null
          ? source
          : tokens.map((token, index) =>
              token.kind === "plain" ? (
                token.text
              ) : (
                <span
                  key={index}
                  data-json-token={token.kind}
                  className={TOKEN_CLASSES[token.kind]}
                >
                  {token.text}
                </span>
              ),
            )}
      </code>
    </pre>
  );
}
