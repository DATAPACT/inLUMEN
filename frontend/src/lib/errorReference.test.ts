import { describe, expect, it } from "vitest";
import { appendErrorReference, errorSentence, splitErrorReference } from "@/lib/errorReference";

describe("error reference helpers", () => {
  it("puts the reference after the message as a sentence", () => {
    expect(appendErrorReference("Could not save", "0123456789abcdef")).toBe("Could not save. (Reference: 01234567)");
    expect(appendErrorReference("Could not save!", "0123456789abcdef")).toBe("Could not save! (Reference: 01234567)");
    expect(appendErrorReference("Could not save", null)).toBe("Could not save.");
  });

  it("splits a trailing reference from the message", () => {
    expect(splitErrorReference("Failed. (Reference: ab12cd34)")).toEqual({ message: "Failed.", reference: "ab12cd34" });
    expect(splitErrorReference("Failed (Reference: x) later")).toEqual({ message: "Failed (Reference: x) later", reference: null });
  });

  it("makes a sentence without a full stop after the closing bracket", () => {
    expect(errorSentence("Failed to fetch")).toBe("Failed to fetch.");
    expect(errorSentence("Failed (Reference: ab12cd34)")).toBe("Failed. (Reference: ab12cd34)");
    expect(errorSentence("Failed. (Reference: ab12cd34)")).toBe("Failed. (Reference: ab12cd34)");
  });
});
