"use client";

/**
 * The one way a list is searched, filtered and sorted: a `SearchField`, a Filter pill opening the screen's groups
 * of choices (each a single choice or a multiple one, with optional counts) with the active count on the pill,
 * the active choices as removable chips under the search, and the shared `SortMenu`. Each screen passes its groups
 * and sort options as configuration; `ListToolbar` lays the pieces out in one row, and a screen with a toolbar of
 * its own (the Content page) places `FilterMenu` and `FilterChips` itself.
 */
import {
  Box,
  Checkbox,
  Chip,
  Divider,
  FormControlLabel,
  Link,
  Radio,
  RadioGroup,
  Skeleton,
  Stack,
  Typography,
  useTheme,
} from "@mui/material";
import type { KeyboardEvent, ReactElement, ReactNode } from "react";
import { Fragment, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, ICON_SIZE, Icon } from "@p4b/ui/components/Icon";

import { ArrowPopper } from "@/components/ArrowPoper";
import PopoverPaper from "@/components/common/PopoverPaper";
import SearchField, { type SearchFieldProps } from "@/components/common/SearchField";
import SortMenu, { type SortOption } from "@/components/dashboard/common/SortMenu";
import ToolPill from "@/components/dashboard/common/ToolPill";

export interface FilterOption {
  value: string;
  /** The choice's name: its row and its chip, and what a group's search matches. */
  label: string;
  /** Drawn in place of the label in the row and the chip (a category's coloured tag). */
  display?: ReactNode;
  icon?: ICON_NAME | ReactElement;
  /** How many items the choice holds, at the row's end. */
  count?: number | string;
}

interface FilterGroupBase {
  id: string;
  label: string;
  options: FilterOption[];
  /** A line under the group's choices saying more about them. */
  note?: string;
  /** The choices are on their way: placeholder rows stand in while there are none yet. */
  loading?: boolean;
}

/** One choice of several (radio rows). */
export interface SingleFilterGroup extends FilterGroupBase {
  multiple?: false;
  value: string;
  /** The choice that narrows nothing ("All"): not counted, no chip, and what clearing goes back to. */
  neutral: string;
  onChange: (value: string) => void;
}

/** Any number of choices (checkbox rows); none ticked narrows nothing. */
export interface MultipleFilterGroup extends FilterGroupBase {
  multiple: true;
  value: string[];
  onChange: (value: string[]) => void;
  /** Every choice ticked narrows nothing instead (the Content page's types): not counted and no chip then, and
   * clearing ticks them all. */
  allMeansNone?: boolean;
  /** One chip for the whole group, naming its first two choices and counting the rest; removing it clears the
   * group. Without it, one chip per choice. */
  summaryChip?: boolean;
  /** The choices shown before "Show all". */
  visible?: number;
  /** A search over the choices from this many on. */
  searchFrom?: number;
}

export type FilterGroup = SingleFilterGroup | MultipleFilterGroup;

/** The choices of a group that narrow the list. */
export const activeValues = (group: FilterGroup): string[] => {
  if (!group.multiple) return group.value === group.neutral ? [] : [group.value];
  if (group.allMeansNone && group.value.length === group.options.length) return [];
  return group.value;
};

/** What the Filter pill's badge counts: one per choice that narrows the list. */
export const activeFilterCount = (groups: FilterGroup[]): number =>
  groups.reduce((sum, group) => sum + activeValues(group).length, 0);

const clearGroup = (group: FilterGroup) => {
  if (!group.multiple) group.onChange(group.neutral);
  else group.onChange(group.allMeansNone ? group.options.map((option) => option.value) : []);
};

/** The height a long group's choices scroll in once expanded or searched, in spacing units. */
const EXPANDED_ROWS_HEIGHT = 60;
/** Rows standing in for choices on their way. */
const SKELETON_ROWS = 3;

const OptionIcon = ({ icon }: { icon: FilterOption["icon"] }) =>
  icon ? (
    <Box component="span" sx={{ display: "flex", flexShrink: 0, color: "text.secondary" }}>
      {typeof icon === "string" ? (
        <Icon iconName={icon} style={{ fontSize: ICON_SIZE.medium }} htmlColor="inherit" />
      ) : (
        icon
      )}
    </Box>
  ) : null;

