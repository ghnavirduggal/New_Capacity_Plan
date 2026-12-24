"use client";

import { useEffect, useState } from "react";
import { sessionSecondsLeft, signInAgain } from "../../lib/auth";
import { sessionNotice } from "../../lib/session-notice";

/** Warns a few minutes before the sign-in ends, when it could not be renewed by itself. */
export default function SessionNotice() {
  const [text, setText] = useState<string | null>(null);
  useEffect(() => {
    const check = () => setText(sessionNotice(sessionSecondsLeft()));
    check();
    const timer = window.setInterval(check, 15_000);
    return () => window.clearInterval(timer);
  }, []);
  return (
    <div role="alert" className={text ? "session-notice" : undefined}>
      {text ? (
        <>
          <span>{text}</span>
          <button type="button" className="btn btn-primary btn-sm" onClick={() => void signInAgain()}>Sign in again</button>
        </>
      ) : null}
    </div>
  );
}
