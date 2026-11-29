/**
 * LLM (chatbot) configurations: load, save and delete them, and build the LLM settings
 * sent with chat and code generation requests. Configurations are stored on the
 * server (/api/chatbot-configs) when remote sync is on, with a copy in workspace
 * storage; without remote sync, or when the server fails, they are kept in the browser.
 * The server holds the API keys of server-saved configurations; requests then refer
 * to them by configuration id (credential_id).
 */
import { INLUMEN_API_URL } from "@/config/api";
import { apiFetch } from "@/lib/apiFetch";
import { toast } from "sonner";
import { getWorkspaceStorage, captureWorkspaceGeneration, isWorkspaceGenerationCurrent, type WorkspaceStorage } from '@/lib/workspaceStorage';

/** Supported LLM provider kinds; every provider uses an OpenAI-compatible API. */
export type LLMProvider = "openrouter" | "ollama_cloud" | "custom";
/** Id of the configuration supplied by the deployment. It is read-only and cannot be created, edited or deleted here. */
export const APPLICATION_LLM_ID = "application-llm";

/**
 * One LLM configuration as used by the UI. `apiKey` is only set for keys typed in this
 * browser; for server-saved configurations `hasApiKey` tells whether the server holds one.
 */
export interface ChatbotConfig {
  id?: string;
  name: string;
  provider: LLMProvider;
  model: string;
  codegenModel?: string;
  openrouterProviderOnly?: string[];
  codegenOpenrouterProviderOnly?: string[];
  baseUrl: string;
  apiKey?: string;
  hasApiKey?: boolean;
  readOnly?: boolean;
  applicationProvided?: boolean;
  system_prompt?: string;
  temperature?: number;
}

/**
 * LLM settings in the snake_case form sent to the backend. Holds either `api_key`
 * or `credential_id` (the configuration id whose key the server holds).
 */
export interface LLMRequestConfig extends Record<string, unknown> {
  provider: LLMProvider;
  model: string;
  base_url: string;
  api_key?: string;
  credential_id?: string;
  timeout_seconds?: number;
  model_family: string;
  supports_function_calling: boolean;
  supports_json_output: boolean;
  supports_structured_output: boolean;
  supports_vision: boolean;
  openrouter_provider_only?: string[];
}

/** Display label, default base URL, default model and description for each provider. */
export const LLM_PROVIDER_DETAILS: Record<
  LLMProvider,
  { label: string; baseUrl: string; defaultModel: string; description: string }
> = {
  openrouter: {
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    defaultModel: "gpt-oss-120b",
    description: "OpenAI-compatible router for multiple hosted model providers.",
  },
  ollama_cloud: {
    label: "Ollama Cloud",
    baseUrl: "https://ollama.com/v1",
    defaultModel: "gpt-oss:120b",
    description: "Ollama-hosted cloud models through the OpenAI-compatible endpoint.",
  },
  custom: {
    label: "Custom / On premise",
    baseUrl: "",
    defaultModel: "",
    description: "Any OpenAI-compatible endpoint exposed by your deployment.",
  },
};

const LOCAL_CONFIG_KEY = "inlumen-chatbot-config-overrides";
const LOCAL_ONLY_CONFIGS_KEY = "inlumen-chatbot-local-configs";
const REMOTE_CONFIG_CACHE_KEY = "inlumen-chatbot-remote-config-cache";
const LEGACY_SESSION_API_KEYS_KEY = "inlumen-chatbot-session-api-keys";
const SELECTED_CONFIG_KEY = "inlumen-selected-chatbot-config-id";
const REMOTE_CONFIG_SYNC_ENABLED =
  String(import.meta.env.VITE_ENABLE_REMOTE_CHATBOT_CONFIG_SYNC ?? "true").trim().toLowerCase() !==
  "false";

type StoredConfigValues = Partial<
  Pick<
    ChatbotConfig,
    | "provider"
    | "baseUrl"
    | "apiKey"
    | "codegenModel"
    | "openrouterProviderOnly"
    | "codegenOpenrouterProviderOnly"
  >
>;

const normalizeProviderOnly = (value: unknown): string[] => {
  const values = Array.isArray(value) ? value : typeof value === "string" ? value.split(",") : [];
  return Array.from(new Set(values.map((item) => String(item).trim().toLowerCase()).filter(Boolean)));
};

