/**
 * Catalog of component templates per step type: built-in templates plus templates from installed
 * plugins, with their default ports, required parameters and configuration fields.
 * Does not call the API: plugin templates are pushed in through setPluginTemplates.
 * Holds the plugin templates in module state.
 */
import type { NodePorts, StepType } from '@/features/nodes/nodeSchema';
import type { PluginManifest } from '@/features/plugins/pluginApi';

/** One template. `value` is stored on the node as its template label; `id` is a stable key. */
export type ComponentTemplate = {
  id: string;
  value: string;
  label: string;
  category: string;
  description?: string;
  ports?: NodePorts;
  requiredParameters?: string[];
  defaultParameters?: Record<string, unknown>;
  configurationFields?: Array<{
    name: string;
    label: string;
    placeholder?: string;
    secret?: boolean;
  }>;
  /** Set for templates backed by an installed DataPACT plugin. */
  plugin?: PluginManifest;
};

const field = (name: string, label: string, placeholder = "", secret = false) => ({
  name,
  label,
  placeholder,
  secret,
});

const port = (name: string, type: string, description: string, required = true) => ({
  id: name.toLowerCase().replace(/[^a-z0-9_.-]+/g, "-"),
  name,
  type,
  required,
  description,
});

const taskPorts = (
  inputName: string,
  inputType: string,
  outputName: string,
  outputType: string,
): NodePorts => ({
  inputs: [port(inputName, inputType, `Input ${inputName.replace(/_/g, " ")}.`)],
  outputs: [port(outputName, outputType, `Produced ${outputName.replace(/_/g, " ")}.`)],
});

const sourcePorts = (outputName: string, outputType: string): NodePorts => ({
  inputs: [],
  outputs: [port(outputName, outputType, `Data emitted by this source.`)],
});

const destinationPorts = (inputName: string, inputType: string): NodePorts => ({
  inputs: [port(inputName, inputType, `Data consumed by this destination.`)],
  outputs: [],
});

const categorized = (
  category: string,
  templates: Array<Omit<ComponentTemplate, "category">>,
): ComponentTemplate[] => templates.map((template) => ({ ...template, category }));

