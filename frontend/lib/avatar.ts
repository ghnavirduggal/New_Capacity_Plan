/**
 * Initials avatar rendered locally as an SVG data URI. Replaces the external
 * ui-avatars.com service, which received employee names in the URL (a privacy
 * leak) and is blocked by the Content-Security-Policy anyway.
 */
const PALETTE = ["#1d4ed8", "#0f766e", "#7c3aed", "#b45309", "#be123c", "#0369a1", "#4d7c0f"];

export function initialsAvatar(name?: string): string {
  const clean = String(name || "User").trim() || "User";
  const initials = clean
    .split(/\s+/)
    .map((part) => (part.match(/[\p{L}\p{N}]/u)?.[0] ?? "").toLocaleUpperCase())
    .filter(Boolean)
    .slice(0, 2)
    .join("") || "U";
  let hash = 0;
  for (const ch of clean) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  const bg = PALETTE[hash % PALETTE.length];
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" rx="32" fill="${bg}"/><text x="50%" y="50%" dy=".35em" text-anchor="middle" font-family="Arial,sans-serif" font-size="26" fill="#fff">${initials}</text></svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}
