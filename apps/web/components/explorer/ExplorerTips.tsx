/**
 * The Explorer's one-off tips (lib/explorer/tips): a bubble in GOAT's dark
 * grey, as the edit bar's hints, pointing at a part of the Explorer the first
 * time it shows, with Got it. One at a time, in the list's order; none while
 * a menu is open, nor over a dialog unless the part is in it (the
 * Scheduler's). Only Got it dismisses it for good: the user may be working
 * on the map around it, and a click there is not an answer. Leaving the
 * Explorer, or its part going (a panel closed), puts it away till next time.
 */
import { Box, Button, Popper, type PopperProps, Typography } from "@mui/material";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { TIPS, type Tip, markTipSeen, onTipsChange, seenTips, tipKey } from "@/lib/explorer/tips";

import { useExplorer } from "@/components/explorer/ExplorerContext";
import { GOAT_GREY_FILL } from "@/components/explorer/edit/ToolHint";

type PopperInstance = NonNullable<
  Extract<NonNullable<PopperProps["popperRef"]>, { current: unknown }>["current"]
>;

/** How often the page is looked over for a part to point at, in ms: cheap,
 * and soon enough after a panel opens. */
const LOOK_MS = 700;
/** How long after the Explorer has loaded the first tip shows, in ms: the
 * map seen first, then the tip. */
const SETTLE_MS = 5000;
/** How long after a tip is dismissed the next may show, in ms: one at a
 * time, with room to try what it said. */
const GAP_MS = 5000;

/** Shown and in view: not in a hidden tab, not scrolled out of sight. */
function inView(el: HTMLElement): boolean {
  const r = el.getBoundingClientRect();
  if (!r.width || !r.height) return false;
  if (!(r.bottom > 0 && r.right > 0 && r.top < window.innerHeight && r.left < window.innerWidth))
    return false;
  // Nor out of sight in a panel or dialog that scrolls or clips it.
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const { overflowX, overflowY } = getComputedStyle(p);
    if (overflowX === "visible" && overflowY === "visible") continue;
    const c = p.getBoundingClientRect();
    if (r.bottom <= c.top || r.top >= c.bottom || r.right <= c.left || r.left >= c.right) return false;
  }
  return true;
}

/** A menu, popover or list open (one kept in the page while closed is
 * hidden, and does not count). */
function menuOpen(): boolean {
  return [...document.querySelectorAll(".MuiMenu-root, .MuiPopover-root, .MuiAutocomplete-popper")].some(
    (m) => m.getClientRects().length > 0 && getComputedStyle(m).visibility !== "hidden"
  );
}

/** Every tip dismissed in this browser: nothing left to look for. */
const allSeen = () => {
  const seen = seenTips();
  return TIPS.every((tip) => seen.has(tip.id));
};

