import { act, fireEvent, render, screen } from "@testing-library/react";
import { createRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import SearchField from "@/components/common/SearchField";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

describe("SearchField", () => {
  it("renders the placeholder and reports every keystroke", () => {
    const onChange = vi.fn();
    render(<SearchField value="" onChange={onChange} placeholder="search_items" />);

    const input = screen.getByPlaceholderText("search_items");
    fireEvent.change(input, { target: { value: "bus" } });

    expect(onChange).toHaveBeenCalledWith("bus");
  });

  it("names the field for assistive tech, placeholder by default", () => {
    const { rerender } = render(<SearchField value="" onChange={vi.fn()} placeholder="search_items" />);
    expect(screen.getByLabelText("search_items")).toBeInTheDocument();

    rerender(
      <SearchField value="" onChange={vi.fn()} placeholder="search_items" ariaLabel="search_datasets" />
    );
    expect(screen.getByLabelText("search_datasets")).toBeInTheDocument();
  });

  it("shows the clear button only once something is typed, and calls onClear", () => {
    const onClear = vi.fn();
    const { rerender } = render(
      <SearchField value="" onChange={vi.fn()} onClear={onClear} placeholder="search_items" />
    );

    expect(screen.queryByRole("button", { name: "clear" })).not.toBeInTheDocument();

    rerender(<SearchField value="bus" onChange={vi.fn()} onClear={onClear} placeholder="search_items" />);
    fireEvent.click(screen.getByRole("button", { name: "clear" }));

    expect(onClear).toHaveBeenCalledTimes(1);
  });

  it("empties the field through onChange when no onClear is given", () => {
    const onChange = vi.fn();
    render(<SearchField value="bus" onChange={onChange} placeholder="search_items" />);

    fireEvent.click(screen.getByRole("button", { name: "clear" }));

    expect(onChange).toHaveBeenCalledWith("");
  });

  it("forwards keydown to the caller", () => {
    const onKeyDown = vi.fn();
    render(<SearchField value="" onChange={vi.fn()} placeholder="search_items" onKeyDown={onKeyDown} />);

    fireEvent.keyDown(screen.getByPlaceholderText("search_items"), { key: "ArrowDown" });

    expect(onKeyDown).toHaveBeenCalledTimes(1);
    expect(onKeyDown.mock.calls[0][0]).toMatchObject({ key: "ArrowDown" });
  });

  it("forwards its ref to the input element", () => {
    const ref = createRef<HTMLInputElement>();
    render(<SearchField ref={ref} value="" onChange={vi.fn()} placeholder="search_items" />);

    expect(ref.current).toBe(screen.getByPlaceholderText("search_items"));
  });

  it("renders the end adornment only while the field is empty", () => {
    const { rerender } = render(
      <SearchField value="" onChange={vi.fn()} placeholder="search_items" endAdornment={<span>⌘K</span>} />
    );
    expect(screen.getByText("⌘K")).toBeInTheDocument();

    rerender(
      <SearchField value="bus" onChange={vi.fn()} placeholder="search_items" endAdornment={<span>⌘K</span>} />
    );
    expect(screen.queryByText("⌘K")).not.toBeInTheDocument();
  });

  it("collapsed: starts as an icon button and expands into the field on click", () => {
    render(<SearchField value="" onChange={vi.fn()} placeholder="search_datasets" collapsible />);

    expect(screen.queryByPlaceholderText("search_datasets")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "search_datasets" }));

    expect(screen.getByPlaceholderText("search_datasets")).toBeInTheDocument();
  });

  it("disabled: takes no typing nor a clear, and dims once as a disabled tool pill does", () => {
    const { rerender } = render(<SearchField value="bus" onChange={vi.fn()} placeholder="search_items" />);
    const input = () => screen.getByRole("textbox", { name: "search_items" }) as HTMLInputElement;
    const field = () => input().closest(".MuiInputBase-root") as HTMLElement;
    const band = () => field().parentElement as HTMLElement;
    expect(getComputedStyle(band()).opacity).not.toBe("0.45");
    const ink = getComputedStyle(field()).color;

    rerender(<SearchField value="bus" onChange={vi.fn()} placeholder="search_items" disabled />);

    expect(input().disabled).toBe(true);
    expect((screen.getByRole("button", { name: "clear" }) as HTMLButtonElement).disabled).toBe(true);
    expect(getComputedStyle(band()).opacity).toBe("0.45");
    // The text keeps its ink instead of greying out under the dimmed field as well.
    expect(getComputedStyle(field()).color).toBe(ink);
  });

  it("draws the compact size with the same mark, name and clear", () => {
    const onChange = vi.fn();
    render(<SearchField size="compact" value="bus" onChange={onChange} placeholder="search_items" />);

    expect(screen.getByLabelText("search_items")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "clear" }));
    expect(onChange).toHaveBeenCalledWith("");
  });
});

