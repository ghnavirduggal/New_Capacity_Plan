"use client";

import Modal from "./Modal";

/**
 * A yes/no question before a hard-to-undo action (RC11-9). It opens on Cancel, so Enter never
 * confirms by accident (the browser's window.confirm focused OK), and the action button is red
 * for a destructive action.
 */
export default function ConfirmDialog({
  title,
  body,
  lines = [],
  confirmLabel,
  cancelLabel = "Cancel",
  tone = "danger",
  busy = false,
  onConfirm,
  onCancel
}: {
  title: string;
  body: string;
  /** Rows the question is about, listed under it. */
  lines?: string[];
  confirmLabel: string;
  cancelLabel?: string;
  tone?: "danger" | "primary";
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Modal className="ws-modal ws-modal-sm" role="alertdialog" onClose={onCancel}>
      <div className="ws-modal-header">
        <h3>{title}</h3>
      </div>
      <div className="ws-modal-body">
        <p style={{ margin: 0 }}>{body}</p>
        {lines.length ? <ul className="confirm-lines">{lines.map((l) => <li key={l}>{l}</li>)}</ul> : null}
      </div>
      <div className="ws-modal-footer">
        <button type="button" className="btn btn-light" onClick={onCancel} data-autofocus>
          {cancelLabel}
        </button>
        <button type="button" className={tone === "danger" ? "btn btn-danger" : "btn btn-primary"} onClick={onConfirm} disabled={busy}>
          {confirmLabel}
        </button>
      </div>
    </Modal>
  );
}
