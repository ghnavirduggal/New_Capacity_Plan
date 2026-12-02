import type { ReactNode } from "react";
import { headers } from "next/headers";
import AuthGate from "./_components/AuthGate";
import { GlobalLoaderProvider } from "./_components/GlobalLoader";
import ToastProvider from "./_components/ToastProvider";
import "./globals.css";

export const metadata = {
  title: "CAP-CONNECT",
  description: "Capacity planning",
  icons: {
    icon: [{ url: "/assets/icon.png", type: "image/png" }],
    shortcut: ["/assets/icon.png"],
    apple: ["/assets/icon.png"]
  }
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  // Reading request headers makes every page render per request, so Next.js
  // stamps its scripts with the CSP nonce generated in proxy.ts.
  await headers();
  return (
    <html lang="en">
      <body>
        <GlobalLoaderProvider>
          <ToastProvider>
            <AuthGate>{children}</AuthGate>
          </ToastProvider>
        </GlobalLoaderProvider>
      </body>
    </html>
  );
}
