/**
 * Safely parse a Fetch Response as JSON, returning a fallback object on empty
 * or non-JSON bodies (such as 502 HTML error pages from a restarting proxy).
 */
export async function parseJsonSafe(res) {
  const text = await res.text();
  if (!text) return {};
  try {
    return JSON.parse(text);
  } catch {
    return { detail: text.replace(/<[^>]+>/g, ' ').trim().slice(0, 200) || `HTTP ${res.status}` };
  }
}
