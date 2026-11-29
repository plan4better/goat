import { Box, Typography, useTheme } from "@mui/material";
import LinearProgress from "@mui/material/LinearProgress";
import chroma from "chroma-js";
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { useProjectLayerAggregationStats } from "@/lib/api/projects";
import { formatNumber } from "@/lib/utils/format-number";
import { normalizeValue } from "@/lib/utils/normalize-value";
import type { AggregationStatsQueryParams } from "@/lib/validations/project";
import { aggregationStatsQueryParams } from "@/lib/validations/project";
import type { ColorRange } from "@/lib/validations/layer";
import type { CategoriesChartSchema } from "@/lib/validations/widget";
import { categoriesChartConfigSchema } from "@/lib/validations/widget";

import { useChartWidget } from "@/hooks/map/DashboardBuilderHooks";

import { StaleDataLoader } from "@/components/builder/widgets/common/StaleDataLoader";
import { WidgetStatusContainer } from "@/components/builder/widgets/common/WidgetStatusContainer";

const FALLBACK_COLORS = ["#5A1846", "#900C3F", "#C70039", "#E3611C", "#F1920E", "#FFC300"];
const DEFAULT_SELECTED_COLOR = "#9333EA";
const OPACITY_MODIFIER = "33";

const getQuantileThresholds = (values: number[], bins: number): number[] => {
  if (values.length <= 1 || bins <= 1) return [];
  const sorted = [...values].sort((a, b) => a - b);
  const thresholds: number[] = [];

  for (let i = 1; i < bins; i += 1) {
    const position = (i * (sorted.length - 1)) / bins;
    const lower = Math.floor(position);
    const upper = Math.ceil(position);
    const weight = position - lower;
    const value = sorted[lower] * (1 - weight) + sorted[upper] * weight;
    thresholds.push(value);
  }

  return thresholds;
};

const getEqualIntervalThresholds = (values: number[], bins: number): number[] => {
  if (values.length <= 1 || bins <= 1) return [];
  const min = Math.min(...values);
  const max = Math.max(...values);
  if (min === max) return [];

  const step = (max - min) / bins;
  return Array.from({ length: bins - 1 }, (_, index) => min + step * (index + 1));
};

const getStandardDeviationThresholds = (values: number[], bins: number): number[] => {
  if (values.length <= 1 || bins <= 1) return [];
  const min = Math.min(...values);
  const max = Math.max(...values);
  if (min === max) return [];

  const mean = values.reduce((sum, value) => sum + value, 0) / values.length;
  const variance = values.reduce((sum, value) => sum + (value - mean) ** 2, 0) / values.length;
  const stdDev = Math.sqrt(variance);

  if (stdDev === 0) {
    return getEqualIntervalThresholds(values, bins);
  }

  const start = mean - ((bins - 1) / 2) * stdDev;
  const thresholds = Array.from({ length: bins - 1 }, (_, index) => start + stdDev * (index + 1));
  return thresholds.filter((value) => value > min && value < max);
};

const getHeadsAndTailsThresholds = (values: number[], bins: number): number[] => {
  if (values.length <= 1 || bins <= 1) return [];
  const thresholds: number[] = [];
  let head = [...values];

  for (let i = 0; i < bins - 1; i += 1) {
    if (head.length <= 1) break;
    const mean = head.reduce((sum, value) => sum + value, 0) / head.length;
    thresholds.push(mean);
    head = head.filter((value) => value > mean);
  }

  return [...new Set(thresholds)].sort((a, b) => a - b);
};

/** The grey of a bar without data, as in the chart's "No data" state. */
const NO_VALUE_COLOR = "#e0e0e0";

/** A statistic as the chart reads it: a number, or null for a group without
 * a value. A value that is no number reads 0. */
const toChartValue = (value: number | string | null | undefined): number | null => {
  if (value === null || value === undefined) return null;
  return typeof value === "number" ? value : Number(value) || 0;
};

/** The values of the groups that have one. */
const valuesOf = (items: Array<{ operation_value: number | null }>): number[] =>
  items.flatMap((item) => (item.operation_value === null ? [] : [item.operation_value]));

const getClassIndex = (value: number, thresholds: number[]): number => {
  for (let index = 0; index < thresholds.length; index += 1) {
    if (value <= thresholds[index]) {
      return index;
    }
  }
  return thresholds.length;
};

