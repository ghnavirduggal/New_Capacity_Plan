"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";

/** Elements that take keyboard focus inside a dialog. */
const FOCUSABLE =
  'a[href], area[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), ' +
  'textarea:not([disabled]), iframe, [tabindex]:not([tabindex="-1"]), [contenteditable="true"]';
/** Where focus starts: the first field, else the first button that is not the header close (x). */
const FIRST_FIELD = 'input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled])';

type ModalProps = {
  /** Closes the dialog (Escape, backdrop click when enabled, and the caller's own buttons). */
  onClose: () => void;
  children: ReactNode;
  /** Classes of the dialog box, e.g. "ws-modal ws-modal-sm". */
  className?: string;
  /** "alertdialog" for confirmations that need an answer. */
  role?: "dialog" | "alertdialog";
  /** Id of the element naming the dialog. Without it (and without `label`) the first heading is used. */
  labelledBy?: string;
  label?: string;
  /** Close when the dimmed backdrop is clicked (off by default: forms keep their input). */
  closeOnBackdrop?: boolean;
  /** Where focus goes on close when the element that opened the dialog is gone (e.g. an
   * item of a menu that closed as the dialog opened; review RC6-6). */
  returnFocusTo?: React.RefObject<HTMLElement | null>;
};

/**
 * Accessible modal dialog (review RC-1): role=dialog + aria-modal, named by its heading,
 * focus moves into it on open (first field, else first action), Tab and Shift+Tab stay
 * inside, Escape closes, and focus returns to the element that opened it. Children are
 * the usual ws-modal-header / ws-modal-body / ws-modal-footer blocks.
 */
export default function Modal({ onClose, children, className = "ws-modal", role = "dialog", labelledBy, label,
  closeOnBackdrop = false, returnFocusTo }: ModalProps) {
  const ref = useRef<HTMLDivElement>(null);
  const autoId = useId();
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  // The opener, read while rendering (before autoFocus inside the dialog moves focus).
  const openerRef = useRef<Element | null>(typeof document !== "undefined" ? document.activeElement : null);

  useEffect(() => {
    const box = ref.current;
    if (!box) return;
    const opener = openerRef.current instanceof HTMLElement ? openerRef.current : null;
    if (!labelledBy && !label) {
      const heading = box.querySelector("h1, h2, h3, h4");
      if (heading) {
        if (!heading.id) heading.id = `modal-title-${autoId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
        box.setAttribute("aria-labelledby", heading.id);
      }
    }
    // Initial focus: an element that asked for it (autoFocus), else the first field, else
    // the first footer/body button, else the dialog itself.
    const pick = (): HTMLElement | null => {
      // An element marked data-autofocus wins first, so the choice does not depend on effect
      // timing: under React StrictMode (dev) the effect runs twice and the first cleanup moved
      // focus back to the opener, so "Delete this plan?" opened on Delete there (RC11-9).
      const marked = box.querySelector<HTMLElement>("[data-autofocus]:not([disabled])");
      if (marked) return marked;
      if (box.contains(document.activeElement) && document.activeElement !== box) return document.activeElement as HTMLElement;
      const field = box.querySelector<HTMLElement>(FIRST_FIELD);
      if (field) return field;
      const action = box.querySelector<HTMLElement>(".ws-modal-body button:not([disabled]), .ws-modal-footer button:not([disabled])");
      return action ?? box.querySelector<HTMLElement>(FOCUSABLE) ?? box;
    };
    pick()?.focus();
    return () => {
      // Back to the opener, if it is still on the page and can take focus. A button that was
      // disabled while the dialog loaded leaves focus on <body>, which is no opener at all
      // (review RC7-7): then the dialog's returnFocusTo is used.
      const usable = opener && opener.isConnected && opener !== document.body && opener !== document.documentElement
        && !(opener as HTMLButtonElement).disabled;
      if (usable) opener.focus();
      else returnFocusTo?.current?.focus();
    };
    // Only on open/close: the dialog's content may re-render while it is open.
  }, []);

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement> | KeyboardEvent) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      event.preventDefault();
      closeRef.current();
      return;
    }
    if (event.key !== "Tab") return;
    const box = ref.current;
    if (!box) return;
    const items = Array.from(box.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
      (el) => el.offsetParent !== null || el === document.activeElement
    );
    if (!items.length) {
      event.preventDefault();
      box.focus();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === box || !box.contains(active))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (active === last || !box.contains(active))) {
      event.preventDefault();
      first.focus();
    }
  };

  // Focus can leave the box without a key: a Save button that disables itself while saving, or a
  // click on the backdrop. Then the box gets no keys, so the topmost dialog takes them here.
  const keyRef = useRef(onKeyDown);
  keyRef.current = onKeyDown;
  useEffect(() => {
    const onDocKey = (event: KeyboardEvent) => {
      const box = ref.current;
      if (event.defaultPrevented || !box || box.contains(document.activeElement)) return;
      if (Array.from(document.querySelectorAll('[aria-modal="true"]')).pop() === box) keyRef.current(event);
    };
    document.addEventListener("keydown", onDocKey);
    return () => document.removeEventListener("keydown", onDocKey);
  }, []);

  return (
    <div
      className="ws-modal-backdrop"
      onMouseDown={(event) => {
        if (closeOnBackdrop && event.target === event.currentTarget) closeRef.current();
      }}
    >
      <div
        ref={ref}
        className={className}
        role={role}
        aria-modal="true"
        aria-labelledby={labelledBy}
        aria-label={label}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        {children}
      </div>
    </div>
  );
}
