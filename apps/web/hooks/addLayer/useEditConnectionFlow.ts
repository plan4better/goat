import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";
import { mutate } from "swr";

import { detailOf, statusOf } from "@/lib/api/apiError";
import {
  applyConnection,
  inspectService,
  refreshConnections,
  resolveLayers,
  updateConnection,
  useConnectionLayers,
} from "@/lib/api/connections";
import { refreshContentFeed } from "@/lib/api/content";
import { projectLayersKey } from "@/lib/api/projects";
import { useFeatures } from "@/lib/api/users";
import { oneSubdomain } from "@/lib/transformers/xyz";
import {
  CORE_REFUSALS,
  type ConnectionFailure,
  addressCharactersRefused,
  chooseDelivery,
  failureOf,
  keyParamsIn,
  titleAsName,
} from "@/lib/utils/connections";
import { lastRoleSegment } from "@/lib/utils/content";
import { inspectWithCourier } from "@/lib/utils/courier";
import type {
  AuthKind,
  Connection,
  ConnectionApply,
  ConnectionApplyLayer,
  ConnectionLayerResource,
  InspectRequest,
  InspectResult,
  ServiceDescription,
} from "@/lib/validations/connection";

import type { FlowController } from "@/hooks/addLayer/flow";
import type { DetectedService, NewConnectionForm } from "@/hooks/addLayer/useNewConnectionFlow";

/** The New connection form in edit mode: what it adds to the form. */
export type EditConnectionExtras = {
  /** In the empty password field while the stored password is kept. */
  passwordPlaceholder?: string;
  /** In the empty key field while the stored key is kept. */
  keyPlaceholder?: string;
  /** The address names another host than the stored sign-in's, which is never sent there: type it again. */
  newHostNeedsSignIn: boolean;
  /** "Can be shown in published projects"; absent where it is not offered. */
  allowPublic?: boolean;
  setAllowPublic: (value: boolean) => void;
};

export type EditConnectionForm = NewConnectionForm & EditConnectionExtras;

export type EditConnectionFlow = FlowController & { form: EditConnectionForm };

/** The query parameter an API key travels in unless the connection says otherwise, as core defaults it. */
const DEFAULT_KEY_NAME = "apikey";

/** Resources geoapi's resolve route takes in one request. */
const RESOLVE_BATCH = 500;

/** Core's and the gateway's refusals of a kept sign-in for another host. */
const NEW_HOST_REFUSALS = new Set([
  "Enter the sign-in again for a new host",
  "Enter the sign-in again for another host",
]);

/** The host a sign-in is sent to, as core and the gateway compare it: an XYZ template with one subdomain
 * (`oneSubdomain`). */
const signInHost = (address: string): string | undefined => {
  try {
    return new URL(oneSubdomain(address.trim())).hostname;
  } catch {
    return undefined;
  }
};

const detectedFrom = (description: ServiceDescription): DetectedService => ({
  kind: description.kind,
  ...(description.version ? { version: description.version } : {}),
  title: description.title,
  layerCount: description.layers.length,
});

/** One live layer after the change, from what the resolve route built for its stored resource. */
const applyLayer = (
  stored: ConnectionLayerResource,
  resolved: Awaited<ReturnType<typeof resolveLayers>>[number]
): ConnectionApplyLayer =>
  resolved.offered
    ? {
        layer_id: stored.layer_id,
        offered: true,
        url: resolved.url ?? null,
        legend_urls: resolved.legend_urls,
        resource: resolved.resource ?? null,
        styles: resolved.styles,
      }
    : { layer_id: stored.layer_id, offered: false };

/**
 * "Edit address and sign-in": the New connection form filled from a saved connection; no UI.
 *
 * A secret field left empty keeps the stored secret, but only for the same host and sign-in kind (and the same
 * user name or key placement), since a kept sign-in is never sent to a host someone just typed. Saving a new
 * address or sign-in reads the service again with the connection, then changes the connection and every layer
 * drawn from it in one request: through GOAT nothing is rebuilt; drawn by the browser, every layer's new template
 * comes from its stored resource and the new description. The delivery follows from who could read the service,
 * as for a new one. With the address and sign-in as they are, a save changes only the name and "Can be shown in
 * published projects", without reading the service.
 */