export function ExplorerTips() {
  const { t } = useTranslation("common");
  // Not while the Explorer loads: its panels come in bit by bit, and the
  // first to show would take the first tip whatever its place in the list.
  const { complete } = useExplorer();
  const [shown, setShown] = useState<{ tip: Tip; el: HTMLElement } | null>(null);
  const shownNow = useRef(shown);
  shownNow.current = shown;
  const [arrow, setArrow] = useState<HTMLElement | null>(null);
  // The popper's own instance (MUI's type for it), to place it again.
  const popper = useRef<PopperInstance | null>(null);
  const [done, setDone] = useState(allSeen);
  useEffect(() => onTipsChange(() => setDone(allSeen())), []);
  // When the last tip was dismissed: the next waits GAP_MS after it.
  const dismissedAt = useRef(0);

  useEffect(() => {
    if (!complete || done) return;
    let seen = seenTips();
    const look = () => {
      const now = shownNow.current;
      const dialogs = [...document.querySelectorAll(".MuiDialog-root")];
      // A menu open (the user is choosing, not reading), or a dialog over
      // the part: the tip steps aside, offered again after.
      const covered = (el: HTMLElement) => dialogs.length > 0 && !dialogs.some((d) => d.contains(el));
      if (menuOpen()) {
        if (now) setShown(null);
        return;
      }
      if (now && document.body.contains(now.el) && inView(now.el) && !covered(now.el)) {
        // Where its part is now: it may have moved without a scroll.
        popper.current?.update();
        return;
      }
      if (!now && Date.now() - dismissedAt.current < GAP_MS) return;
      for (const tip of TIPS) {
        if (seen.has(tip.id)) continue;
        const el = document.querySelector<HTMLElement>(`[data-tip="${tip.id}"]`);
        if (!el || !inView(el) || covered(el)) continue;
        setShown({ tip, el });
        return;
      }
      setShown(null);
    };
    // Not before the Explorer has settled: what shows first (the left
    // panel) is offered first, in the list's order.
    let timer = 0;
    const start = window.setTimeout(() => {
      look();
      timer = window.setInterval(look, LOOK_MS);
    }, SETTLE_MS);
    const off = onTipsChange(() => {
      seen = seenTips();
      look();
    });
    return () => {
      window.clearTimeout(start);
      window.clearInterval(timer);
      off();
    };
  }, [complete, done]);

  const modifiers = useMemo(
    () => [
      { name: "offset", options: { offset: [0, 12] } },
      // Kept off the bubble's rounded corners.
      { name: "arrow", enabled: true, options: { element: arrow, padding: 14 } },
      { name: "preventOverflow", options: { padding: 8 } },
    ],
    [arrow]
  );

  const dismiss = () => {
    if (!shown) return;
    dismissedAt.current = Date.now();
    markTipSeen(shown.tip.id);
    setShown(null);
  };

  if (!shown) return null;
  const { tip, el } = shown;
  return (
    <Popper
      open
      anchorEl={el}
      placement={tip.placement}
      // Over the panels, and over the dialog of a tip that is in one.
      sx={{ zIndex: (theme) => theme.zIndex.tooltip }}
      popperRef={popper}
      modifiers={modifiers}>
      {/* Said as it appears, as a status: it asks nothing of the user. */}
      <Box
        role="status"
        aria-live="polite"
        sx={{
          position: "relative",
          maxWidth: 280,
          px: "12px",
          pt: "12px",
          pb: "8px",
          borderRadius: "12px",
          ...GOAT_GREY_FILL,
          boxShadow: "rgba(0, 0, 0, 0.2) 0px 0px 10px",
          // The arrow, on the side towards the part, as the popper places it.
          "[data-popper-placement^='right'] &  .tip-arrow": { left: -5 },
          "[data-popper-placement^='left'] & .tip-arrow": { right: -5 },
          "[data-popper-placement^='top'] & .tip-arrow": { bottom: -5 },
          "[data-popper-placement^='bottom'] & .tip-arrow": { top: -5 },
        }}>
        {/* The pointer: placed by the popper (which moves the element
            itself), drawn by a square turned inside it, its tip rounded. */}
        <Box
          ref={setArrow}
          className="tip-arrow"
          sx={{
            position: "absolute",
            width: 10,
            height: 10,
            "&::before": {
              content: '""',
              position: "absolute",
              inset: 0,
              transform: "rotate(45deg)",
              borderRadius: "2px",
              ...GOAT_GREY_FILL,
            },
          }}
        />
        <Typography variant="body2" fontWeight={700} color="inherit">
          {t(tipKey(tip.id, "title"))}
        </Typography>
        <Typography variant="caption" color="inherit" display="block" sx={{ mt: 0.5, lineHeight: 1.5 }}>
          {t(tipKey(tip.id, "body"))}
        </Typography>
        <Box sx={{ display: "flex", justifyContent: "flex-end", mt: 0.5 }}>
          <Button size="small" onClick={dismiss} sx={{ color: "inherit", fontWeight: 700, minWidth: 0 }}>
            {t("explorer_tip_got_it")}
          </Button>
        </Box>
      </Box>
    </Popper>
  );
}