export const CategoriesChartWidget = ({ config: rawConfig }: { config: CategoriesChartSchema }) => {
  const { t, i18n } = useTranslation("common");
  const theme = useTheme();
  const { config, queryParams, baseQueryParams, layerId, isLayerLocked } = useChartWidget(
    rawConfig,
    categoriesChartConfigSchema,
    aggregationStatsQueryParams
  );

  // Determine if we're in highlight mode
  const isHighlightMode = config?.options?.selection_response === "highlight";

  // In highlight mode: always fetch full data for main display
  // In filter mode: use filtered data
  const mainQueryParams = isHighlightMode ? baseQueryParams : queryParams;

  const { aggregationStats, isLoading, isError } = useProjectLayerAggregationStats(
    layerId,
    mainQueryParams as AggregationStatsQueryParams
  );

  // Fetch selected/filtered data (only in highlight mode)
  const { aggregationStats: selectedStats, isLoading: isSelectedLoading } = useProjectLayerAggregationStats(
    isHighlightMode ? layerId : undefined,
    queryParams as AggregationStatsQueryParams
  );

  // Data handling. A group without a value (null) keeps null: its row reads
  // "No data" and draws no bar.
  const originalData = useMemo(
    () =>
      (aggregationStats?.items || []).map((item) => ({
        ...item,
        operation_value: toChartValue(item.operation_value),
      })),
    [aggregationStats]
  );

  // Only show highlight visualization when there's actually filtered data
  const showHighlight = useMemo(() => {
    if (!isHighlightMode || !selectedStats || !aggregationStats) return false;
    // Calculate total counts to check if there's any filtering
    const totalMain = originalData.reduce((sum, item) => sum + (item.operation_value ?? 0), 0);
    const totalSelected = (selectedStats.items || []).reduce(
      (sum, item) => sum + (toChartValue(item.operation_value) ?? 0),
      0
    );
    return totalSelected < totalMain;
  }, [isHighlightMode, selectedStats, aggregationStats, originalData]);

  // Create a map of selected counts by category
  const selectedCountMap = useMemo(() => {
    if (!showHighlight || !selectedStats?.items) return new Map<string, number>();
    return new Map(
      selectedStats.items.map((item) => [item.grouped_value, toChartValue(item.operation_value) ?? 0])
    );
  }, [showHighlight, selectedStats]);

  // Apply custom order if defined
  const orderedData = useMemo(() => {
    if (!originalData.length) return originalData;

    const customOrder = config?.setup?.custom_order;

    if (customOrder === undefined) {
      return originalData;
    }

    if (customOrder.length === 0) {
      return [];
    }

    // Sort by custom order - items in customOrder come first in that order,
    // items not in customOrder are excluded
    // Use normalized comparison to handle format differences (e.g., "12" vs "12.0")
    const orderMap = new Map(customOrder.map((val, idx) => [normalizeValue(val), idx]));
    return originalData
      .filter((item) => orderMap.has(normalizeValue(item.grouped_value)))
      .sort((a, b) => {
        const aIdx = orderMap.get(normalizeValue(a.grouped_value)) ?? Infinity;
        const bIdx = orderMap.get(normalizeValue(b.grouped_value)) ?? Infinity;
        return aIdx - bIdx;
      });
  }, [originalData, config?.setup?.custom_order]);

  const displayData = useMemo(() => {
    if (orderedData.length > 0) return orderedData;
    return [{ grouped_value: t("no_data"), operation_value: 0 as number | null }];
  }, [orderedData, t]);

  // Calculate max value for progress scaling; 1 when no group has a value
  // above 0, so no bar divides by 0.
  const maxValue = useMemo(() => {
    const values = valuesOf(orderedData);
    return values.length > 0 ? Math.max(...values) || 1 : 1;
  }, [orderedData]);

  const [activeCategory, setActiveCategory] = useState<string | undefined>();
  const [isHovering, setIsHovering] = useState(false);

  // Build color lookup from color_map for group-by/ordinal styling
  const colorMapLookup = useMemo(() => {
    const lookup = new Map<string, string>();
    config?.options?.color_map?.forEach(([value, color]) => {
      lookup.set(normalizeValue(value), color);
    });
    return lookup;
  }, [config?.options?.color_map]);

  const labelMapLookup = useMemo(() => {
    const lookup = new Map<string, string>();
    config?.options?.label_map?.forEach(([value, label]) => {
      lookup.set(normalizeValue(value), label);
    });
    return lookup;
  }, [config?.options?.label_map]);

  const getDisplayLabel = useCallback(
    (groupedValue: string) => {
      return labelMapLookup.get(normalizeValue(groupedValue)) || groupedValue;
    },
    [labelMapLookup]
  );

  // Generate base colors for each category
  const baseColors = useMemo(() => {
    if (displayData.length === 0) return [];

    const isAttributeBasedStyling = config?.options?.attribute_based_styling !== false;
    const styleAttributeSource = config?.options?.style_attribute_source || "statistics";
    const singleColor = config?.options?.color;
    const colorScaleMethod = config?.options?.value_color_scale || "quantile";

    // Simple mode: use one color for all categories
    if (!isAttributeBasedStyling) {
      const simpleColor = singleColor || FALLBACK_COLORS[0];
      return displayData.map(() => simpleColor);
    }

    // Group-by field styling (ordinal/custom): use explicit per-category mapping
    if (styleAttributeSource === "group_by") {
      if (colorMapLookup.size > 0) {
        return displayData.map((item, index) => {
          const mappedColor = colorMapLookup.get(normalizeValue(item.grouped_value));
          if (mappedColor) return mappedColor;

          const palette = (config?.options?.color_range as ColorRange | undefined)?.colors || FALLBACK_COLORS;
          const colors =
            displayData.length === 1
              ? [palette[0]]
              : chroma.scale(palette).mode("lch").colors(displayData.length);
          return colors[index];
        });
      }

      const fallbackPalette = (config?.options?.color_range as ColorRange | undefined)?.colors || FALLBACK_COLORS;
      return displayData.length === 1
        ? [fallbackPalette[0]]
        : chroma.scale(fallbackPalette).mode("lch").colors(displayData.length);
    }

    const palette = (config?.options?.color_range as ColorRange | undefined)?.colors || FALLBACK_COLORS;
    if (orderedData.length === 0) {
      return [NO_VALUE_COLOR];
    }

    if (palette.length === 1) {
      return displayData.map(() => palette[0]);
    }

    const values = valuesOf(orderedData);
    let thresholds: number[] = [];

    if (colorScaleMethod === "equal_interval") {
      thresholds = getEqualIntervalThresholds(values, palette.length);
    } else if (colorScaleMethod === "standard_deviation") {
      thresholds = getStandardDeviationThresholds(values, palette.length);
    } else if (colorScaleMethod === "heads_and_tails") {
      thresholds = getHeadsAndTailsThresholds(values, palette.length);
    } else {
      thresholds = getQuantileThresholds(values, palette.length);
    }

    return displayData.map((item) => {
      const mappedColor = colorMapLookup.get(normalizeValue(item.grouped_value));
      if (mappedColor) {
        return mappedColor;
      }

      if (item.operation_value === null) return NO_VALUE_COLOR;
      const classIndex = getClassIndex(item.operation_value, thresholds);
      return palette[Math.min(classIndex, palette.length - 1)];
    });
  }, [
    displayData,
    config?.options?.attribute_based_styling,
    config?.options?.style_attribute_source,
    config?.options?.color,
    config?.options?.value_color_scale,
    (config?.options?.color_range as ColorRange | undefined)?.colors,
    colorMapLookup,
    orderedData,
  ]);

  // Colors for highlight/selected states
  const selectedColor = config?.options?.selected_color || DEFAULT_SELECTED_COLOR;

  const getColor = (category: (typeof displayData)[number], index: number, isSelected: boolean) => {
    const isActive = activeCategory === category.grouped_value;
    const hasData = orderedData.length > 0;
    const baseColor = baseColors[index % baseColors.length];

    if (!hasData) return NO_VALUE_COLOR;

    // In highlight mode with selections shown
    if (showHighlight && isSelected) {
      if (isActive) {
        // Lighten the base color for hover effect
        return chroma(selectedColor).brighten(0.5).hex();
      }
      return selectedColor;
    }

    if (isActive) {
      // Lighten the base color for hover effect
      return chroma(baseColor).brighten(0.5).hex();
    }
    if (isHovering && !isActive) return `${baseColor}${OPACITY_MODIFIER}`;
    return baseColor;
  };

  // D7: `config.setup.layer_project_id` still points at the layer even when
  // it's locked for this viewer — `isLayerLocked` is what actually decides
  // there is no data to fetch (`layerId` is already withheld by
  // `useChartWidget`, this just also swaps the "not configured" message).
  const isChartConfigured = useMemo(() => {
    return config?.setup?.layer_project_id && queryParams && !isLayerLocked;
  }, [config, queryParams, isLayerLocked]);

  return (
    <>
      <WidgetStatusContainer
        isLoading={(isLoading || isSelectedLoading) && !aggregationStats && !isError}
        isNotConfigured={!isChartConfigured}
        isError={isError}
        height={150}
        isNotConfiguredMessage={isLayerLocked ? t("layer_locked_hint") : t("please_configure_chart")}
        errorMessage={t("cannot_render_chart_error")}
      />

      {config && !isError && isChartConfigured && (
        <Box
          onMouseEnter={() => setIsHovering(true)}
          onMouseLeave={() => {
            setIsHovering(false);
            setActiveCategory(undefined);
          }}
          sx={{
            width: "100%",
            display: "flex",
            flexDirection: "column",
            p: 2,
          }}>
          {displayData.map((category, index) => {
            const totalValue = category.operation_value;
            const selectedValue = showHighlight ? selectedCountMap.get(category.grouped_value) || 0 : 0;
            const percentage = totalValue === null ? 0 : (totalValue / maxValue) * 100;
            const selectedPercentage = showHighlight ? (selectedValue / maxValue) * 100 : 0;
            const displayValue =
              totalValue === null
                ? t("no_data")
                : formatNumber(totalValue, config.options?.format, i18n.language);

            return (
              <Box
                key={category.grouped_value}
                onMouseEnter={() => setActiveCategory(category.grouped_value ?? undefined)}
                sx={{
                  width: "100%",
                  cursor: "pointer",
                  py: 1,
                  opacity:
                    originalData.length > 0 && activeCategory && activeCategory !== category.grouped_value
                      ? 0.5
                      : 1,
                  transition: "opacity 0.2s ease",
                }}>
                <Box sx={{ display: "flex", justifyContent: "space-between", mb: 0.5 }}>
                  <Typography variant="caption" fontWeight={500}>
                    {getDisplayLabel(category.grouped_value ?? "")}
                  </Typography>
                  <Typography variant="caption" fontWeight={500}>
                    {showHighlight && selectedValue > 0 ? `${selectedValue} / ${displayValue}` : displayValue}
                  </Typography>
                </Box>
                {showHighlight ? (
                  // Stacked progress bar for highlight mode
                  <Box sx={{ position: "relative", height: 8 }}>
                    {/* Base bar (full width for total) */}
                    <LinearProgress
                      variant="determinate"
                      value={percentage}
                      sx={{
                        position: "absolute",
                        width: "100%",
                        height: 8,
                        borderRadius: 4,
                        backgroundColor: theme.palette.grey[200],
                        "& .MuiLinearProgress-bar": {
                          borderRadius: 4,
                          backgroundColor: getColor(category, index, false),
                        },
                      }}
                    />
                    {/* Selected bar (overlay showing selected portion) */}
                    {selectedValue > 0 && (
                      <LinearProgress
                        variant="determinate"
                        value={selectedPercentage}
                        sx={{
                          position: "absolute",
                          width: "100%",
                          height: 8,
                          borderRadius: 4,
                          backgroundColor: "transparent",
                          "& .MuiLinearProgress-bar": {
                            borderRadius: 4,
                            backgroundColor: getColor(category, index, true),
                          },
                        }}
                      />
                    )}
                  </Box>
                ) : (
                  // Normal single progress bar
                  <LinearProgress
                    variant="determinate"
                    value={percentage}
                    sx={{
                      height: 8,
                      borderRadius: 4,
                      backgroundColor: theme.palette.grey[200],
                      "& .MuiLinearProgress-bar": {
                        borderRadius: 4,
                        backgroundColor: getColor(category, index, false),
                      },
                    }}
                  />
                )}
              </Box>
            );
          })}
        </Box>
      )}
      <StaleDataLoader isLoading={isLoading || isSelectedLoading} hasData={!!orderedData.length} />
    </>
  );
};
