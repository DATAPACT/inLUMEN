# Design from a deployment artifact or from code

**Import** on the canvas accepts four kinds of file. A Project JSON file is
read as before. The others are turned into a design by the backend:

| File | What becomes the design | Model |
|---|---|---|
| inLUMEN deployment bundle (`.zip`), or its `bundle-manifest.json` | The steps, port names and types, and connections listed in the manifest | not used |
| Argo Workflows file (`.yaml`, `.yml`, or JSON) of any origin, also inside a ZIP | One step per task of the entrypoint, one connection per dependency | not used |
| ZIP of code (for example a Python script with its README) | The steps that the model reads from the code | used, after you agree |

An inLUMEN bundle is the ZIP that inLUMEN's own export produces; it holds a
`bundle-manifest.json`. Any other ZIP with code files is a ZIP of code.

The import replaces the canvas, like a Project JSON import. If the canvas
held steps, the message after the import has an **Undo** button that brings
them back; the Undo button of the toolbar does the same. Nothing in the file
is executed.

## inLUMEN bundle

The manifest (`inlumen.deployment-bundle@1` to `@3`) is read from the top
level of the ZIP, or from one folder below it. A manifest with another version
is refused with a message that names the supported versions. Step types, templates (for example Parallel
Map and Collect), ports and connections come back as they were exported. The
parameters of the steps are read from the `run-spec.json` beside the manifest.

When the file is the bundle ZIP, the canvas then attaches what the bundle
holds for the steps:

- **Task code.** The files of each Task under `nodes/<folder>/` are checked
  and imported in the same way as **Upload code ZIP**. A Task whose code fails
  that check is left without code, and the message says why.
- **Source data.** The files of each Source under `inputs/<folder>/` are
  attached as its input files.

A bundle that was exported from inLUMEN and imported again can be run without
attaching anything by hand.

Not attached or not restored:

- the code of Sources, Destinations and Flow steps, and the files
  `node-manifest.json`, `validation-report.json`, `inlumen_item_runner.py`
  and Dockerfiles: the platform writes them again at Build Bundle;
- input files in subfolders of a Source's input folder;
- step descriptions, which are not in a bundle;
- the values of sensitive parameters, which are never in a bundle. The
  message names the steps that need them again.

From a `bundle-manifest.json` alone, without the ZIP, only the design comes
back.

## Argo Workflows

Read: `Workflow`, `WorkflowTemplate`, `ClusterWorkflowTemplate` and
`CronWorkflow`. The entrypoint template gives the steps:

- **`dag`**: one step per task. A connection is added for each entry of
  `dependencies`, each task named in `depends`, and each reference of the form
  `{{tasks.NAME.outputs…}}` in the task's arguments.
- **`steps`**: one step per entry. Every step of a group is connected to every
  step of the group before it.
- A task without a predecessor becomes a **Source**, a task without a
  successor a **Destination**, every other task a **Task**.
- An artifact or parameter argument that refers to another task names the
  input port. A task with several predecessors gets one input port for each.
- The step description says what the task runs (image and command), taken
  from its template.

Conditions, loops and nested workflows:

- **Condition (`when`).** A Condition step is placed before the task, between
  it and the task whose output the condition tests. One comparison of one
  task output with a value is translated: `{{tasks.check.outputs.result}} ==
  heads` becomes `value == "heads"`, and `…outputs.parameters.rows}} > 100`
  becomes `value.rows > 100`. Any other condition still gets a Condition step,
  with the original text in its description and an empty expression to fill
  in. Argo skips a task whose condition is false, so the "when false" output
  is not connected.
- **Loop (`withItems`, `withParam`, `withSequence`).** The task becomes
  Parallel Map, the task, and Collect. The task that `withParam` names feeds
  the Parallel Map. A loop over a fixed list or a sequence has no step that
  produces the list, so a Source stands for it. The concurrency and the
  failure policy are not set.
- **Nested `dag` or `steps` template.** It is opened one level: its tasks
  become steps, the first of them read what the nested task read, and the
  consumers of the nested task read from the last of them.

Kept as one step or as text:

- a condition on something that is not the output of one earlier task (a
  workflow parameter, for example), or a condition inside a loop, which Argo
  checks for each item: the text is in the step description;
- a nested template that has a condition or a loop of its own, or that sits
  inside another nested template;
- a template from another file (`templateRef`).

