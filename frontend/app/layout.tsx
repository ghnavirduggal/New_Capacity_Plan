import type { ReactNode } from "react";
import { headers } from "next/headers";
import AuthGate from "./_components/AuthGate";
import { GlobalLoaderProvider } from "./_components/GlobalLoader";
import ToastProvider from "./_components/ToastProvider";
import "@fontsource-variable/inter";
import "@fontsource-variable/space-grotesk";
import "./globals.css";

// Applies the saved theme before first paint (no flash). Static text, allowed
// by the CSP through the per-request nonce.
const THEME_BOOT = `(function(){try{var t=localStorage.getItem("cap.theme")||"light";if(t==="system"){t=matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";}document.documentElement.setAttribute("data-theme",t);}catch(e){}})();`;

export const metadata = {
  // No title here: it would replace the page's own one (AppShell) after a direct load.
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
  const nonce = (await headers()).get("x-nonce") ?? undefined;
  return (
    <html lang="en" data-theme="light" suppressHydrationWarning>
      <head>
        <script nonce={nonce} dangerouslySetInnerHTML={{ __html: THEME_BOOT }} />
      </head>
      <body>
        <a className="skip-link" href="#main-content">
          Skip to main content
        </a>
        <GlobalLoaderProvider>
          <ToastProvider>
            <AuthGate>{children}</AuthGate>
          </ToastProvider>
        </GlobalLoaderProvider>
      </body>
    </html>
  );
}
