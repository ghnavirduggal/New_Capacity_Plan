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
  confirmLabel,
  tone = "danger",
  busy = false,
  onConfirm,
  onCancel
}: {
  title: string;
  body: string;
  confirmLabel: string;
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
      </div>
      <div className="ws-modal-footer">
        <button type="button" className="btn btn-light" onClick={onCancel} data-autofocus>
          Cancel
        </button>
        <button type="button" className={tone === "danger" ? "btn btn-danger" : "btn btn-primary"} onClick={onConfirm} disabled={busy}>
          {confirmLabel}
        </button>
      </div>
    </Modal>
  );
}
