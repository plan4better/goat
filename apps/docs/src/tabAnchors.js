import ExecutionEnvironment from "@docusaurus/ExecutionEnvironment";

// A heading inside a tab that is not selected is hidden, so a link to it (from
// "On this page" or another page) would scroll nowhere. This opens the tab
// that holds the target and scrolls to it.
function revealHash() {
  const id = decodeURIComponent(window.location.hash.slice(1));
  const target = id && document.getElementById(id);
  const panel = target && target.closest('[role="tabpanel"][hidden]');
  if (!panel) return;
  const container = panel.closest(".tabs-container");
  const panels = [...container.querySelectorAll(':scope > div > [role="tabpanel"]')];
  const tabs = container.querySelectorAll(':scope > [role="tablist"] > [role="tab"]');
  tabs[panels.indexOf(panel)]?.click();
  requestAnimationFrame(() => target.scrollIntoView());
}

if (ExecutionEnvironment.canUseDOM) {
  window.addEventListener("hashchange", revealHash);
}

export function onRouteDidUpdate() {
  // After the new page has rendered.
  setTimeout(revealHash, 0);
}
