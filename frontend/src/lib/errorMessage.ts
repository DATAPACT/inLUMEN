export const errorToMessage = (error: unknown, fallback: string) =>
  error instanceof Error ? error.message : fallback;
