import { useEffect, useRef } from 'react';

/**
 * Revoke the given object URLs (from URL.createObjectURL) when the component
 * unmounts. The list may change between renders; the URLs of the last render
 * are revoked. URLs that leave the list earlier are not revoked here: the
 * caller revokes them when it replaces or clears them.
 */
export const useRevokeObjectUrlsOnUnmount = (urls: readonly string[]) => {
  const latest = useRef<readonly string[]>(urls);
  useEffect(() => {
    latest.current = urls;
  }, [urls]);
  useEffect(() => {
    const current = latest;
    return () => {
      current.current.forEach((url) => URL.revokeObjectURL(url));
    };
  }, []);
};
