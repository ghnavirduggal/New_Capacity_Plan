/**
 * What an error message may show when the response was not the API's JSON {detail}.
 *
 * Something in front of the API (nginx, a corporate proxy or load balancer) can answer an API
 * call itself with an HTML page: too large an upload (413), the web server restarting (502/503)
 * or too slow (504). That page must never appear inside an error toast (review RC7-1); the user
 * gets a plain sentence for the status instead. Short plain text is kept.
 */
export function plainErrorText(status: number, body: string, fallback: string): string {
  const text = (body || "").trim();
  const looksLikeMarkup = /<\s*(!doctype|html|head|body|title|center|h1|hr|p|div)\b/i.test(text) || text.startsWith("<");
  if (text && !looksLikeMarkup && text.length <= 300) return text;
  if (status === 413) return "The upload is too large (the limit is 25 MB). Split the file or upload fewer rows at once.";
  if (status === 502 || status === 503 || status === 504) return "The service is not available right now. Please try again in a moment.";
  if (status === 429) return "Too many requests at once. Please wait a moment and try again.";
  return fallback;
}