const getLocalStorage = (): WorkspaceStorage | null => {
  if (typeof window === "undefined") return null;
  try {
    return getWorkspaceStorage();
  } catch {
    return null;
  }
};

const getSessionStorage = (): WorkspaceStorage | null => {
  if (typeof window === "undefined") return null;
  try {
    return getWorkspaceStorage('sessionStorage');
  } catch {
    return null;
  }
};

const readStoredConfigValues = (): Record<string, StoredConfigValues> => {
  const storage = getLocalStorage();
  if (!storage) return {};
  try {
    const raw = JSON.parse(storage.getItem(LOCAL_CONFIG_KEY) || "{}");
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
    return Object.fromEntries(
      Object.entries(raw as Record<string, unknown>).map(([key, value]) => {
        if (!value || typeof value !== "object" || Array.isArray(value)) {
          return [key, {}];
        }
        const item = value as Record<string, unknown>;
        return [
          key,
          {
            provider: typeof item.provider === "string" ? item.provider as LLMProvider : undefined,
            baseUrl: typeof item.baseUrl === "string" ? item.baseUrl : undefined,
            apiKey: typeof item.apiKey === "string"
              ? item.apiKey
              : typeof item.api_key === "string"
                ? item.api_key
                : undefined,
            codegenModel: typeof item.codegenModel === "string"
              ? item.codegenModel
              : typeof item.codegen_model === "string"
                ? item.codegen_model
                : undefined,
            openrouterProviderOnly: normalizeProviderOnly(
              item.openrouterProviderOnly ?? item.openrouter_provider_only,
            ),
            codegenOpenrouterProviderOnly: normalizeProviderOnly(
              item.codegenOpenrouterProviderOnly ?? item.codegen_openrouter_provider_only,
            ),
          },
        ];
      }),
    );
  } catch {
    return {};
  }
};

const writeStoredConfigValues = (values: Record<string, StoredConfigValues>) => {
  const storage = getLocalStorage();
  if (!storage) return;
  try {
    storage.setItem(LOCAL_CONFIG_KEY, JSON.stringify(values));
  } catch {
    // Ignore storage write failures so invalid or unavailable browser storage does not break the app.
  }
};

const readLegacySessionApiKeys = (): Record<string, string> => {
  const storage = getSessionStorage();
  if (!storage) return {};
  try {
    const raw = JSON.parse(storage.getItem(LEGACY_SESSION_API_KEYS_KEY) || "{}");
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
    return Object.fromEntries(
      Object.entries(raw as Record<string, unknown>).flatMap(([key, value]) =>
        typeof value === "string" ? [[key, value]] : []
      ),
    );
  } catch {
    return {};
  }
};

const deleteLegacySessionApiKey = (storageKey: string) => {
  const storage = getSessionStorage();
  if (!storage) return;
  try {
    const values = readLegacySessionApiKeys();
    delete values[storageKey];
    storage.setItem(LEGACY_SESSION_API_KEYS_KEY, JSON.stringify(values));
  } catch {
    // Ignore legacy cleanup failures.
  }
};

const readLocalOnlyConfigs = (): ChatbotConfig[] => {
  const storage = getLocalStorage();
  if (!storage) return [];
  try {
    const raw = JSON.parse(storage.getItem(LOCAL_ONLY_CONFIGS_KEY) || "[]");
    if (!Array.isArray(raw)) return [];
    return raw.flatMap((item) => {
      if (!item || typeof item !== "object" || Array.isArray(item)) return [];
      return [normalizeConfig(item as Partial<ChatbotConfig> & Record<string, unknown>)];
    });
  } catch {
    return [];
  }
};

const writeLocalOnlyConfigs = (configs: ChatbotConfig[]) => {
  const storage = getLocalStorage();
  if (!storage) return;
  try {
    storage.setItem(LOCAL_ONLY_CONFIGS_KEY, JSON.stringify(configs));
  } catch {
    // Ignore storage write failures so callers can continue using in-memory state.
  }
};