/** Built-in templates per step type. The first entry of each list is the default template. */
export const COMPONENT_TEMPLATE_CATALOG: Record<StepType, ComponentTemplate[]> = {
  source: categorized("Sources", [
    { id: "source.custom", value: "Custom", label: "Custom" },
    { id: "source.file", value: "File", label: "File", ports: sourcePorts("file", "File") },
    { id: "source.folder", value: "Folder", label: "Folder", ports: sourcePorts("files", "File[]") },
    {
      id: "source.database", value: "Database", label: "Database", ports: sourcePorts("rows", "Dataset"),
      requiredParameters: ["connection_url", "query"],
      defaultParameters: { connection_url: "", query: "", output_format: "csv" },
      configurationFields: [field("connection_url", "Connection URL", "postgresql://…", true), field("query", "Query", "SELECT …"), field("output_format", "Output format", "csv or parquet")],
    },
    {
      id: "source.object-storage", value: "Object Storage", label: "Object Storage", ports: sourcePorts("objects", "Object[]"),
      requiredParameters: ["bucket"],
      defaultParameters: { endpoint: "", bucket: "", access_key: "", secret_key: "" },
      configurationFields: [field("endpoint", "Endpoint"), field("bucket", "Bucket"), field("access_key", "Access key", "", true), field("secret_key", "Secret key", "", true)],
    },
    {
      id: "source.rest-api", value: "REST API", label: "REST API", ports: sourcePorts("response", "Object"),
      requiredParameters: ["url"],
      defaultParameters: { url: "", method: "GET" },
      configurationFields: [field("url", "URL", "https://api.example.com/…"), field("method", "Method", "GET")],
    },
    { id: "source.user-upload", value: "User Upload", label: "User Upload", ports: sourcePorts("uploaded_files", "File[]") },
  ]),
  task: [
    ...categorized("General", [
      { id: "task.blank", value: "Blank Task", label: "Blank Task" },
    ]),
    ...categorized("Data", [
      { id: "task.data-cleaning", value: "Data Cleaning", label: "Data Cleaning", ports: taskPorts("data", "Dataset", "cleaned_data", "Dataset") },
      { id: "task.validation", value: "Validation", label: "Validation", ports: taskPorts("data", "Dataset", "validated_data", "Dataset") },
      { id: "task.aggregation", value: "Aggregation", label: "Aggregation", ports: taskPorts("records", "Dataset", "aggregates", "Dataset") },
      { id: "task.feature-engineering", value: "Feature Engineering", label: "Feature Engineering", ports: taskPorts("records", "Dataset", "features", "FeatureSet") },
    ]),
    ...categorized("Document & media", [
      { id: "task.ocr", value: "OCR", label: "OCR", ports: taskPorts("document_image", "Image", "extracted_text", "Text") },
      { id: "task.speech-to-text", value: "Speech-to-Text", label: "Speech-to-Text", ports: taskPorts("audio", "Audio", "transcript", "Text") },
      { id: "task.image-processing", value: "Image Processing", label: "Image Processing", ports: taskPorts("images", "Image[]", "processed_images", "Image[]") },
    ]),
    ...categorized("AI & machine learning", [
      { id: "task.sentiment-analysis", value: "Sentiment Analysis", label: "Sentiment Analysis", ports: taskPorts("text", "Text", "sentiment", "Classification") },
      { id: "task.embeddings", value: "Embeddings", label: "Embeddings", ports: taskPorts("documents", "Document[]", "embeddings", "Vector[]") },
      { id: "task.entity-linking", value: "Entity Linking", label: "Entity Linking", ports: taskPorts("documents", "Document[]", "linked_entities", "Entity[]") },
      { id: "task.classification", value: "Classification", label: "Classification", ports: taskPorts("features", "FeatureSet", "predictions", "Prediction[]") },
      { id: "task.model-training", value: "Model Training", label: "Model Training", ports: taskPorts("training_data", "Dataset", "model_artifact", "Model") },
      {
        id: "task.llm", value: "LLM", label: "LLM", ports: taskPorts("prompt", "Text", "response", "Text"),
        requiredParameters: ["model"], defaultParameters: { model: "" },
        configurationFields: [field("model", "Model", "Provider model name")],
      },
    ]),
    ...categorized("Integration", [
      {
        id: "task.api-call", value: "API Call", label: "API Call", ports: taskPorts("request", "Object", "response", "Object"),
        requiredParameters: ["url"], defaultParameters: { url: "", method: "POST" },
        configurationFields: [field("url", "URL", "https://api.example.com/…"), field("method", "Method", "POST")],
      },
    ]),
  ],
  destination: categorized("Destinations", [
    { id: "destination.custom", value: "Custom", label: "Custom" },
    {
      id: "destination.file", value: "File", label: "File", ports: destinationPorts("data", "any"),
      requiredParameters: ["filename"], defaultParameters: { filename: "output.json" },
      configurationFields: [field("filename", "Output filename", "output.json")],
    },
    {
      id: "destination.object-storage", value: "Object Storage", label: "Object Storage", ports: destinationPorts("objects", "Object[]"),
      requiredParameters: ["bucket"], defaultParameters: { endpoint: "", bucket: "" },
      configurationFields: [field("endpoint", "Endpoint"), field("bucket", "Bucket"), field("prefix", "Object prefix"), field("object_name", "Object name")],
    },
    {
      id: "destination.rest-api", value: "REST API", label: "REST API", ports: destinationPorts("request", "Object"),
      requiredParameters: ["url"], defaultParameters: { url: "", method: "POST" },
      configurationFields: [field("url", "URL", "https://api.example.com/…"), field("method", "Method", "POST")],
    },
  ]),
  flow: [
    ...categorized("Flow control", [
      {
        id: "flow.condition",
        value: "Condition",
        label: "Condition",
        description: "Evaluate an expression and route the input through the true or false branch.",
        ports: {
          inputs: [port("value", "any", "Value evaluated by the condition.")],
          outputs: [
            port("when_true", "any", "Value routed when the condition is true."),
            port("when_false", "any", "Value routed when the condition is false.", false),
          ],
        },
        requiredParameters: ["expression"],
        defaultParameters: { expression: "" },
      },
      {
        id: "flow.parallel-map",
        value: "Parallel Map",
        label: "Parallel Map",
        description: "Fan out an array so the downstream branch runs once for each item.",
        ports: taskPorts("items", "any[]", "item", "any"),
        requiredParameters: ["max_concurrency"],
        defaultParameters: { max_concurrency: 4, failure_policy: "stop" },
      },
      {
        id: "flow.collect",
        value: "Collect",
        label: "Collect",
        description: "Close a Parallel Map: gather every per-item result into one collection for the steps after it.",
        ports: taskPorts("item", "any", "items", "any[]"),
      },
    ]),
    ...categorized("Legacy", [
      {
        id: "flow.generic",
        value: "Flow",
        label: "Generic flow (choose a behavior)",
        description: "Compatibility template for older projects; select Condition, Parallel Map, or Collect before using it.",
      },
    ]),
  ],
  subpipeline: categorized("Subpipelines", [
    { id: "subpipeline.pipeline", value: "Subpipeline", label: "Subpipeline" },
  ]),
};

