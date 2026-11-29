import { apiFetch } from '@/lib/apiFetch';
import { INLUMEN_API_URL } from '@/config/api';
import {
  buildCodegenLLMRequestConfig,
  ChatbotConfig,
} from '@/features/chat/chatbotService';
import {
  getNodeFileName,
  NodeFileReference,
  NodeFileRole,
} from '@/features/nodes/nodeSchema';

/**
 * Save step properties. Rejects when the save fails, so that the caller can
 * tell the user; the caller keeps the edited values on screen.
 */
export const updateNodePropertiesInBackend = async (
  nodeId: string,
  properties: Record<string, unknown>,
) => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/graph/nodes/properties`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      flow_id: nodeId,
      properties,
    }),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(String(payload?.error || `Could not save the step properties (${response.status})`));
  }
  await response.json().catch(() => null);
};

export const fetchConfiguredNodeSecrets = async (nodeId: string) => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/nodes/${encodeURIComponent(nodeId)}/secrets`,
    { method: "GET" },
  );
  if (!response.ok) throw new Error(`Could not read secret status (${response.status})`);
  const payload = await response.json().catch(() => ({}));
  return Array.isArray(payload?.configured)
    ? payload.configured.map((name: unknown) => String(name || "").trim()).filter(Boolean)
    : [];
};

export const storeNodeSecret = async (nodeId: string, name: string, value: string) => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/nodes/${encodeURIComponent(nodeId)}/secrets/${encodeURIComponent(name)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ value }),
    },
  );
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(String(payload?.error || `Could not store ${name} securely`));
  }
};

export const deleteNodeSecret = async (nodeId: string, name: string) => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/nodes/${encodeURIComponent(nodeId)}/secrets/${encodeURIComponent(name)}`,
    { method: "DELETE" },
  );
  // 404: nothing was stored under this name, so there is nothing to remove.
  if (!response.ok && response.status !== 404) throw new Error(`Could not remove secret ${name} (${response.status})`);
};

export const uploadNodeFile = async (nodeId: string, file: File, role?: NodeFileRole) => {
  try {
    const form = new FormData();
    form.append("file", file);
    if (role) form.append("role", role);
    const res = await apiFetch(`${INLUMEN_API_URL}/api/nodes/${encodeURIComponent(nodeId)}/files`, {
      method: "POST",
      body: form,
    });
    if (!res.ok) {
      const payload = await res.json().catch(async () => ({
        error: await res.text().catch(() => ""),
      }));
      const details = Array.isArray(payload?.details)
        ? payload.details.filter((item: unknown) => typeof item === "string").join(" ")
        : typeof payload?.details === "string"
          ? payload.details
          : "";
      throw new Error(
        details
        || String(payload?.error || "").trim()
        || `File upload failed (${res.status})`,
      );
    }
    const json = await res.json().catch(() => null);
    console.log("[nodePersistence.ts] File upload ok:", {
      nodeId,
      fileName: file.name,
      response: json,
    });
    return json;
  } catch (err) {
    console.error("[nodePersistence.ts] File upload error:", err);
    throw err;
  }
};

export const removeNodeFile = async (nodeId: string, file: NodeFileReference) => {
  const fileName = getNodeFileName(file);
  if (!fileName) {
    throw new Error("Cannot remove a file without a filename.");
  }

  try {
    const res = await apiFetch(`${INLUMEN_API_URL}/api/nodes/${encodeURIComponent(nodeId)}/files`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: fileName }),
    });
    if (!res.ok) {
      const txt = await res.text().catch(() => "");
      throw new Error(`File removal failed (${res.status}): ${txt}`);
    }
    const json = await res.json().catch(() => null);
    console.log("[nodePersistence.ts] File removal ok:", {
      nodeId,
      fileName,
      response: json,
    });
    return json;
  } catch (err) {
    console.error("[nodePersistence.ts] File removal error:", err);
    throw err;
  }
};

export const readNodeFile = async (nodeId: string, file: NodeFileReference) => {
  const fileName = getNodeFileName(file);
  if (!fileName) {
    throw new Error("Cannot read a file without a filename.");
  }

  const params = new URLSearchParams({
    container_id: nodeId,
    filename: fileName,
  });
  const res = await apiFetch(`${INLUMEN_API_URL}/api/files/content?${params.toString()}`, {
    method: "GET",
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`File read failed (${res.status}): ${txt}`);
  }
  return res;
};

export const updateNodeTextFile = async (
  nodeId: string,
  file: NodeFileReference,
  content: string,
) => {
  const fileName = getNodeFileName(file);
  if (!fileName) {
    throw new Error("Cannot update a file without a filename.");
  }

  const res = await apiFetch(`${INLUMEN_API_URL}/api/nodes/${encodeURIComponent(nodeId)}/files/text`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      container_id: nodeId,
      filename: fileName,
      content,
    }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`File text update failed (${res.status}): ${txt}`);
  }
  return res.json().catch(() => null);
};

export const generateNodeScript = async (
  nodeId: string,
  activeChatbotConfig?: ChatbotConfig | null,
  payload: {
    user_instruction?: string;
    include_sample_data?: boolean;
  } = {},
) => {
  if (!activeChatbotConfig) {
    throw new Error("Select an LLM configuration before generating code.");
  }
  const res = await apiFetch(`${INLUMEN_API_URL}/api/nodes/${encodeURIComponent(nodeId)}/generate-script`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...payload,
      llm_config: buildCodegenLLMRequestConfig(activeChatbotConfig),
    }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Script generation failed (${res.status}): ${txt}`);
  }
  return res.json().catch(() => null);
};