const readCachedRemoteConfigs = (): ChatbotConfig[] => {
  const storage = getLocalStorage();
  if (!storage) return [];
  try {
    const raw = JSON.parse(storage.getItem(REMOTE_CONFIG_CACHE_KEY) || "[]");
    if (!Array.isArray(raw)) return [];
    return raw.flatMap((item) => {
      if (!item || typeof item !== "object" || Array.isArray(item)) return [];
      return [normalizeConfig(item as Partial<ChatbotConfig> & Record<string, unknown>)];
    });
  } catch {
    return [];
  }
};

const writeCachedRemoteConfigs = (configs: ChatbotConfig[]) => {
  const storage = getLocalStorage();
  if (!storage) return;
  try {
    storage.setItem(REMOTE_CONFIG_CACHE_KEY, JSON.stringify(configs));
  } catch {
    // Ignore storage write failures so callers can continue using in-memory state.
  }
};

const makeLocalConfigId = () => {
  if (typeof crypto.randomUUID === "function") {
    return `local:${crypto.randomUUID()}`;
  }
  // randomUUID exists only in secure contexts (HTTPS, localhost);
  // getRandomValues exists in every context, unlike Math.random it is not predictable.
  const random = crypto.getRandomValues(new Uint32Array(2));
  return `local:${Date.now()}-${random[0].toString(36)}${random[1].toString(36)}`;
};

const isLocalConfigId = (id?: string) => Boolean(id?.startsWith("local:"));

const configStorageKey = (config: Pick<ChatbotConfig, "name" | "model"> & { id?: string }) =>
  config.id ? `id:${config.id}` : `draft:${config.name}:${config.model}`;

const normalizeProvider = (provider?: string | null): LLMProvider => {
  const normalized = (provider || "").toLowerCase().replace("-", "_");
  if (normalized === "openrouter" || normalized === "open_router") return "openrouter";
  if (normalized === "ollama_cloud" || normalized === "ollama") return "ollama_cloud";
  return "custom";
};

const normalizeOpenRouterModel = (model: string) => {
  const aliases: Record<string, string> = {
    "gpt-4o": "openai/gpt-4o",
    "gpt-4o-mini": "openai/gpt-4o-mini",
    "gpt-oss-120b": "openai/gpt-oss-120b",
    "gpt-oss:120b": "openai/gpt-oss-120b",
    "gpt-oss-20b": "openai/gpt-oss-20b",
    "gpt-oss:20b": "openai/gpt-oss-20b",
  };
  return aliases[model.toLowerCase()] || model;
};

const errorToMessage = (error: unknown) => {
  if (error instanceof Error) return error.message;
  if (error && typeof error === "object" && "message" in error) {
    return String((error as { message?: unknown }).message || "Unknown error occurred");
  }
  return "Unknown error occurred";
};

/** New, unsaved OpenRouter configuration with the default model and no API key. */
export const getDefaultChatbotConfig = (): ChatbotConfig => ({
  name: "OpenRouter",
  provider: "openrouter",
  model: LLM_PROVIDER_DETAILS.openrouter.defaultModel,
  codegenModel: "",
  openrouterProviderOnly: [],
  codegenOpenrouterProviderOnly: [],
  baseUrl: LLM_PROVIDER_DETAILS.openrouter.baseUrl,
  apiKey: "",
});