/** Task template names from older projects that are no longer in the catalog but are still shown. */
export const LEGACY_TASK_TEMPLATE_NAMES = new Set([
  "Preprocessing",
  "Document Processing",
  "Custom Logic",
]);

/**
 * Templates contributed by installed plugins. They are loaded at runtime from
 * GET /api/plugins and appended to the built-in catalog for their step type.
 */
let pluginTemplates: Partial<Record<StepType, ComponentTemplate[]>> = {};

/** Replaces all plugin templates, grouped by the plugin's step type; templates without one are skipped. */
export const setPluginTemplates = (templates: ComponentTemplate[]) => {
  const grouped: Partial<Record<StepType, ComponentTemplate[]>> = {};
  for (const template of templates) {
    const type = template.plugin?.step_type as StepType | undefined;
    if (!type) continue;
    grouped[type] = [...(grouped[type] || []), template];
  }
  pluginTemplates = grouped;
};

/** Plugin templates registered for a step type. */
export const pluginTemplatesForType = (type: StepType): ComponentTemplate[] =>
  pluginTemplates[type] || [];

const templatesForType = (type: StepType): ComponentTemplate[] => [
  ...COMPONENT_TEMPLATE_CATALOG[type],
  ...pluginTemplatesForType(type),
];

/** Value of the first built-in template for a step type. */
export const defaultTemplateForType = (type: StepType) =>
  COMPONENT_TEMPLATE_CATALOG[type][0].value;

/**
 * Template options for a picker. If `current` is not a known template, it is added first,
 * marked as legacy, plugin not installed, or custom, so the node's value stays selectable.
 */
export const templateOptionsForType = (type: StepType, current?: unknown) => {
  const options = templatesForType(type);
  const currentValue = typeof current === "string" ? current.trim() : "";
  if (!currentValue || options.some((option) => option.value === currentValue)) return options;
  const legacy = type === "task" && LEGACY_TASK_TEMPLATE_NAMES.has(currentValue);
  const plugin = currentValue.toLowerCase().startsWith("plugin:");
  return [{
    id: `${legacy ? "legacy" : plugin ? "plugin-missing" : "custom"}.${currentValue.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`,
    value: currentValue,
    label: `${currentValue} (${legacy ? "legacy" : plugin ? "not installed" : "custom"})`,
    category: legacy ? "Legacy" : plugin ? "Plugins" : "Custom",
  }, ...options];
};

/** Built-in or plugin template whose value or id equals `value` (trimmed), or undefined. */
export const findTemplateForType = (type: StepType, value: unknown) => {
  const normalized = String(value ?? "").trim();
  return templatesForType(type).find((template) =>
    template.value === normalized || template.id === normalized
  );
};

/** Copy of a template's default parameters; empty object when the template is unknown. */
export const defaultParametersForTemplate = (type: StepType, value: unknown) => ({
  ...(findTemplateForType(type, value)?.defaultParameters || {}),
});
