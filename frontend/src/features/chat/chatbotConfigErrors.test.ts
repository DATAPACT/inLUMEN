import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/apiFetch", () => ({ apiFetch: vi.fn() }));
vi.mock("sonner", () => ({ toast: Object.assign(vi.fn(), { error: vi.fn(), success: vi.fn() }) }));

import { toast } from "sonner";
import { apiFetch } from "@/lib/apiFetch";
import { fetchChatbotConfig, fetchChatbotConfigs } from "./chatbotService";

describe("model configuration load failures", () => {
  it("tells the user when the list cannot be loaded and the saved copy is shown", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response(JSON.stringify({ error: "Service unavailable" }), { status: 503 }));
    await fetchChatbotConfigs();
    expect(toast.error).toHaveBeenCalledWith("Could not load model configurations", {
      id: "chatbot-configs-load",
      description: "Service unavailable. Showing the copy saved in this browser.",
    });
  });

  it("tells the user when one configuration cannot be loaded", async () => {
    vi.mocked(apiFetch).mockRejectedValueOnce(new TypeError("Failed to fetch"));
    expect(await fetchChatbotConfig("remote-1")).toBeNull();
    expect(toast.error).toHaveBeenCalledWith("Could not load the model configuration", {
      id: "chatbot-config-load-remote-1",
      description: "Failed to fetch.",
    });
  });

  it("shows no message when the list loads", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(Response.json({ configs: [] }));
    await fetchChatbotConfigs();
    expect(toast.error).not.toHaveBeenCalled();
  });
});