const normalizeConfig = (config: Partial<ChatbotConfig> & Record<string, unknown>): ChatbotConfig => {
  const id = typeof config.id === "string" ? config.id : undefined;
  const applicationProvided = id === APPLICATION_LLM_ID;
  const isRemoteConfig = Boolean(id && !isLocalConfigId(id) && REMOTE_CONFIG_SYNC_ENABLED);
  const storageKey = configStorageKey({
    id,
    name: String(config.name || "OpenRouter"),
    model: String(config.model || LLM_PROVIDER_DETAILS.openrouter.defaultModel),
  });
  const stored = applicationProvided ? {} : readStoredConfigValues()[storageKey] || {};
  const legacySessionApiKey = applicationProvided ? "" : readLegacySessionApiKeys()[storageKey] || "";

  const provider = normalizeProvider(
    (config.provider as string | undefined) || stored.provider || "openrouter"
  );
  const providerDefaults = LLM_PROVIDER_DETAILS[provider];
  const rawModel = String(config.model || providerDefaults.defaultModel || "");
  const model =
    provider === "openrouter" && rawModel.toLowerCase() === "llama3.1"
      ? providerDefaults.defaultModel
      : provider === "openrouter"
        ? normalizeOpenRouterModel(rawModel)
        : rawModel;
  const baseUrl = String(
    (config.baseUrl as string | undefined) ||
      (config.base_url as string | undefined) ||
      stored.baseUrl ||
      providerDefaults.baseUrl
  );

  return {
    id: typeof config.id === "string" ? config.id : undefined,
    name: String(config.name || providerDefaults.label),
    provider,
    model,
    codegenModel: String(
      (config.codegenModel as string | undefined) ||
        (config.codegen_model as string | undefined) ||
        stored.codegenModel ||
        ""
    ).trim(),
    openrouterProviderOnly: normalizeProviderOnly(
      config.openrouterProviderOnly ??
        config.openrouter_provider_only ??
        stored.openrouterProviderOnly,
    ),
    codegenOpenrouterProviderOnly: normalizeProviderOnly(
      config.codegenOpenrouterProviderOnly ??
        config.codegen_openrouter_provider_only ??
        stored.codegenOpenrouterProviderOnly,
    ),
    baseUrl,
    // A remotely saved key is intentionally never recovered from browser
    // storage. It stays encrypted in the gateway and is addressed by config id.
    apiKey: applicationProvided ? "" : String(
      (config.apiKey as string | undefined) ||
        (config.api_key as string | undefined) ||
        (isRemoteConfig ? "" : stored.apiKey) ||
        (isRemoteConfig ? "" : legacySessionApiKey) ||
        ""
    ),
    hasApiKey: Boolean(
      config.hasApiKey || config.has_api_key || config.apiKey || config.api_key ||
      (!isRemoteConfig && (stored.apiKey || legacySessionApiKey)),
    ),
    readOnly: applicationProvided || Boolean(config.readOnly || config.read_only),
    applicationProvided,
    system_prompt: typeof config.system_prompt === "string" ? config.system_prompt : "",
    temperature: typeof config.temperature === "number" ? config.temperature : 0.7,
  };
};

const persistLocalConfigValues = (config: ChatbotConfig) => {
  const values = readStoredConfigValues();
  const storageKey = configStorageKey(config);
  const remote = Boolean(config.id && !isLocalConfigId(config.id) && REMOTE_CONFIG_SYNC_ENABLED);
  values[storageKey] = {
    provider: config.provider,
    baseUrl: config.baseUrl,
    ...(remote ? {} : { apiKey: config.apiKey || "" }),
    codegenModel: config.codegenModel || "",
    openrouterProviderOnly: config.openrouterProviderOnly || [],
    codegenOpenrouterProviderOnly: config.codegenOpenrouterProviderOnly || [],
  };
  writeStoredConfigValues(values);
  deleteLegacySessionApiKey(storageKey);
};

const deleteLocalConfigValues = (id: string) => {
  const values = readStoredConfigValues();
  delete values[`id:${id}`];
  writeStoredConfigValues(values);
  deleteLegacySessionApiKey(`id:${id}`);
};

const createLocalOnlyConfig = (config: ChatbotConfig): ChatbotConfig => {
  const savedConfig = normalizeConfig({
    ...config,
    id: makeLocalConfigId(),
  });
  writeLocalOnlyConfigs([savedConfig, ...readLocalOnlyConfigs()]);
  persistLocalConfigValues(savedConfig);
  return savedConfig;
};

const updateLocalOnlyConfig = (config: ChatbotConfig): ChatbotConfig => {
  const savedConfig = normalizeConfig(config as Partial<ChatbotConfig> & Record<string, unknown>);
  const configs = readLocalOnlyConfigs();
  const nextConfigs = configs.some((item) => item.id === savedConfig.id)
    ? configs.map((item) => (item.id === savedConfig.id ? savedConfig : item))
    : [savedConfig, ...configs];
  writeLocalOnlyConfigs(nextConfigs);
  persistLocalConfigValues(savedConfig);
  return savedConfig;
};

const deleteLocalOnlyConfig = (id: string) => {
  writeLocalOnlyConfigs(readLocalOnlyConfigs().filter((config) => config.id !== id));
  deleteLocalConfigValues(id);
};

