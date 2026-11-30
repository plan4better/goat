import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";

import { detailOf, statusOf } from "@/lib/api/apiError";
import { createConnection, inspectService, refreshConnections, useConnections } from "@/lib/api/connections";
import { refreshContentFeed, useSpaces } from "@/lib/api/content";
import { useProject } from "@/lib/api/projects";
import { useFeatures } from "@/lib/api/users";
import {
  CORE_REFUSALS,
  type ConnectionFailure,
  addressCharactersRefused,
  chooseDelivery,
  failureOf,
  hasUserInfo,
  keyParamsIn,
  titleAsName,
  withoutKeyParams,
} from "@/lib/utils/connections";
import { spaceDisplayName } from "@/lib/utils/content";
import { inspectWithCourier } from "@/lib/utils/courier";
import type {
  AuthKind,
  Connection,
  ConnectionCreate,
  ConnectionKind,
  InspectRequest,
  InspectResult,
  ServiceDescription,
} from "@/lib/validations/connection";

import type { FlowController } from "@/hooks/addLayer/flow";

/** Why a new connection was not made (`ConnectionFailure`, shared with the connection view). */
export type NewConnectionFailure = ConnectionFailure;

/** What reading the service found, for the line under the address. */
export type DetectedService = {
  kind: ConnectionKind;
  version?: string;
  title: string;
  layerCount: number;
  /** A WMS whose server also runs a WFS at the same address. */
  alsoWfs?: { version?: string; count: number };
};

export type NewConnectionForm = {
  address: string;
  /** Changing the address drops whatever was read from the old one. */
  setAddress: (value: string) => void;
  /** Reads the address without a sign-in, for its kind and title. */
  detect: () => Promise<void>;
  detecting: boolean;
  detected?: DetectedService;
  /** None while the connectors are shown. */
  kind?: ConnectionKind;
  setKind: (kind: ConnectionKind | undefined) => void;
  /** "Show live (WMS)" or "Import features (WFS)", while the address offers both. */
  modeChoice: boolean;
  name: string;
  setName: (value: string) => void;
  authKind: AuthKind;
  setAuthKind: (value: AuthKind) => void;
  username: string;
  setUsername: (value: string) => void;
  password: string;
  setPassword: (value: string) => void;
  apiKey: string;
  setApiKey: (value: string) => void;
  apiKeyIn: "query" | "header";
  setApiKeyIn: (value: "query" | "header") => void;
  apiKeyName: string;
  setApiKeyName: (value: string) => void;
  /** A sign-in can be saved: the server has a secrets key, and the kind takes one (a COG never does). */
  signInAvailable: boolean;
  /** The server is known to have no secrets key, for a kind that would take a sign-in. False while unknown. */
  signInNeedsKey: boolean;
  /** The address carries a key parameter anyone who sees the layer can read. */
  keyInAddress: boolean;
  /** A sign-in for a plain http address, which core takes only for hosts its administrator lists. */
  needsHttps: boolean;
  /** A connection in one of the user's own spaces with this address and kind. */
  duplicate?: Connection;
  /** Without such a one: a connection with this address and kind that is only shared with the user. */
  sharedDuplicate?: Connection;
  /** Where the connection is saved; none until that space is known. */
  savedIn?: { spaceName: string; shared: boolean };
  failure?: NewConnectionFailure;
  /** The service's own error text. */
  failureDetail?: string;
  /** The service is shown through GOAT because the browser cannot load it. */
  viaGateway: boolean;
};

export type NewConnectionFlow = FlowController & { form: NewConnectionForm };

/** The query parameter an API key travels in unless the form says otherwise, as core and the gateway default it. */
const DEFAULT_KEY_NAME = "apikey";

const detectedFrom = (description: ServiceDescription): DetectedService => ({
  kind: description.kind,
  ...(description.version ? { version: description.version } : {}),
  title: titleAsName(description.title),
  layerCount: description.layers.length,
});

/** The gateway's answer, or the failure a refused request stands for: one the gateway could not take as sent
 * (400, 422) is an address it cannot read, anything else a service it cannot reach. */
