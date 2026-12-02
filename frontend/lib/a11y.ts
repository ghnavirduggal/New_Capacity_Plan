/**
 * Accessibility safety net for markup that shows a visual caption above a
 * control instead of a <label for=…>:
 *   <div><div class="label">Shrinkage %</div><input …/></div>
 * Screen readers would announce such fields without a name. This gives every
 * unnamed input/select/textarea an aria-label from the nearest caption, names
 * icon-only buttons from their title, and makes horizontally scrollable
 * regions keyboard-focusable. It only fills gaps; it never overrides an
 * existing accessible name.
 */
const FIELD = "input:not([type=hidden]):not([type=checkbox]):not([type=radio]), select, textarea";
const SCROLLERS = ".table-wrap, .home-activity-list, .ops-scope-table";

function hasName(el: Element): boolean {
  if (el.getAttribute("aria-label") || el.getAttribute("aria-labelledby")) return true;
  const id = el.getAttribute("id");
  if (id && el.ownerDocument.querySelector(`label[for="${CSS.escape(id)}"]`)) return true;
  return Boolean(el.closest("label"));
}

function captionFor(el: Element): string {
  // Walk up a few levels looking for a preceding caption element.
  let node: Element | null = el;
  for (let depth = 0; node && depth < 3; depth += 1) {
    let sib = node.previousElementSibling;
    while (sib) {
      if (sib.matches(".label, label, .field-label, span.label")) return (sib.textContent || "").trim();
      if (sib.matches(FIELD)) break;
      sib = sib.previousElementSibling;
    }
    node = node.parentElement;
  }
  const ph = el.getAttribute("placeholder") || el.getAttribute("title");
  if (ph) return ph.trim();
  if (el.matches("input[type=file]")) {
    // Name an upload control after the section it sits in.
    const head = el.closest("section, .section, .upload-box, .budget-card")?.querySelector("h1, h2, h3, h4, h5, .ghanii, .label, .section-title");
    const t = (head?.textContent || "").trim();
    return t ? `Upload file: ${t}` : "Upload file";
  }
  return "";
}

export function fillAccessibleNames(root: ParentNode = document) {
  root.querySelectorAll(FIELD).forEach((el) => {
    if (hasName(el)) return;
    const text = captionFor(el);
    if (text) el.setAttribute("aria-label", text.slice(0, 120));
  });
  root.querySelectorAll("button").forEach((btn) => {
    if ((btn.textContent || "").trim() || btn.getAttribute("aria-label")) return;
    const title = btn.getAttribute("title") || btn.querySelector("[title]")?.getAttribute("title") || "";
    if (title) btn.setAttribute("aria-label", title);
  });
  // Clickable <div class="tab"> controls: expose as tabs and make them
  // reachable and operable from the keyboard (Enter / Space).
  root.querySelectorAll<HTMLElement>("div.tab, span.tab").forEach((tab) => {
    if (tab.dataset.a11yTab) return;
    tab.dataset.a11yTab = "1";
    if (!tab.getAttribute("role")) tab.setAttribute("role", "tab");
    if (!tab.hasAttribute("tabindex")) tab.tabIndex = 0;
    tab.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        tab.click();
      }
    });
  });
  // Only the class-driven div tabs adopted above; real tab components manage aria-selected themselves.
  root.querySelectorAll<HTMLElement>("[data-a11y-tab]").forEach((tab) => {
    tab.setAttribute("aria-selected", tab.classList.contains("active") ? "true" : "false");
  });
  root.querySelectorAll(".tabs").forEach((list) => {
    if (list.querySelector("[role=tab]") && !list.getAttribute("role")) list.setAttribute("role", "tablist");
  });
  root.querySelectorAll(SCROLLERS).forEach((el) => {
    const box = el as HTMLElement;
    if (box.scrollWidth > box.clientWidth + 1 || box.scrollHeight > box.clientHeight + 1) {
      if (!box.hasAttribute("tabindex")) box.setAttribute("tabindex", "0");
      if (!box.getAttribute("role")) box.setAttribute("role", "region");
      if (!box.getAttribute("aria-label")) box.setAttribute("aria-label", "Scrollable table");
    }
  });
}

export function watchAccessibleNames(): () => void {
  let queued = false;
  const run = () => {
    queued = false;
    fillAccessibleNames();
  };
  const obs = new MutationObserver(() => {
    if (!queued) {
      queued = true;
      requestAnimationFrame(run);
    }
  });
  obs.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
  run();
  return () => obs.disconnect();
}