describe("SearchField field size", () => {
  it("rests without a shadow, as the text fields of a dialog do, and keeps the shared mark and clear", () => {
    const onChange = vi.fn();
    render(<SearchField size="field" value="bus" onChange={onChange} placeholder="search_items" />);
    const band = screen
      .getByRole("textbox", { name: "search_items" })
      .closest(".MuiPaper-root") as HTMLElement;

    expect(getComputedStyle(band).boxShadow).toBe("none");
    fireEvent.click(screen.getByRole("button", { name: "clear" }));
    expect(onChange).toHaveBeenCalledWith("");
  });
});

describe("SearchField Escape", () => {
  it("clears a field that holds text and keeps the key from the dialog around it", () => {
    const onChange = vi.fn();
    const outer = vi.fn();
    render(
      <div onKeyDown={outer}>
        <SearchField value="bus" onChange={onChange} placeholder="search_items" />
      </div>
    );

    fireEvent.keyDown(screen.getByPlaceholderText("search_items"), { key: "Escape" });

    expect(onChange).toHaveBeenCalledWith("");
    expect(outer).not.toHaveBeenCalled();
  });

  it("leaves Escape on an empty field to the menu or dialog around it", () => {
    const onChange = vi.fn();
    const outer = vi.fn();
    render(
      <div onKeyDown={outer}>
        <SearchField value="" onChange={onChange} placeholder="search_items" />
      </div>
    );

    fireEvent.keyDown(screen.getByPlaceholderText("search_items"), { key: "Escape" });

    expect(onChange).not.toHaveBeenCalled();
    expect(outer).toHaveBeenCalledTimes(1);
  });

  it("calls onClear on Escape when one is given", () => {
    const onClear = vi.fn();
    render(<SearchField value="bus" onChange={vi.fn()} onClear={onClear} placeholder="search_items" />);

    fireEvent.keyDown(screen.getByPlaceholderText("search_items"), { key: "Escape" });

    expect(onClear).toHaveBeenCalledTimes(1);
  });
});

describe("SearchField debounce", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  /** A caller holding the query as state, as a page with the query in its URL does. */
  const Host = ({ onQuery, initial = "" }: { onQuery: (value: string) => void; initial?: string }) => {
    const [query, setQuery] = useState(initial);
    return (
      <>
        <SearchField
          value={query}
          onChange={(next) => {
            setQuery(next);
            onQuery(next);
          }}
          placeholder="search_items"
          debounce={300}
        />
        <button onClick={() => setQuery("from outside")}>outside</button>
      </>
    );
  };

  it("shows every keystroke at once and reports the query once typing pauses", () => {
    const onQuery = vi.fn();
    render(<Host onQuery={onQuery} />);
    const input = screen.getByPlaceholderText("search_items") as HTMLInputElement;

    fireEvent.change(input, { target: { value: "b" } });
    fireEvent.change(input, { target: { value: "bu" } });
    fireEvent.change(input, { target: { value: "bus" } });

    expect(input.value).toBe("bus");
    expect(onQuery).not.toHaveBeenCalled();

    act(() => vi.advanceTimersByTime(299));
    expect(onQuery).not.toHaveBeenCalled();

    act(() => vi.advanceTimersByTime(1));
    expect(onQuery).toHaveBeenCalledTimes(1);
    expect(onQuery).toHaveBeenCalledWith("bus");
  });

  it("reports an emptied field at once and drops the pending query", () => {
    const onQuery = vi.fn();
    render(<Host onQuery={onQuery} />);
    const input = screen.getByPlaceholderText("search_items") as HTMLInputElement;

    fireEvent.change(input, { target: { value: "bus" } });
    fireEvent.change(input, { target: { value: "" } });

    expect(onQuery).toHaveBeenCalledTimes(1);
    expect(onQuery).toHaveBeenCalledWith("");

    act(() => vi.advanceTimersByTime(500));
    expect(onQuery).toHaveBeenCalledTimes(1);
  });

  it("clears at once from the clear button and from Escape", () => {
    const onQuery = vi.fn();
    render(<Host onQuery={onQuery} />);
    const input = screen.getByPlaceholderText("search_items") as HTMLInputElement;

    fireEvent.change(input, { target: { value: "bus" } });
    fireEvent.click(screen.getByRole("button", { name: "clear" }));
    expect(input.value).toBe("");
    expect(onQuery).toHaveBeenLastCalledWith("");

    fireEvent.change(input, { target: { value: "tram" } });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(input.value).toBe("");

    act(() => vi.advanceTimersByTime(500));
    expect(onQuery).not.toHaveBeenCalledWith("tram");
  });

  it("takes over a query changed from outside", () => {
    render(<Host onQuery={vi.fn()} />);
    const input = screen.getByPlaceholderText("search_items") as HTMLInputElement;

    fireEvent.change(input, { target: { value: "bus" } });
    fireEvent.click(screen.getByRole("button", { name: "outside" }));

    expect(input.value).toBe("from outside");
  });
});
