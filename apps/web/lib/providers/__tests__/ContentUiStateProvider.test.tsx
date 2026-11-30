import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";

import { ContentUiStateProvider, useContentUiState } from "@/lib/providers/ContentUiStateProvider";

const wrapper = ({ children }: { children: ReactNode }) => (
  <ContentUiStateProvider>{children}</ContentUiStateProvider>
);

describe("ContentUiStateProvider", () => {
  it("opens the connections section by default and keeps its toggle with the other sections", () => {
    const { result } = renderHook(() => useContentUiState(), { wrapper });

    expect(result.current.openSections.connections).toBe(true);

    act(() => result.current.toggleSection("connections"));

    expect(result.current.openSections.connections).toBe(false);
    expect(result.current.openSections.datasets).toBe(true);
  });
});
