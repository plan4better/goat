import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { EditConnectionFlow } from "@/hooks/addLayer/useEditConnectionFlow";

import NewConnectionBody from "@/components/addLayer/NewConnectionBody";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

/** The form of a saved WMS connection with a user and password, as `useEditConnectionFlow` hands it over. */
const flow = (form: Partial<EditConnectionFlow["form"]> = {}): EditConnectionFlow => ({
  action: { label: "save", disabled: false, run: vi.fn() },
  isBusy: false,
  reset: vi.fn(),
  form: {
    address: "https://geo.example.org/wms",
    setAddress: vi.fn(),
    detect: vi.fn().mockResolvedValue(undefined),
    detecting: false,
    kind: "wms",
    setKind: vi.fn(),
    modeChoice: false,
    name: "Musterstadt",
    setName: vi.fn(),
    authKind: "basic",
    setAuthKind: vi.fn(),
    username: "geo",
    setUsername: vi.fn(),
    password: "",
    setPassword: vi.fn(),
    apiKey: "",
    setApiKey: vi.fn(),
    apiKeyIn: "query",
    setApiKeyIn: vi.fn(),
    apiKeyName: "apikey",
    setApiKeyName: vi.fn(),
    signInAvailable: true,
    signInNeedsKey: false,
    keyInAddress: false,
    needsHttps: false,
    viaGateway: false,
    passwordPlaceholder: "connection_password_saved",
    newHostNeedsSignIn: false,
    setAllowPublic: vi.fn(),
    ...form,
  },
});

const show = (controller: EditConnectionFlow, onBack = vi.fn()) => {
  render(
    <NewConnectionBody
      controller={controller}
      onOpenConnection={vi.fn()}
      edit={{ connectionName: "Musterstadt", onBack }}
    />
  );
  return onBack;
};

describe("NewConnectionBody, edit mode", () => {
  it("leads back to the connection from the breadcrumb", async () => {
    const onBack = show(flow());

    expect(screen.queryByText("connection_all_connectors")).not.toBeInTheDocument();
    expect(screen.getByText("connection_edit")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Musterstadt" }));

    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it("shows the saved secrets as placeholders", () => {
    show(flow());
    expect(screen.getByLabelText("connection_password").getAttribute("placeholder")).toBe(
      "connection_password_saved"
    );
  });

  it("shows the saved key as a placeholder", () => {
    show(flow({ authKind: "api_key", passwordPlaceholder: undefined, keyPlaceholder: "Key ending abcd" }));

    expect(screen.getByLabelText("connection_key").getAttribute("placeholder")).toBe("Key ending abcd");
  });

  it("says that a new host needs the sign-in again", () => {
    show(flow({ newHostNeedsSignIn: true, passwordPlaceholder: undefined }));

    expect(screen.getByText("connection_new_host_sign_in")).toBeInTheDocument();
    expect(screen.getByLabelText("connection_password").getAttribute("placeholder")).toBeNull();
  });

  it("offers Can be shown in published projects only where the flow does", async () => {
    const controller = flow({ allowPublic: false });
    show(controller);

    expect(screen.getByText("connection_allow_public_hint")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("switch", { name: "connection_allow_public" }));
    expect(controller.form.setAllowPublic).toHaveBeenCalledWith(true);
  });

  it("leaves the switch out when the flow does not offer it", () => {
    show(flow());

    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
    expect(screen.queryByText("connection_allow_public")).not.toBeInTheDocument();
  });
});
