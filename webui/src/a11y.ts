/** Shared accessibility utilities (modal dialog). */

import { useEffect, useRef } from "react";

export const FOCUSABLE =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

interface RefLike<T> {
  readonly current: T | null;
}

/**
 * Stack of open dialogs: only the last one pushed keeps the focus trap.
 * This prevents two modal dialogs (for example a confirmation opened
 * over a form) from competing for the Tab key.
 */
const dialogStack: symbol[] = [];

/**
 * Manages focus for a modal dialog: initial focus, trap inside the
 * container (Tab / Shift+Tab), restoration of the previous focus on unmount and
 * Escape for the top layer of the stack only.
 *
 * `enabled` disables the trap of a dialog covered by another one
 * (for example the LiveHud list behind the detail of a call).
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
      const focusable = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE));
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

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      const index = dialogStack.indexOf(id);
      if (index !== -1) dialogStack.splice(index, 1);
      // Restore focus if this dialog was the top of the stack.
      if (index === dialogStack.length) previous?.focus();
    };
  }, [containerRef, initialRef, enabled]);
}
