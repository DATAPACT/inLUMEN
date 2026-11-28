import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchInstalledPlugins } from "@/features/plugins/pluginApi";

const originalFetch = globalThis.fetch;

const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json" },
});

describe("plugin API error messages", () => {
  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("puts the request reference after the details", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(answer(500, {
      error: "Could not load plugins.", details: ["store offline", "retry later"], request_id: "0123456789abcdef",
    }));
    await expect(fetchInstalledPlugins()).rejects.toThrow(
      "Could not load plugins. store offline; retry later. (Reference: 01234567)",
    );
  });

  it("keeps a validation message as it is", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(answer(422, {
      error: "Invalid manifest.", details: ["name is missing"], request_id: "0123456789abcdef",
    }));
    await expect(fetchInstalledPlugins()).rejects.toThrow(/^Invalid manifest\. name is missing$/);
  });
});
