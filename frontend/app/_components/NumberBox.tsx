"use client";

import { useState, type InputHTMLAttributes } from "react";

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "onBlur" | "type"> & {
  value: number;
  onValue: (value: number) => void;
  /** Report the number when the box is left, not at each key: "1" on the way to "10" is not a value. */
  onLeave?: boolean;
};

/** A number box that is never read as 0 because it is empty: left empty, it shows the last number again. */
export default function NumberBox({ value, onValue, onLeave = false, ...rest }: Props) {
  const [text, setText] = useState<string | null>(null);        // null: not being typed in
  const report = (t: string | null) => {
    if (t !== null && t.trim() !== "" && Number.isFinite(Number(t))) onValue(Number(t));
  };
  return (
    <input {...rest} type="number" value={text ?? (Number.isFinite(value) ? String(value) : "")}
      onChange={(event) => {
        setText(event.target.value);
        if (!onLeave) report(event.target.value);
      }}
      onBlur={() => {
        if (onLeave) report(text);
        setText(null);
      }} />
  );
}
