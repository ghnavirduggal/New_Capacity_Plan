// /api/* is proxied to the API by app/api/[...path]/route.ts, which reads
// BACKEND_URL at runtime (rewrites would fix the address at build time).
/** @type {import('next').NextConfig} */
const nextConfig = {
  // next dev must not write upgrade instructions into the tracked AGENTS.md (RC8-8): agent
  // instructions stay human-authored, and CI fails if a build changes a tracked file.
  experimental: { agentUpgrade: false },
  reactStrictMode: true,
  poweredByHeader: false,
  productionBrowserSourceMaps: false,
  output: "standalone",
  async headers() {
    // CSP (with a per-request nonce) is set in proxy.ts; these are static.
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=()" },
          { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
          ...(process.env.NODE_ENV === "production"
            ? [{ key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" }]
            : [])
        ]
      }
    ];
  }
};

module.exports = nextConfig;