/** One choice: its control, icon and name in one label, and its count beside it. */
const OptionRow = ({ option, control }: { option: FilterOption; control: ReactElement }) => (
  <Box
    sx={{
      display: "flex",
      alignItems: "center",
      gap: 1.5,
      pr: 3,
      "&:hover": { backgroundColor: "action.hover" },
    }}>
    <FormControlLabel
      value={option.value}
      control={control}
      sx={{ display: "flex", flex: 1, minWidth: 0, mx: 0, pl: 1.5 }}
      label={
        <Stack direction="row" alignItems="center" spacing={2} sx={{ minWidth: 0 }}>
          <OptionIcon icon={option.icon} />
          {option.display ?? (
            <Typography variant="body2" color="text.primary" noWrap>
              {option.label}
            </Typography>
          )}
        </Stack>
      }
    />
    {option.count !== undefined && (
      <Typography variant="caption" color="text.secondary">
        {option.count}
      </Typography>
    )}
  </Box>
);

const GroupHeading = ({ children, action }: { children: string; action?: ReactNode }) => (
  <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ px: 3, pt: 1.5, pb: 1 }}>
    <Typography
      component="div"
      variant="caption"
      fontWeight="fontWeightBold"
      color="text.secondary"
      sx={{ textTransform: "uppercase" }}>
      {children}
    </Typography>
    {action}
  </Stack>
);

const MultipleChoices = ({ group }: { group: MultipleFilterGroup }) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  const searchable = group.searchFrom !== undefined && group.options.length >= group.searchFrom;
  const needle = query.trim().toLowerCase();
  // A ticked choice survives the search: a filter you cannot see is a filter you cannot untick.
  const matching = needle
    ? group.options.filter(
        (option) => option.label.toLowerCase().includes(needle) || group.value.includes(option.value)
      )
    : group.options;
  const limited = group.visible !== undefined && !expanded && !needle;
  const listed = limited ? matching.slice(0, group.visible) : matching;
  const scrolls = group.visible !== undefined && (expanded || !!needle);
  const toggle = (value: string) =>
    group.onChange(
      group.value.includes(value) ? group.value.filter((entry) => entry !== value) : [...group.value, value]
    );

  return (
    <>
      {searchable && (
        <Box sx={{ px: 2.5, pb: 2 }}>
          <SearchField
            size="compact"
            value={query}
            onChange={setQuery}
            placeholder={t("catalog_filter_values")}
            fullWidth
          />
        </Box>
      )}
      <Box
        sx={
          scrolls
            ? {
                maxHeight: theme.spacing(EXPANDED_ROWS_HEIGHT),
                overflowY: "auto",
                // Hairlines say "there is more" without a label.
                borderTop: `1px solid ${theme.palette.divider}`,
                borderBottom: `1px solid ${theme.palette.divider}`,
              }
            : undefined
        }>
        {listed.map((option) => {
          const checked = group.value.includes(option.value);
          return (
            <OptionRow
              key={option.value}
              option={option}
              control={<Checkbox size="small" checked={checked} onChange={() => toggle(option.value)} />}
            />
          );
        })}
        {needle && listed.length === 0 && (
          <Typography variant="caption" color="text.secondary" component="div" sx={{ px: 4, py: 1 }}>
            {t("no_results")}
          </Typography>
        )}
      </Box>
      {group.visible !== undefined && !needle && matching.length > group.visible && (
        <Link
          component="button"
          underline="none"
          typography="body2"
          color="primary.main"
          onClick={() => setExpanded((previous) => !previous)}
          sx={{ display: "block", px: 4, pt: 1.5 }}>
          {expanded ? t("show_less") : t("show_all")}
        </Link>
      )}
    </>
  );
};