const upsertCachedRemoteConfig = (config: ChatbotConfig): ChatbotConfig => {
  const savedConfig = normalizeConfig(config as Partial<ChatbotConfig> & Record<string, unknown>);
  const configs = readCachedRemoteConfigs();
  const nextConfigs = configs.some((item) => item.id === savedConfig.id)
    ? configs.map((item) => (item.id === savedConfig.id ? savedConfig : item))
    : [savedConfig, ...configs];
  writeCachedRemoteConfigs(nextConfigs);
  persistLocalConfigValues(savedConfig);
  return savedConfig;
};

const deleteCachedRemoteConfig = (id: string) => {
  writeCachedRemoteConfigs(readCachedRemoteConfigs().filter((config) => config.id !== id));
  deleteLocalConfigValues(id);
};

/** Id of the configuration last selected in this workspace, or null. Reads workspace storage. */
export const readSelectedChatbotConfigId = (): string | null => {
  const storage = getLocalStorage();
  if (!storage) return null;
  try {
    const value = storage.getItem(SELECTED_CONFIG_KEY);
    return value && value.trim() ? value : null;
  } catch {
    return null;
  }
};

/** Saves the selected configuration id in workspace storage; a missing id removes it. Write errors are ignored. */
export const writeSelectedChatbotConfigId = (id?: string | null) => {
  const storage = getLocalStorage();
  if (!storage) return;
  try {
    if (id) {
      storage.setItem(SELECTED_CONFIG_KEY, id);
    } else {
      storage.removeItem(SELECTED_CONFIG_KEY);
    }
  } catch {
    // Ignore storage write failures so selection changes do not break the app.
  }
};

const chatbotConfigUrl = (id?: string) =>
  id
    ? `${INLUMEN_API_URL}/api/chatbot-configs/${encodeURIComponent(id)}`
    : `${INLUMEN_API_URL}/api/chatbot-configs`;

const backendConfigPayload = (config: ChatbotConfig) => ({
  name: config.name,
  provider: config.provider,
  model: config.model,
  codegenModel: config.codegenModel || "",
  codegen_model: config.codegenModel || "",
  openrouterProviderOnly: config.openrouterProviderOnly || [],
  openrouter_provider_only: config.openrouterProviderOnly || [],
  codegenOpenrouterProviderOnly: config.codegenOpenrouterProviderOnly || [],
  codegen_openrouter_provider_only: config.codegenOpenrouterProviderOnly || [],
  baseUrl: config.baseUrl,
  system_prompt: config.system_prompt || "",
  temperature: config.temperature ?? 0.7,
  // The server encrypts this separately from configuration metadata and never
  // returns it. Omit an empty value so edits do not erase an existing key.
  ...(config.apiKey ? { api_key: config.apiKey } : {}),
});

const readBackendError = async (response: Response) => {
  const text = await response.text().catch(() => "");
  if (!text) return `${response.status} ${response.statusText}`;
  try {
    const payload = JSON.parse(text);
    return payload?.error?.message || payload?.error || text;
  } catch {
    return text;
  }
};

const configFromBackendPayload = (
  payload: unknown,
  localValues?: Pick<
    ChatbotConfig,
    | "apiKey"
    | "baseUrl"
    | "provider"
    | "codegenModel"
    | "openrouterProviderOnly"
    | "codegenOpenrouterProviderOnly"
  >,
): ChatbotConfig => {
  const raw = (payload && typeof payload === "object" && "config" in payload)
    ? (payload as { config?: unknown }).config
    : payload;
  const config = normalizeConfig((raw || {}) as Partial<ChatbotConfig> & Record<string, unknown>);
  return {
    ...config,
    provider: localValues?.provider || config.provider,
    baseUrl: localValues?.baseUrl || config.baseUrl,
    // The response never contains a plaintext key. Do not retain the key that
    // may have been supplied in the save request either.
    apiKey: "",
    hasApiKey: Boolean(config.hasApiKey),
    codegenModel: localValues?.codegenModel || config.codegenModel || "",
    openrouterProviderOnly:
      localValues?.openrouterProviderOnly || config.openrouterProviderOnly || [],
    codegenOpenrouterProviderOnly:
      localValues?.codegenOpenrouterProviderOnly || config.codegenOpenrouterProviderOnly || [],
  };
};

