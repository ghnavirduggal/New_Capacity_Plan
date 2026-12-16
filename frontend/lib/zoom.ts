/**
 * The app is drawn with CSS `zoom` (html { zoom: var(--ui-zoom) }). Mouse
 * positions (clientX/Y) and getBoundingClientRect() are in on-screen pixels,
 * but SVG coordinates, `left`/`top` styles and offsetWidth are in the element's
 * own CSS pixels, which are smaller or larger by the zoom. Mixing the two puts
 * a hover cursor or tooltip further off the further it is from the edge.
 * These helpers convert screen pixels into the element's CSS pixels.
 */

/** On-screen pixels per CSS pixel for this element (1 when nothing is zoomed). */
export function zoomOf(el: Element | null | undefined): number {
  if (!el) return 1;
  const layout = (el as HTMLElement).offsetWidth ?? 0;
  const shown = el.getBoundingClientRect().width;
  if (!layout || !shown) return 1;
  const z = shown / layout;
  return Number.isFinite(z) && z > 0 ? z : 1;
}

/** A mouse position relative to the element's top-left corner, in its CSS pixels. */
export function localPoint(el: Element, clientX: number, clientY: number): { x: number; y: number; width: number; height: number } {
  const rect = el.getBoundingClientRect();
  const z = zoomOf(el);
  return { x: (clientX - rect.left) / z, y: (clientY - rect.top) / z, width: rect.width / z, height: rect.height / z };
}

/**
 * Where to put a position: fixed element over a screen rectangle, in the CSS
 * pixels a fixed element inside the zoomed page uses.
 */
export function fixedPoint(screenX: number, screenY: number): { x: number; y: number } {
  const z = typeof document === "undefined" ? 1 : zoomOf(document.body);
  return { x: screenX / z, y: screenY / z };
}