const GroupSection = ({ group, action }: { group: FilterGroup; action?: ReactNode }) => (
  <Box role="group" aria-label={group.label} sx={{ pb: 1 }}>
    <GroupHeading action={action}>{group.label}</GroupHeading>
    {group.loading && group.options.length === 0 ? (
      <Box sx={{ px: 3 }}>
        {Array.from({ length: SKELETON_ROWS }, (_, index) => (
          <Skeleton key={index} sx={{ height: (theme) => theme.spacing(6.5) }} />
        ))}
      </Box>
    ) : group.multiple ? (
      <MultipleChoices group={group} />
    ) : (
      <RadioGroup value={group.value} onChange={(_, value) => group.onChange(value)}>
        {group.options.map((option) => (
          <OptionRow key={option.value} option={option} control={<Radio size="small" />} />
        ))}
      </RadioGroup>
    )}
    {group.note && (
      <Typography variant="caption" color="text.secondary" component="div" sx={{ px: 4, pt: 1 }}>
        {group.note}
      </Typography>
    )}
  </Box>
);

export interface FilterMenuProps {
  groups: FilterGroup[];
  /** Clears every group at once. By default each group goes back to its neutral choice; a screen whose groups
   * share one state object passes its own, as one change. */
  onClear?: () => void;
  /** Phone layout: the pill keeps only its glyph. */
  iconOnly?: boolean;
  /** Draw the choices in place (the default, which keeps them inside a dialog's focus) or in a portal (a narrow
   * map panel that would clip them). */
  disablePortal?: boolean;
}

/** The Filter pill and its popover of groups. Choices apply as they are ticked; Escape closes the popover first,
 * before the dialog around it. */
export const FilterMenu = ({ groups, onClear, iconOnly, disablePortal = true }: FilterMenuProps) => {
  const { t } = useTranslation("common");
  const [open, setOpen] = useState(false);
  // Wraps the pill and its popover, so one Escape handler hears a key from either; a portal's events reach it
  // through React too.
  const container = useRef<HTMLDivElement>(null);
  const count = activeFilterCount(groups);

  const closeOnEscape = (event: KeyboardEvent) => {
    if (!open || event.key !== "Escape") return;
    event.stopPropagation();
    setOpen(false);
    container.current?.querySelector("button")?.focus();
  };

  const clearAll = () => {
    if (onClear) onClear();
    else groups.forEach(clearGroup);
  };

  return (
    <Box ref={container} onKeyDown={closeOnEscape} sx={{ display: "contents" }}>
      <ArrowPopper
        open={open}
        placement="bottom-end"
        onClose={() => setOpen(false)}
        arrow={false}
        disablePortal={disablePortal}
        content={
          <PopoverPaper
            sx={{
              minWidth: (theme) => theme.spacing(58),
              maxWidth: (theme) => theme.spacing(85),
              maxHeight: "70vh",
              overflowY: "auto",
              py: 1,
            }}>
            {groups.map((group, index) => (
              <Fragment key={group.id}>
                {index > 0 && <Divider sx={{ my: 1 }} />}
                <GroupSection
                  group={group}
                  action={
                    index === 0 && count > 0 ? (
                      <Link
                        component="button"
                        underline="none"
                        typography="body2"
                        color="primary.main"
                        onClick={clearAll}>
                        {t("clear_all")}
                      </Link>
                    ) : undefined
                  }
                />
              </Fragment>
            ))}
          </PopoverPaper>
        }>
        <ToolPill
          icon={ICON_NAME.FILTER}
          label={t("filter")}
          chevron
          active={open || count > 0}
          badge={count > 0 ? count : undefined}
          iconOnly={iconOnly}
          onClick={() => setOpen((previous) => !previous)}
        />
      </ArrowPopper>
    </Box>
  );
};

interface ChipItem {
  key: string;
  label: ReactNode;
  icon?: FilterOption["icon"];
  onRemove: () => void;
}