const fetchBackendConfigs = async (): Promise<ChatbotConfig[]> => {
  const response = await apiFetch(chatbotConfigUrl(), { method: "GET" });
  if (!response.ok) throw new Error(await readBackendError(response));
  const payload = await response.json().catch(() => ({}));
  const configs = Array.isArray(payload?.configs) ? payload.configs : [];
  return configs.map((item: Record<string, unknown>) => normalizeConfig(item));
};

const fetchBackendConfig = async (id: string): Promise<ChatbotConfig> => {
  const response = await apiFetch(chatbotConfigUrl(id), { method: "GET" });
  if (!response.ok) throw new Error(await readBackendError(response));
  return configFromBackendPayload(await response.json().catch(() => ({})));
};

const createBackendConfig = async (config: ChatbotConfig): Promise<ChatbotConfig> => {
  const response = await apiFetch(chatbotConfigUrl(), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(backendConfigPayload(config)),
  });
  if (!response.ok) throw new Error(await readBackendError(response));
  return configFromBackendPayload(await response.json().catch(() => ({})), config);
};

const updateBackendConfig = async (config: ChatbotConfig): Promise<ChatbotConfig> => {
  if (!config.id) throw new Error("Missing configuration id");
  const response = await apiFetch(chatbotConfigUrl(config.id), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(backendConfigPayload(config)),
  });
  if (!response.ok) throw new Error(await readBackendError(response));
  return configFromBackendPayload(await response.json().catch(() => ({})), config);
};

const deleteBackendConfig = async (id: string): Promise<void> => {
  const response = await apiFetch(chatbotConfigUrl(id), { method: "DELETE" });
  if (!response.ok) throw new Error(await readBackendError(response));
};

const getAvailableConfigs = (remoteConfigs: ChatbotConfig[] = readCachedRemoteConfigs()) => {
  const configs = [
    ...readLocalOnlyConfigs(),
    ...remoteConfigs,
  ];
  configs.forEach(persistLocalConfigValues);
  return configs;
};

/**
 * LLM settings for Pipeline Chat requests. Throws an Error with a user-facing message
 * when provider, model, base URL or API key are missing.
 */
export const buildLLMRequestConfig = (config: ChatbotConfig): LLMRequestConfig => {
  const normalizedConfig = normalizeConfig(config as Partial<ChatbotConfig> & Record<string, unknown>);
  if (!normalizedConfig.provider || !normalizedConfig.model || !normalizedConfig.baseUrl) {
    throw new Error("Complete the LLM provider, model, and base URL in Settings before using LLM features.");
  }
  if (!normalizedConfig.apiKey && !(normalizedConfig.id && normalizedConfig.hasApiKey)) {
    throw new Error("Enter an LLM API key in Settings before using Pipeline Chat.");
  }
  const requestConfig: LLMRequestConfig = {
    provider: normalizedConfig.provider,
    model: normalizedConfig.model,
    base_url: normalizedConfig.baseUrl,
    model_family: "unknown",
    supports_function_calling: true,
    supports_json_output: true,
    supports_structured_output: true,
    supports_vision: false,
  };
  if (normalizedConfig.apiKey) {
    requestConfig.api_key = normalizedConfig.apiKey;
  } else if (normalizedConfig.id) {
    requestConfig.credential_id = normalizedConfig.id;
  }
  if (normalizedConfig.provider === "openrouter" && normalizedConfig.openrouterProviderOnly?.length) {
    requestConfig.openrouter_provider_only = normalizedConfig.openrouterProviderOnly;
  }
  return requestConfig;
};

/**
 * LLM settings for code generation: uses `codegenModel` and its own OpenRouter provider
 * list, with a 180 s timeout. Throws an Error with a user-facing message when the code
 * generation model, provider, base URL or API key are missing.
 */
