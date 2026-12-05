/** Utilitaires d'accessibilité partagés (dialogue modal). */

import { useEffect, useRef } from "react";

export const FOCUSABLE =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

interface RefLike<T> {
  readonly current: T | null;
}

/**
 * Pile des dialogues ouverts : seul le dernier empile garde le piège à focus.
 * Cela évite que deux dialogues modaux (par ex. une confirmation ouverte
 * par-dessus un formulaire) se disputent la touche Tab.
 */
const dialogStack: symbol[] = [];

/**
 * Gère le focus d'un dialogue modal : focus initial, piège à l'intérieur du
 * conteneur (Tab / Shift+Tab) et restauration du focus précédent au démontage.
 *
 * `enabled` permet de désactiver le piège d'un dialogue recouvert par un autre
 * (par exemple la liste LiveHud derrière le détail d'un appel).
 */
export function useDialogFocus<T extends HTMLElement>(
  containerRef: RefLike<T>,
  initialRef?: RefLike<HTMLElement>,
  enabled = true,
  onEscape?: () => void,
): void {
  const escapeRef = useRef(onEscape);
  useEffect(() => {
    escapeRef.current = onEscape;
  }, [onEscape]);

  useEffect(() => {
    if (!enabled) return;
    const container = containerRef.current;
    if (!container) return;
    const id = Symbol("dialog");
    dialogStack.push(id);
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const initial =
      initialRef?.current ?? container.querySelector<HTMLElement>(FOCUSABLE) ?? container;
    if (dialogStack[dialogStack.length - 1] === id) {
      initial.focus();
    }

    const onKeyDown = (event: KeyboardEvent) => {
      if (dialogStack[dialogStack.length - 1] !== id) return;
      if (event.key === "Escape") {
        event.preventDefault();
        escapeRef.current?.();
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (node) => node.offsetParent !== null || node === document.activeElement,
      );
      if (focusable.length === 0) {
        event.preventDefault();
        container.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      const index = dialogStack.indexOf(id);
      if (index !== -1) dialogStack.splice(index, 1);
      // Restaure le focus si ce dialogue était le plus haut de la pile.
      if (index === dialogStack.length) previous?.focus();
    };
  }, [containerRef, initialRef, enabled]);
}
