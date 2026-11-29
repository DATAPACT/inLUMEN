import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatbotConfig } from "@/features/chat/chatbotService";

// CodeQL js/insecure-randomness: the id of a configuration kept only in the
// browser comes from crypto, never from Math.random.

const config: ChatbotConfig = {
  name: "OpenRouter",
  provider: "openrouter",
  model: "gpt-oss:120b",
  codegenModel: "openai/gpt-5.2-codex",
  openrouterProviderOnly: [],
  codegenOpenrouterProviderOnly: [],
  baseUrl: "https://openrouter.ai/api/v1",
  apiKey: "secret-key",
};

const createStorage = (): Storage => {
  const values = new Map<string, string>();
  return {
    get length() {
      return values.size;
    },
    clear: () => values.clear(),
    getItem: (key) => values.get(key) ?? null,
    key: (index) => Array.from(values.keys())[index] ?? null,
    removeItem: (key) => values.delete(key),
    setItem: (key, value) => values.set(key, String(value)),
  };
};

const createLocalConfig = async () => {
  vi.stubEnv("VITE_ENABLE_REMOTE_CHATBOT_CONFIG_SYNC", "false");
  vi.resetModules();
  const { createChatbotConfig } = await import("@/features/chat/chatbotService");
  return createChatbotConfig(config);
};

describe("local chatbot configuration id", () => {
  beforeEach(() => {
    Object.defineProperty(window, "localStorage", { configurable: true, value: createStorage() });
    Object.defineProperty(window, "sessionStorage", { configurable: true, value: createStorage() });
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.resetModules();
  });

  it("uses crypto.randomUUID when it exists", async () => {
    vi.stubGlobal("crypto", { randomUUID: () => "11111111-2222-4333-8444-555555555555" });
    const saved = await createLocalConfig();
    expect(saved?.id).toBe("local:11111111-2222-4333-8444-555555555555");
  });

  it("uses crypto.getRandomValues, not Math.random, outside a secure context", async () => {
    const random = vi.spyOn(Math, "random");
    vi.stubGlobal("crypto", {
      getRandomValues: (values: Uint32Array) => {
        values.set([123456789, 987654321]);
        return values;
      },
    });
    const saved = await createLocalConfig();
    expect(saved?.id).toMatch(
      new RegExp(`^local:\\d+-${(123456789).toString(36)}${(987654321).toString(36)}$`),
    );
    expect(random).not.toHaveBeenCalled();
  });
});