const chipsOf = (groups: FilterGroup[]): ChipItem[] =>
  groups.flatMap((group): ChipItem[] => {
    const active = activeValues(group);
    if (!active.length) return [];
    const optionOf = (value: string) => group.options.find((option) => option.value === value);
    if (!group.multiple) {
      const option = optionOf(group.value);
      return [
        {
          key: group.id,
          label: `${group.label}: ${option?.label ?? group.value}`,
          icon: option?.icon,
          onRemove: () => clearGroup(group),
        },
      ];
    }
    if (group.summaryChip) {
      const named = active.slice(0, 2).map((value) => optionOf(value) ?? { value, label: value });
      return [
        {
          key: group.id,
          label: (
            <Box component="span" sx={{ display: "inline-flex", alignItems: "center", gap: 1 }}>
              {`${group.label}:`}
              {/* Drawn choices (coloured tags) side by side, plain names as a list. */}
              {named.some((option) => option.display) ? (
                named.map((option) => (
                  <Fragment key={option.value}>{option.display ?? option.label}</Fragment>
                ))
              ) : (
                <span>{named.map((option) => option.label).join(", ")}</span>
              )}
              {active.length > 2 && <span>{`+${active.length - 2}`}</span>}
            </Box>
          ),
          onRemove: () => clearGroup(group),
        },
      ];
    }
    return active.map((value) => {
      const option = optionOf(value);
      return {
        key: `${group.id}:${value}`,
        label: option?.display ?? option?.label ?? value,
        icon: option?.icon,
        onRemove: () => group.onChange(group.value.filter((entry) => entry !== value)),
      };
    });
  });

/** The active choices under the search, each removable: quiet pills on the surface they sit on. */
export const FilterChips = ({ groups }: { groups: FilterGroup[] }) => {
  const { t } = useTranslation("common");
  const chips = chipsOf(groups);
  if (!chips.length) return null;
  return (
    <Stack direction="row" useFlexGap flexWrap="wrap" spacing={1.5}>
      {chips.map((chip) => (
        <Chip
          key={chip.key}
          data-testid={`filter-chip-${chip.key}`}
          size="small"
          icon={
            typeof chip.icon === "string" ? (
              <Icon iconName={chip.icon} style={{ fontSize: ICON_SIZE.small }} htmlColor="inherit" />
            ) : (
              chip.icon
            )
          }
          label={chip.label}
          onDelete={chip.onRemove}
          // The chip's text names the choice; the icon that drops it says so itself, since a coloured tag reads as
          // nothing to a screen reader.
          deleteIcon={
            <Icon iconName={ICON_NAME.XCLOSE} titleAccess={t("clear_filter")} htmlColor="inherit" />
          }
          sx={{
            height: (theme) => theme.spacing(6.5),
            maxWidth: "100%",
            borderRadius: "999px",
            backgroundColor: "action.hover",
            color: "text.primary",
            typography: "caption",
            fontWeight: "fontWeightBold",
            // Upright, as the rest of the row: the theme slants a chip's label.
            fontStyle: "normal",
            "& .MuiChip-icon": { ml: 2, mr: 0, color: "text.secondary" },
            "& .MuiChip-label": { pl: 1.5, pr: 1 },
            "& .MuiChip-deleteIcon": {
              fontSize: ICON_SIZE.tiny,
              width: ICON_SIZE.tiny,
              height: ICON_SIZE.tiny,
              ml: 0.5,
              mr: 2.5,
              color: "text.secondary",
              "&:hover": { color: "text.primary" },
            },
          }}
        />
      ))}
    </Stack>
  );
};

export interface ListToolbarProps {
  search: SearchFieldProps;
  filters?: FilterGroup[];
  /** See `FilterMenu`. */
  onClearFilters?: () => void;
  sort?: { value: string; options: SortOption[]; onChange: (value: string) => void };
  /** At the row's end, after Sort: a screen's own pills. */
  end?: ReactNode;
  /** See `FilterMenu`. */
  disablePortal?: boolean;
}

/** Search, Filter and Sort in one row, the active filters as chips under it. */
const ListToolbar = ({ search, filters, onClearFilters, sort, end, disablePortal }: ListToolbarProps) => {
  const { t } = useTranslation("common");
  return (
    <Stack spacing={2.5}>
      <Stack direction="row" alignItems="center" spacing={2.5}>
        {/* The field grows along the row; the pills keep their own width. */}
        <Box sx={{ display: "flex", flex: 1, minWidth: 0 }}>
          <SearchField fullWidth {...search} />
        </Box>
        {filters && filters.length > 0 && (
          <FilterMenu groups={filters} onClear={onClearFilters} disablePortal={disablePortal} />
        )}
        {sort && (
          <SortMenu value={sort.value} options={sort.options} onChange={sort.onChange} label={t("sort")} />
        )}
        {end}
      </Stack>
      {filters && <FilterChips groups={filters} />}
    </Stack>
  );
};

export default ListToolbar;
