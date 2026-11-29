import { describe, expect, it, vi } from "vitest";

vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

import { toast } from "sonner";
import { reportNodePropertySaveError, reportSecretRemovalError } from "./propertyErrors";

describe("property panel error messages", () => {
  it("tells the user that a property save failed and that the edits are kept", () => {
    reportNodePropertySaveError(new Error("Changes could not be saved (500)."));
    expect(toast.error).toHaveBeenCalledWith("Could not save the step properties", expect.objectContaining({
      id: "node-property-save",
      description: expect.stringContaining("Your edits are still shown"),
    }));
  });

  it("stays silent when the save ended because the workspace changed", () => {
    reportNodePropertySaveError(new Error("The workspace changed."));
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("tells the user that a stored secret may remain", () => {
    reportSecretRemovalError(new Error("Could not remove secret API_KEY (500)"));
    expect(toast.error).toHaveBeenCalledWith("Could not remove a stored secret", {
      id: "node-secret-removal",
      description: "Could not remove secret API_KEY (500). The value may still be stored for this step.",
    });
  });

  it("keeps a request reference last, without a full stop after the bracket", () => {
    reportSecretRemovalError(new Error("Could not remove the secret. (Reference: 01234567)"));
    expect(toast.error).toHaveBeenLastCalledWith("Could not remove a stored secret", {
      id: "node-secret-removal",
      description: "Could not remove the secret. (Reference: 01234567) The value may still be stored for this step.",
    });
  });
});