export const buildCodegenLLMRequestConfig = (config: ChatbotConfig): LLMRequestConfig => {
  const normalizedConfig = normalizeConfig(
    config as Partial<ChatbotConfig> & Record<string, unknown>,
  );
  const codegenModel = normalizedConfig.codegenModel?.trim();
  if (!codegenModel) {
    throw new Error(
      "Code Generation Model is required before script generation can run.",
    );
  }
  if (!normalizedConfig.provider || !normalizedConfig.baseUrl) {
    throw new Error(
      "Complete the LLM provider and base URL in Settings before using code generation.",
    );
  }
  if (!normalizedConfig.apiKey && !(normalizedConfig.id && normalizedConfig.hasApiKey)) {
    throw new Error(
      "Enter an LLM API key in Settings before using code generation.",
    );
  }
  const normalizedCodegenModel = normalizedConfig.provider === "openrouter"
    ? normalizeOpenRouterModel(codegenModel)
    : codegenModel;
  const requestConfig: LLMRequestConfig = {
    provider: normalizedConfig.provider,
    model: normalizedCodegenModel,
    base_url: normalizedConfig.baseUrl,
    model_family: "code",
    supports_function_calling: true,
    supports_json_output: true,
    supports_structured_output: true,
    supports_vision: false,
    timeout_seconds: 180,
  };
  if (normalizedConfig.apiKey) {
    requestConfig.api_key = normalizedConfig.apiKey;
  } else if (normalizedConfig.id) {
    requestConfig.credential_id = normalizedConfig.id;
  }
  if (
    normalizedConfig.provider === "openrouter" &&
    normalizedConfig.codegenOpenrouterProviderOnly?.length
  ) {
    requestConfig.openrouter_provider_only = normalizedConfig.codegenOpenrouterProviderOnly;
  }
  return requestConfig;
};


/** Display label of a provider, for example "OpenRouter". */
export const formatProviderLabel = (provider: LLMProvider) => LLM_PROVIDER_DETAILS[provider].label;

const errorMessage = (error: unknown) => {
  const text = (error instanceof Error ? error.message : String(error)).trim();
  return /[.!?]$/.test(text) ? text : `${text}.`;
};

/**
 * All configurations: browser-only ones first, then server ones. On a server error it
 * shows a toast and returns the cached copy. Returns [] if the workspace changed
 * during the request.
 */
export const fetchChatbotConfigs = async (): Promise<ChatbotConfig[]> => {
  const generation = captureWorkspaceGeneration();
  const cachedRemoteConfigs = readCachedRemoteConfigs();
  if (!REMOTE_CONFIG_SYNC_ENABLED) {
    return getAvailableConfigs(cachedRemoteConfigs);
  }

  try {
    const remoteConfigs = await fetchBackendConfigs();
    if (!isWorkspaceGenerationCurrent(generation)) return [];
    writeCachedRemoteConfigs(remoteConfigs);
    return getAvailableConfigs(remoteConfigs);
  } catch (error) {
    if (!isWorkspaceGenerationCurrent(generation)) return [];
    console.warn("Falling back to locally cached chatbot configurations:", error);
    toast.error("Could not load model configurations", {
      id: "chatbot-configs-load",
      description: `${errorMessage(error)} Showing the copy saved in this browser.`,
    });
    return getAvailableConfigs(cachedRemoteConfigs);
  }
};

/**
 * One configuration by id. Browser-only ids are read from storage; others are fetched
 * from the server and cached, with a toast and the cached copy on error. Returns null
 * if not found or if the workspace changed during the request.
 */
export const fetchChatbotConfig = async (id: string): Promise<ChatbotConfig | null> => {
  const generation = captureWorkspaceGeneration();
  if (isLocalConfigId(id)) {
    return readLocalOnlyConfigs().find((config) => config.id === id) || null;
  }

  const cachedRemoteConfig = readCachedRemoteConfigs().find((config) => config.id === id) || null;
  if (!REMOTE_CONFIG_SYNC_ENABLED) {
    return cachedRemoteConfig;
  }

  try {
    const remoteConfig = await fetchBackendConfig(id);
    if (!isWorkspaceGenerationCurrent(generation)) return null;
    const savedConfig = upsertCachedRemoteConfig(remoteConfig);
    return savedConfig;
  } catch (error) {
    if (!isWorkspaceGenerationCurrent(generation)) return null;
    console.error("Error fetching chatbot configuration:", error);
    toast.error("Could not load the model configuration", {
      id: `chatbot-config-load-${id}`,
      description: `${errorMessage(error)}${cachedRemoteConfig ? " Showing the copy saved in this browser." : ""}`,
    });
    return cachedRemoteConfig;
  }
};

/**
 * Saves a new configuration on the server, or in the browser when remote sync is off or
 * the server request fails. Shows a success toast. Throws for the application LLM or
 * missing fields. Returns null if the workspace changed during the request.
 */