export const useEditConnectionFlow = ({
  connection,
  projectId,
  onSaved,
}: {
  connection: Connection;
  /** The project the dialog is open in, whose layer list is read again after the change. */
  projectId?: string;
  onSaved: () => void;
}): EditConnectionFlow => {
  const { t } = useTranslation("common");
  const { features } = useFeatures();
  // Only for browser delivery, and asked again at save time: another editor may have added layers since.
  const { mutate: reloadLayers } = useConnectionLayers(connection.id);

  const storedKind = connection.auth_kind;
  const storedUsername = connection.secret_hint?.username ?? "";
  const storedKeyIn = connection.config.api_key_in === "header" ? "header" : "query";
  const storedKeyName =
    typeof connection.config.api_key_name === "string" ? connection.config.api_key_name : DEFAULT_KEY_NAME;

  const [address, setAddressValue] = useState(connection.url);
  const [detected, setDetected] = useState<DetectedService>();
  const [customName, setCustomName] = useState<string | null>(null);
  const [authKind, setAuthKind] = useState<AuthKind>(storedKind);
  const [username, setUsername] = useState(storedUsername);
  const [password, setPassword] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiKeyIn, setApiKeyIn] = useState<"query" | "header">(storedKeyIn);
  const [apiKeyName, setApiKeyName] = useState(storedKeyName);
  const [allowPublic, setAllowPublic] = useState(connection.allow_public);
  const [failure, setFailure] = useState<ConnectionFailure>();
  const [failureDetail, setFailureDetail] = useState<string>();
  const [viaGateway, setViaGateway] = useState(false);
  const [detecting, setDetecting] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  /** Bumped on every read and address change, so a slow answer cannot land late. */
  const attempt = useRef(0);

  const kind = connection.kind;
  // Unknown while the features load: never taken as a key that is there.
  const hasSecretsKey = features?.connection_secrets === true;
  const signInAvailable = hasSecretsKey && kind !== "cog";
  /** The sign-in that is sent: none where the form offers none. */
  const signIn: AuthKind = signInAvailable ? authKind : "none";
  const trimmedAddress = address.trim();
  const keyName = apiKeyName.trim() || DEFAULT_KEY_NAME;
  const role = lastRoleSegment(connection.my_role ?? "");

  const typedSecret = signIn === "basic" ? !!password : signIn === "api_key" ? !!apiKey : false;
  const sameSignIn =
    signIn !== "none" &&
    signIn === storedKind &&
    (signIn === "basic"
      ? username.trim() === storedUsername
      : apiKeyIn === storedKeyIn && keyName === storedKeyName);
  const sameHost = signInHost(trimmedAddress) === signInHost(connection.url);
  /** The stored secret goes on: nothing typed over it, for the same host, kind and user name or placement. */
  const keepsSecret = sameSignIn && sameHost && !typedSecret;
  const newHostNeedsSignIn = sameSignIn && !sameHost && !typedSecret;
  /** A new address or sign-in, which only the service read and an apply can store. Where the form offers no
   * sign-in (a server without its secrets key), the stored one counts as unchanged: renaming the connection never
   * drops it. */
  const sourceChanged =
    trimmedAddress !== connection.url ||
    (signInAvailable && (signIn !== storedKind || (signIn !== "none" && !keepsSecret)));
  // Share rights (owners and editors) on a connection drawn through GOAT, or one a sign-in will make so.
  const offersAllowPublic =
    (role === "owner" || role === "editor") && (connection.delivery === "server" || signIn !== "none");
  /** "Can be shown in published projects" changed, counted only while the form shows it. */
  const allowPublicChanged = offersAllowPublic && allowPublic !== connection.allow_public;

  const signInComplete =
    signIn === "basic"
      ? !!username.trim() && (!!password || keepsSecret)
      : signIn === "api_key"
        ? !!apiKeyName.trim() && (!!apiKey || keepsSecret)
        : true;
  const name = customName ?? connection.name;
  const ready = !!trimmedAddress && !!name.trim() && features !== undefined && signInComplete && !isBusy;

  const clearFailure = useCallback(() => {
    setFailure(undefined);
    setFailureDetail(undefined);
  }, []);

  const fail = useCallback((reason: ConnectionFailure, detail?: string | null) => {
    setFailure(reason);
    setFailureDetail(detail ?? undefined);
  }, []);

  /** The inspect request for the form as it stands: the connection always, and the sign-in typed (by our server
   * alone), named as none (the stored one not used), or left out (the stored one, kept). */
  const read = useCallback(async (): Promise<InspectResult | ConnectionFailure> => {
    const body: InspectRequest = { url: trimmedAddress, kind, connection_id: connection.id };
    if (signIn === "none") body.auth_kind = "none";
    else if (!keepsSecret && signIn === "basic")
      Object.assign(body, { auth_kind: "basic", username: username.trim(), password });
    else if (!keepsSecret && signIn === "api_key")
      Object.assign(body, {
        auth_kind: "api_key",
        key: apiKey,
        api_key_in: apiKeyIn,
        api_key_name: keyName,
      });
    const typed = signIn !== "none" && !keepsSecret;
    try {
      // A typed sign-in is read by our server alone, never through documents the browser fetches.
      return typed ? await inspectService(body) : await inspectWithCourier(body);
    } catch (error) {
      const detail = detailOf(error);
      if (detail && NEW_HOST_REFUSALS.has(detail)) toast.error(t("connection_new_host_sign_in"));
      const status = statusOf(error);
      return status === 400 || status === 422 ? "invalid" : "unreachable";
    }
  }, [
    trimmedAddress,
    kind,
    connection.id,
    signIn,
    keepsSecret,
    username,
    password,
    apiKey,
    apiKeyIn,
    keyName,
    t,
  ]);

  const detect = useCallback(async () => {
    if (!trimmedAddress || !signInComplete || newHostNeedsSignIn) return;
    const current = ++attempt.current;
    setDetecting(true);
    clearFailure();
    const answer = await read();
    if (current !== attempt.current) return;
    setDetecting(false);
    if (typeof answer === "string") return fail(answer);
    if (answer.state === "described" && answer.description)
      return setDetected(detectedFrom(answer.description));
    fail(failureOf(answer), answer.detail);
  }, [trimmedAddress, signInComplete, newHostNeedsSignIn, read, clearFailure, fail]);

  const setAddress = useCallback(
    (value: string) => {
      attempt.current += 1;
      setAddressValue(value);
      setDetected(undefined);
      setDetecting(false);
      setViaGateway(false);
      clearFailure();
    },
    [clearFailure]
  );

  /** The live layers of a browser delivered connection, each placed again from its stored resource. */
  const rebuiltLayers = useCallback(
    async (description: ServiceDescription): Promise<ConnectionApplyLayer[] | undefined> => {
      const stored = await reloadLayers();
      if (!stored) return undefined;
      const layers: ConnectionApplyLayer[] = [];
      for (let start = 0; start < stored.length; start += RESOLVE_BATCH) {
        const batch = stored.slice(start, start + RESOLVE_BATCH);
        const results = await resolveLayers(
          description,
          batch.map((layer) => layer.resource)
        );
        batch.forEach((layer, index) => layers.push(applyLayer(layer, results[index])));
      }
      return layers;
    },
    [reloadLayers]
  );

  /** The name and "Can be shown in published projects" alone: the connection's source and status stay. */
  const saveSettings = useCallback(async () => {
    const trimmedName = name.trim();
    const changes = {
      ...(trimmedName !== connection.name ? { name: trimmedName } : {}),
      ...(allowPublicChanged ? { allow_public: allowPublic } : {}),
    };
    if (Object.keys(changes).length) {
      setIsBusy(true);
      try {
        await updateConnection(connection.id, changes);
      } catch (error) {
        setIsBusy(false);
        toast.error(detailOf(error) ?? t("error"));
        return;
      }
      await refreshConnections();
      refreshContentFeed();
      setIsBusy(false);
    }
    onSaved();
  }, [name, connection.name, connection.id, allowPublicChanged, allowPublic, onSaved, t]);

  const save = useCallback(async () => {
    if (!ready) return;
    if (!sourceChanged) return saveSettings();
    const url = trimmedAddress;
    const current = ++attempt.current;
    setIsBusy(true);
    setDetecting(false);
    setViaGateway(false);
    clearFailure();
    const done = (reason?: ConnectionFailure, detail?: string | null) => {
      setIsBusy(false);
      if (reason && current === attempt.current) fail(reason, detail);
    };

    const answer = await read();
    if (current !== attempt.current) return done();
    if (typeof answer === "string") return done(answer);
    const description = answer.state === "described" ? answer.description : undefined;
    if (!description) return done(failureOf(answer), answer.detail);
    setDetected(detectedFrom(description));

    const chosen = await chooseDelivery({ answer, kind, signedIn: signIn !== "none", hasSecretsKey });
    if (typeof chosen === "string") return done(chosen);
    const { delivery } = chosen;
    if (current !== attempt.current) return done();
    setViaGateway(chosen.viaGateway);

    let layers: ConnectionApplyLayer[] = [];
    // A WFS connection's layers are copies in GOAT with no address of their own, whatever its delivery.
    if (delivery === "browser" && kind !== "wfs") {
      let rebuilt: ConnectionApplyLayer[] | undefined;
      try {
        rebuilt = await rebuiltLayers(description);
      } catch (error) {
        toast.error(detailOf(error) ?? t("error"));
        return done();
      }
      // The layer list did not answer: without every layer core refuses the change.
      if (!rebuilt) {
        toast.error(t("error"));
        return done();
      }
      layers = rebuilt;
    }
    if (current !== attempt.current) return done();

    const trimmedName = name.trim();
    const body: ConnectionApply = {
      url,
      ...(trimmedName !== connection.name ? { name: trimmedName } : {}),
      auth_kind: signIn,
      ...(signIn === "basic" && !keepsSecret ? { secret: { username: username.trim(), password } } : {}),
      ...(signIn === "api_key" && !keepsSecret ? { secret: { key: apiKey } } : {}),
      // Merged into the stored settings by core: a field sent as null is removed.
      config: {
        version: description.version ?? null,
        title: titleAsName(description.title),
        layer_count: description.layers.length,
        ...(signIn === "api_key" ? { api_key_in: apiKeyIn, api_key_name: keyName } : {}),
      },
      delivery,
      layers,
    };
    try {
      await applyConnection(connection.id, body);
    } catch (error) {
      const detail = detailOf(error);
      const reason = detail ? CORE_REFUSALS.get(detail) : undefined;
      if (!reason)
        toast.error(
          detail && NEW_HOST_REFUSALS.has(detail)
            ? t("connection_new_host_sign_in")
            : addressCharactersRefused(error)
              ? t("address_characters_not_allowed")
              : (detail ?? t("error"))
        );
      return done(reason);
    }
    if (allowPublicChanged) {
      try {
        await updateConnection(connection.id, { allow_public: allowPublic });
      } catch (error) {
        // The address and sign-in are saved; only the published projects setting is not.
        toast.error(detailOf(error) ?? t("error"));
      }
    }
    // Read before the view opens again, so it opens on the new address.
    await refreshConnections();
    refreshContentFeed();
    if (projectId) void mutate(projectLayersKey(projectId));
    setIsBusy(false);
    onSaved();
  }, [
    ready,
    sourceChanged,
    saveSettings,
    trimmedAddress,
    clearFailure,
    fail,
    read,
    signIn,
    kind,
    hasSecretsKey,
    rebuiltLayers,
    name,
    connection.name,
    connection.id,
    allowPublicChanged,
    keepsSecret,
    username,
    password,
    apiKey,
    apiKeyIn,
    keyName,
    allowPublic,
    projectId,
    onSaved,
    t,
  ]);

  const reset = useCallback(() => {
    attempt.current += 1;
    setAddressValue(connection.url);
    setDetected(undefined);
    setCustomName(null);
    setAuthKind(storedKind);
    setUsername(storedUsername);
    setPassword("");
    setApiKey("");
    setApiKeyIn(storedKeyIn);
    setApiKeyName(storedKeyName);
    setAllowPublic(connection.allow_public);
    setDetecting(false);
    setIsBusy(false);
    setViaGateway(false);
    clearFailure();
  }, [
    connection.url,
    connection.allow_public,
    storedKind,
    storedUsername,
    storedKeyIn,
    storedKeyName,
    clearFailure,
  ]);

  const action = useMemo(() => ({ label: t("save"), disabled: !ready, run: save }), [t, ready, save]);

  const keyLast4 = connection.secret_hint?.key_last4;

  return {
    action,
    isBusy,
    reset,
    form: {
      address,
      setAddress,
      detect,
      detecting,
      detected,
      kind,
      // A connection keeps its kind.
      setKind: () => undefined,
      modeChoice: false,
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
      failure,
      failureDetail,
      viaGateway,
      passwordPlaceholder:
        signIn === "basic" && sameSignIn && sameHost ? t("connection_password_saved") : undefined,
      keyPlaceholder:
        signIn === "api_key" && sameSignIn && sameHost
          ? keyLast4
            ? t("connection_key_saved", { last4: keyLast4, interpolation: { escapeValue: false } })
            : t("connection_key_saved_no_ending")
          : undefined,
      newHostNeedsSignIn,
      allowPublic: offersAllowPublic ? allowPublic : undefined,
      setAllowPublic,
    },
  };
};
