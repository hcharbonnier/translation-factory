import { useMemo } from "react";
import { cn } from "../ui";

/**
 * Coloration syntaxique JSON sans dependance.
 *
 * Le composant ne prend pas de HTML : il decoupe le texte en jetons et rend
 * chaque categorie dans un `span` porteur de `data-json-token` (cle, chaine,
 * nombre, booleen, null, ponctuation), ce qui reste testable et sur. Un texte
 * qui n'est pas du JSON valide est rendu tel quel, en texte preformate.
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

/** Au-dela, on renonce a la coloration : un payload borne peut rester lourd. */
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
 * Decoupe un JSON deja indente en jetons. Renvoie `null` si le texte n'est pas
 * du JSON valide (le composant retombe alors sur un rendu texte brut).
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
      // Une chaine suivie de `:` est une cle d'objet, pas une valeur.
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

    // Espaces, retours a la ligne et tout caractere inattendu : texte brut.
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
 * Bloc JSON en lecture seule : coloration si le texte est du JSON valide,
 * retour a la ligne doux (aucun defilement horizontal) et indentation preservee.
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