inLUMEN allows a step inside a loop to read only from the loop. When a looped
Argo task also reads from another task, the import keeps that connection and
the message says that the design does not pass validation yet.

### A workflow that inLUMEN exported

inLUMEN writes each step, Flow steps included, as one Argo task and records
the step in annotations (`inlumen.ai/flow-id`, `inlumen.ai/type`,
`inlumen.ai/label`, `inlumen.ai/template`). When these are present, the import
reads the design back from them instead of guessing from the structure: step
types, labels, descriptions, parameters and the connections, so a Parallel
Map, a Collect and a Condition come back as they were. A bundle with
generated code also records the port names, and these come back too. A
workflow exported without generated code records the order only: the ports
get their default names, and the first step after a Condition is connected to
"when true" and the second to "when false".

The bundle ZIP holds more than its `workflow.yaml` (port types, code and
data), so import the ZIP when you have it.

Not read from a workflow of other origin: port types (every port has the type
"any"), parameters, exit handlers, and the code inside the images. When a file holds several workflow
documents, the first is imported. A `Workflow` that only refers to a
`WorkflowTemplate` cannot be imported; import the template file.

After the import, a message lists what the file did not say. If the resulting
design does not pass validation, the message says why.

## ZIP of code

A ZIP without a bundle manifest and without an Argo workflow file is read as
code. A design cannot be read from code by rule, so the model that is
selected in the chat infers it.

Before anything is sent, a dialog names the model and lists the files that it
would read, with what is sent of each. Only after **Send and build design**
are they sent:

- **Read whole** (up to 60,000 characters each, 200,000 in total, 60 files):
  `.py`, `.r`, `.sql`, `.sh`, `.md`, `.rst`, `.txt`, `.toml`, `.cfg`, `.ini`,
  `.yaml`, `.yml`, `.json`, and files named `Dockerfile`, `Makefile`, `README`.
- **First line only**: `.csv` and `.tsv` files, for the column names.
- **Never read**, only listed by name: every other file, hidden files and
  folders (names that start with a dot, such as `.env`), and the folders
  `__pycache__`, `node_modules`, `site-packages`, `dist`, `build`.

The model is asked for one Source per input dataset, one Task per processing
stage that the code or its documentation names, and one Destination per
output. It answers with the whole design in one reply, and inLUMEN creates the
steps from that reply under the same rules as for the chat. This takes a few
seconds. A design that is rejected or does not pass validation is sent back
with the reason, at most twice.

The finished design is laid out from left to right in the order of its
connections, each step in a row of its own, and the view is fitted to it. A
short message reports the number of steps and connections; **Details** opens
the model's summary of how the code maps to the steps.

What to expect:

- The design is the model's reading of the code. Check each step against the
  code. Two imports of the same ZIP can give different designs, for example
  one Task or three for the same function.
- **Input data is attached, code is not.** The model names the input file of
  each Source when the ZIP holds it, for example `sample_input/readings.csv`.
  After the design is on the canvas, each of these files is attached to its
  Source, as the inspector does. The file is stored in inLUMEN; of a table
  only the first line went to the model. A name that is not a visible file of
  the ZIP is not used, and the message says so. No code is attached to the
  Tasks: the code of the ZIP is not in inLUMEN's Task format. Each Task
  description names the function or file it stands for, and **Generate code**
  writes the Task code.
- The first line of a table is sent as it is. If a table has no header row,
  that line is data.
- Do not import code that you may not share with the provider of the selected
  model.

## API

`POST /api/pipeline/design-from-artifact` with a multipart `file`. The answer
holds `kind` (`inlumen-bundle`, `argo-workflow` or `code-zip`), `project`
(Project JSON), `notes`, `step_count` and `connection_count`. A file of no
supported kind is answered with status 422 and the reason. The endpoint
stores nothing.

For a ZIP of code the first answer holds no design: `needs_model` is true and
`files_to_send` and `files_not_sent` list the files. Send the request again
with the form fields `consent=true` and `llm_config` (JSON) to build the
design. That answer also holds `source_files`: for each Source whose input
file is in the ZIP, its `node_id`, `label` and the `path` of the file. The
canvas reads these files from the ZIP and attaches them.

Limits: 50 MiB for a ZIP, 5 MiB for a manifest or workflow file, 500 steps,
4096 ZIP entries.

## Not covered

Dagster projects and other workflow formats are not read by rule; inside a
ZIP they are treated as code. A design inferred from a ZIP of code gets its
input data attached, but no Task code.