export const createChatbotConfig = async (config: ChatbotConfig): Promise<ChatbotConfig | null> => {
  if (config.id === APPLICATION_LLM_ID) {
    throw new Error("Application-provided LLM is managed by your administrator.");
  }
  const generation = captureWorkspaceGeneration();
  if (!config.name || !config.model || !config.baseUrl) {
    throw new Error("Missing required configuration fields");
  }

  if (!REMOTE_CONFIG_SYNC_ENABLED) {
    const savedConfig = createLocalOnlyConfig(config);
    toast.success("Configuration saved successfully");
    return savedConfig;
  }

  try {
    const savedConfig = await createBackendConfig(config);
    if (!isWorkspaceGenerationCurrent(generation)) return null;
    upsertCachedRemoteConfig(savedConfig);
    persistLocalConfigValues(savedConfig);
    toast.success("Configuration saved successfully");
    return savedConfig;
  } catch (error) {
    if (!isWorkspaceGenerationCurrent(generation)) return null;
    console.error("Error creating chatbot configuration:", error);
    const savedConfig = createLocalOnlyConfig(config);
    toast.success("Configuration saved locally", {
      description: `Remote save failed: ${errorToMessage(error)}`,
    });
    return savedConfig;
  }
};

/**
 * Updates a saved configuration (server or browser, as for create) and shows a toast.
 * If the server request fails, the change is saved in the browser only. Returns null
 * when the config has no id or the workspace changed during the request.
 */
export const updateChatbotConfig = async (config: ChatbotConfig): Promise<ChatbotConfig | null> => {
  if (config.id === APPLICATION_LLM_ID) {
    throw new Error("Application-provided LLM is managed by your administrator.");
  }
  const generation = captureWorkspaceGeneration();
  if (!config.id) return null;
  if (!config.name || !config.model || !config.baseUrl) {
    throw new Error("Missing required configuration fields");
  }

  if (isLocalConfigId(config.id)) {
    const savedConfig = updateLocalOnlyConfig(config);
    toast.success("Configuration updated locally");
    return savedConfig;
  }

  if (!REMOTE_CONFIG_SYNC_ENABLED) {
    const savedConfig = upsertCachedRemoteConfig(config);
    toast.success("Configuration updated successfully");
    return savedConfig;
  }

  try {
    const savedConfig = await updateBackendConfig(config);
    if (!isWorkspaceGenerationCurrent(generation)) return null;
    upsertCachedRemoteConfig(savedConfig);
    persistLocalConfigValues(savedConfig);
    toast.success("Configuration updated successfully");
    return savedConfig;
  } catch (error) {
    if (!isWorkspaceGenerationCurrent(generation)) return null;
    console.error("Error updating chatbot configuration:", error);
    const savedConfig = updateLocalOnlyConfig(config);
    toast.success("Configuration updated locally", {
      description: `Remote update failed: ${errorToMessage(error)}`,
    });
    return savedConfig;
  }
};

/**
 * Deletes a configuration and its browser copy. Shows a success or error toast; on a
 * server error the configuration is kept and false is returned. Throws for the
 * application LLM.
 */
export const deleteChatbotConfig = async (id: string): Promise<boolean> => {
  if (id === APPLICATION_LLM_ID) {
    throw new Error("Application-provided LLM is managed by your administrator.");
  }
  const generation = captureWorkspaceGeneration();
  if (isLocalConfigId(id)) {
    deleteLocalOnlyConfig(id);
    toast.success("Configuration deleted successfully");
    return true;
  }

  if (!REMOTE_CONFIG_SYNC_ENABLED) {
    deleteCachedRemoteConfig(id);
    toast.success("Configuration deleted successfully");
    return true;
  }

  try {
    await deleteBackendConfig(id);
    if (!isWorkspaceGenerationCurrent(generation)) return false;
    deleteCachedRemoteConfig(id);
    toast.success("Configuration deleted successfully");
    return true;
  } catch (error) {
    if (!isWorkspaceGenerationCurrent(generation)) return false;
    console.error("Error deleting chatbot configuration:", error);
    toast.error("Failed to delete configuration", {
      description: errorToMessage(error),
    });
    return false;
  }
};
