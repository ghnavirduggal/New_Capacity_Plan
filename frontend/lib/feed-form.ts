/** What the feed form on Admin › Feeds & API keys sends (B13-19, B13-20). */

/** "source column = field" per line. A line that cannot be read is reported, never dropped. */
export function parseMapping(text: string): { mapping: Record<string, string>; errors: string[] } {
  const mapping: Record<string, string> = {};
  const errors: string[] = [];
  text.split("\n").forEach((line, i) => {
    if (!line.trim()) return;
    const [k, ...rest] = line.split("=");
    const field = rest.join("=").trim();
    if (k.trim() && field) mapping[k.trim()] = field;
    else errors.push(`line ${i + 1}`);
  });
  return { mapping, errors };
}

type Credentials = { auth_type: string; token: string; username: string; password: string; header: string; value: string };

/** The credentials typed in the form, or null to keep the saved ones. A half-filled pair is sent,
 *  so the API names what is missing instead of the change being ignored. */
export function feedCredentials(d: Credentials): Record<string, string> | null {
  const creds: Record<string, string> | null = d.auth_type === "bearer" ? { token: d.token }
    : d.auth_type === "basic" ? { username: d.username, password: d.password }
    : d.auth_type === "header" ? { header: d.header, value: d.value } : null;
  return creds && Object.values(creds).some(Boolean) ? creds : null;
}
