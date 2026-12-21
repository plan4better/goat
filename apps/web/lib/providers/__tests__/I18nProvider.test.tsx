import i18next from "i18next";
import { afterEach, describe, expect, it } from "vitest";

import "@/lib/providers/I18nProvider";

describe("I18nProvider", () => {
  afterEach(async () => {
    await i18next.changeLanguage("en");
  });

  it("keeps <html lang> on the language shown", async () => {
    await i18next.changeLanguage("de");
    expect(document.documentElement.lang).toBe("de");
    expect(document.documentElement.dir).toBe("ltr");

    await i18next.changeLanguage("en");
    expect(document.documentElement.lang).toBe("en");
  });
});
