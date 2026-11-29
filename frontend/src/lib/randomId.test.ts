import { afterEach, describe, expect, it, vi } from "vitest";

import { createChatTurnId } from "@/features/chat/chatTurn";
import { randomId } from "@/lib/randomId";

// CodeQL js/insecure-randomness: ids come from crypto, never from Math.random.

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("randomId", () => {
  it("uses crypto.randomUUID when it exists", () => {
    vi.stubGlobal("crypto", { randomUUID: () => "11111111-2222-4333-8444-555555555555" });
    expect(randomId("run-")).toBe("11111111-2222-4333-8444-555555555555");
  });

  it("uses crypto.getRandomValues outside a secure context", () => {
    const random = vi.spyOn(Math, "random");
    vi.stubGlobal("crypto", {
      getRandomValues: (values: Uint32Array) => {
        values.set([123456789, 987654321]);
        return values;
      },
    });
    expect(randomId("turn-")).toMatch(
      new RegExp(`^turn-\\d+-${(123456789).toString(36)}${(987654321).toString(36)}$`),
    );
    expect(createChatTurnId()).toMatch(/^turn-\d+-[0-9a-z]+$/);
    expect(random).not.toHaveBeenCalled();
  });

  it("gives unique ids without any crypto API, without Math.random", () => {
    const random = vi.spyOn(Math, "random");
    vi.stubGlobal("crypto", undefined);
    const first = randomId("run-");
    const second = randomId("run-");
    expect(first).toMatch(/^run-\d+-\d+$/);
    expect(first).not.toBe(second);
    expect(random).not.toHaveBeenCalled();
  });
});
