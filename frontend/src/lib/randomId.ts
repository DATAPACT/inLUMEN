let fallbackCount = 0;

/**
 * A new random id, never from Math.random.
 *
 * crypto.randomUUID() exists only in secure contexts (HTTPS, localhost); other
 * pages get `<prefix><time>-<random>` from crypto.getRandomValues, which
 * exists in every context. Without any crypto API (not a supported browser)
 * the id is `<prefix><time>-<counter>`: unique in the page, not random.
 */
export const randomId = (fallbackPrefix = ""): string => {
  if (typeof crypto !== "undefined") {
    if (typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
    if (typeof crypto.getRandomValues === "function") {
      const random = crypto.getRandomValues(new Uint32Array(2));
      return `${fallbackPrefix}${Date.now()}-${random[0].toString(36)}${random[1].toString(36)}`;
    }
  }
  fallbackCount += 1;
  return `${fallbackPrefix}${Date.now()}-${fallbackCount}`;
};