const ask = async (
  body: InspectRequest,
  signedIn: boolean
): Promise<InspectResult | NewConnectionFailure> => {
  try {
    // A sign-in is read by our server alone, never through documents the browser fetches.
    return signedIn ? await inspectService(body) : await inspectWithCourier(body);
  } catch (error) {
    const status = statusOf(error);
    return status === 400 || status === 422 ? "invalid" : "unreachable";
  }
};

/**
 * A new connection: an address, what the service is, the sign-in and where the connection is saved; no UI.
 *
 * Our server reads the service; without a sign-in the browser carries the documents when the server cannot reach
 * it. Who draws the layers then (the delivery) follows from who could read it: a sign-in always goes through GOAT,
 * a service the browser reaches is drawn by the browser, and one only our server reaches through GOAT.
 */
export const useNewConnectionFlow = ({
  projectId,
  spaceId,
  onCreated,
}: {
  projectId?: string;
  /** Where to save the connection outside a project; null while the caller still works it out, which waits. */
  spaceId?: string | null;
  onCreated: (id: string) => void;
}): NewConnectionFlow => {
  const { t } = useTranslation("common");
  const { features } = useFeatures();
  const { spaces } = useSpaces();
  const { project } = useProject(projectId);

  const [address, setAddressValue] = useState("");
  const [kind, setKindValue] = useState<ConnectionKind>();
  const [detected, setDetected] = useState<DetectedService>();
  /** What the address's WMS said of a WFS beside it; kept while the WFS is read, so the choice can go back. */
  const [wfsOffer, setWfsOffer] = useState<DetectedService["alsoWfs"]>();
  const [customName, setCustomName] = useState<string | null>(null);
  const [authKind, setAuthKind] = useState<AuthKind>("none");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiKeyIn, setApiKeyIn] = useState<"query" | "header">("query");
  const [apiKeyName, setApiKeyName] = useState(DEFAULT_KEY_NAME);
  const [failure, setFailure] = useState<NewConnectionFailure>();
  const [failureDetail, setFailureDetail] = useState<string>();
  const [viaGateway, setViaGateway] = useState(false);
  /** The address last read, which the duplicate lookup asks about; not every address typed on the way. */
  const [checkedUrl, setCheckedUrl] = useState<string>();
  const [detecting, setDetecting] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  /** Bumped on every read and address change, so a slow answer cannot land late. */
  const attempt = useRef(0);

  // Unknown while the features load: never taken as a key that is there.
  const hasSecretsKey = features?.connection_secrets === true;
  const signInAvailable = hasSecretsKey && kind !== "cog";
  /** The sign-in that is sent: none where the form offers none. */
  const signIn: AuthKind = signInAvailable ? authKind : "none";
  const trimmedAddress = address.trim();

  const space = useMemo(() => {
    if ((projectId && !project) || spaceId === null) return undefined;
    return (
      spaces.find((entry) => entry.id === project?.space_id) ??
      spaces.find((entry) => entry.id === spaceId) ??
      spaces.find((entry) => entry.kind === "personal")
    );
  }, [projectId, project, spaces, spaceId]);

  // The lookup's address goes into a query string, which access logs keep: never with a credential in it. An
  // address with a user name or password is not asked about at all (core refuses it anyway); key parameters go,
  // and so does the name the typed API key travels under in the query.
  const queryKeyName =
    signIn === "api_key" && apiKeyIn === "query" ? apiKeyName.trim() || DEFAULT_KEY_NAME : null;
  const lookup =
    kind && checkedUrl && !hasUserInfo(checkedUrl)
      ? { url: withoutKeyParams(checkedUrl, queryKeyName ? [queryKeyName] : []), kind }
      : null;
  const { connections: existing } = useConnections(lookup);
  // Core compares the addresses. One in the user's own spaces (core's "mine") is one they already have; one only
  // shared with them is pointed to, but theirs may need a sign-in of its own. Neither holds Connect back.
  const inOwnSpace = (connection: Connection) => spaces.some((entry) => entry.id === connection.space_id);
  const duplicate = lookup ? existing.find(inOwnSpace) : undefined;
  const sharedDuplicate = lookup && !duplicate ? existing.find((entry) => !inOwnSpace(entry)) : undefined;

  const clearFailure = useCallback(() => {
    setFailure(undefined);
    setFailureDetail(undefined);
  }, []);

  const fail = useCallback((reason: NewConnectionFailure, detail?: string | null) => {
    setFailure(reason);
    setFailureDetail(detail ?? undefined);
  }, []);

  /** Takes a description: the detected line, the kind, and the WFS beside a WMS. */
  const take = useCallback((description: ServiceDescription) => {
    setDetected(detectedFrom(description));
    setKindValue(description.kind);
    if (description.also_wfs) {
      setWfsOffer({
        ...(description.also_wfs.version ? { version: description.also_wfs.version } : {}),
        count: description.also_wfs.count,
      });
    }
  }, []);

  const detectAs = useCallback(
    async (url: string, as: ConnectionKind | undefined) => {
      const current = ++attempt.current;
      setDetecting(true);
      clearFailure();
      const answer = await ask({ url, ...(as ? { kind: as } : {}) }, false);
      if (current !== attempt.current) return;
      setDetecting(false);
      setCheckedUrl(url);
      if (typeof answer === "string") return fail(answer);
      if (answer.state === "described" && answer.description) return take(answer.description);
      fail(failureOf(answer), answer.detail);
    },
    [clearFailure, fail, take]
  );

  const detect = useCallback(async () => {
    if (trimmedAddress) await detectAs(trimmedAddress, kind);
  }, [detectAs, trimmedAddress, kind]);

  const setAddress = useCallback(
    (value: string) => {
      attempt.current += 1;
      setAddressValue(value);
      setDetected(undefined);
      setWfsOffer(undefined);
      setCheckedUrl(undefined);
      setDetecting(false);
      setViaGateway(false);
      clearFailure();
    },
    [clearFailure]
  );

  const setKind = useCallback(
    (next: ConnectionKind | undefined) => {
      if (next === kind) return;
      attempt.current += 1;
      setKindValue(next);
      setDetected(undefined);
      setDetecting(false);
      setViaGateway(false);
      clearFailure();
      if (!next) {
        // Back to the connectors: the address stays, what was read from it goes.
        setWfsOffer(undefined);
        setCheckedUrl(undefined);
        return;
      }
      // The mode choice: the same address read again as the other kind.
      if (wfsOffer && (next === "wms" || next === "wfs") && trimmedAddress)
        void detectAs(trimmedAddress, next);
    },
    [kind, wfsOffer, trimmedAddress, detectAs, clearFailure]
  );

  const name = customName ?? detected?.title ?? "";
  const signInComplete =
    signIn === "basic"
      ? !!username.trim() && !!password
      : signIn === "api_key"
        ? !!apiKey && !!apiKeyName.trim()
        : true;
  // Features first: without them the delivery cannot be chosen (no server delivery without a secrets key). A
  // detection still running does not hold Connect back: Connect reads the service itself, and the detection's
  // answer is dropped.
  const ready =
    !!kind &&
    !!trimmedAddress &&
    !!name.trim() &&
    !!space &&
    features !== undefined &&
    signInComplete &&
    !isBusy;

  const connect = useCallback(async () => {
    if (!ready || !kind || !space) return;
    const url = trimmedAddress;
    const current = ++attempt.current;
    setIsBusy(true);
    setDetecting(false);
    setViaGateway(false);
    clearFailure();
    const keyName = apiKeyName.trim() || DEFAULT_KEY_NAME;
    const signInFields: Partial<InspectRequest> =
      signIn === "basic"
        ? { auth_kind: "basic", username: username.trim(), password }
        : signIn === "api_key"
          ? { auth_kind: "api_key", key: apiKey, api_key_in: apiKeyIn, api_key_name: keyName }
          : {};
    const done = (reason?: NewConnectionFailure, detail?: string | null) => {
      setIsBusy(false);
      if (reason && current === attempt.current) fail(reason, detail);
    };

    const answer = await ask({ url, kind, ...signInFields }, signIn !== "none");
    if (current !== attempt.current) return done();
    setCheckedUrl(url);
    if (typeof answer === "string") return done(answer);
    const description = answer.state === "described" ? answer.description : undefined;
    if (!description) return done(failureOf(answer), answer.detail);
    take(description);

    const chosen = await chooseDelivery({
      answer,
      kind: description.kind,
      signedIn: signIn !== "none",
      hasSecretsKey,
    });
    if (typeof chosen === "string") return done(chosen);
    const { delivery } = chosen;
    if (current !== attempt.current) return done();
    setViaGateway(chosen.viaGateway);

    const body: ConnectionCreate = {
      name: name.trim(),
      kind: description.kind,
      url,
      space_id: space.id,
      delivery,
      auth_kind: signIn,
      ...(signIn === "basic" ? { secret: { username: username.trim(), password } } : {}),
      ...(signIn === "api_key" ? { secret: { key: apiKey } } : {}),
      config: {
        ...(description.version ? { version: description.version } : {}),
        title: titleAsName(description.title),
        layer_count: description.layers.length,
        ...(signIn === "api_key" ? { api_key_in: apiKeyIn, api_key_name: keyName } : {}),
      },
    };
    let created: Connection;
    try {
      created = await createConnection(body);
    } catch (error) {
      const detail = detailOf(error);
      const reason = detail ? CORE_REFUSALS.get(detail) : undefined;
      if (!reason)
        toast.error(
          addressCharactersRefused(error)
            ? t("address_characters_not_allowed")
            : (detail ?? t("error_adding_external_dataset"))
        );
      return done(reason);
    }
    void refreshConnections();
    refreshContentFeed();
    setIsBusy(false);
    onCreated(created.id);
  }, [
    ready,
    kind,
    space,
    trimmedAddress,
    apiKeyName,
    signIn,
    username,
    password,
    apiKey,
    apiKeyIn,
    hasSecretsKey,
    name,
    t,
    onCreated,
    clearFailure,
    fail,
    take,
  ]);

  const reset = useCallback(() => {
    attempt.current += 1;
    setAddressValue("");
    setKindValue(undefined);
    setDetected(undefined);
    setWfsOffer(undefined);
    setCustomName(null);
    setAuthKind("none");
    setUsername("");
    setPassword("");
    setApiKey("");
    setApiKeyIn("query");
    setApiKeyName(DEFAULT_KEY_NAME);
    setCheckedUrl(undefined);
    setDetecting(false);
    setIsBusy(false);
    setViaGateway(false);
    clearFailure();
  }, [clearFailure]);

  const action = useMemo(
    () => ({ label: t("connection_connect"), disabled: !ready, run: connect }),
    [t, ready, connect]
  );

  return {
    action,
    isBusy,
    reset,
    form: {
      address,
      setAddress,
      detect,
      detecting,
      detected: detected && (wfsOffer ? { ...detected, alsoWfs: wfsOffer } : detected),
      kind,
      setKind,
      modeChoice: !!wfsOffer,
      name,
      setName: setCustomName,
      authKind,
      setAuthKind,
      username,
      setUsername,
      password,
      setPassword,
      apiKey,
      setApiKey,
      apiKeyIn,
      setApiKeyIn,
      apiKeyName,
      setApiKeyName,
      signInAvailable,
      signInNeedsKey: features !== undefined && !hasSecretsKey && kind !== "cog",
      keyInAddress: signIn === "none" && keyParamsIn(address).length > 0,
      needsHttps: signIn !== "none" && /^http:\/\//i.test(trimmedAddress),
      duplicate,
      sharedDuplicate,
      savedIn: space && {
        spaceName: spaceDisplayName(space, t),
        shared: space.kind === "team" || space.kind === "organization",
      },
      failure,
      failureDetail,
      viaGateway,
    },
  };
};
