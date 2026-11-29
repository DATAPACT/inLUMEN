# User guide

The main tasks in inLUMEN, in the order a new user meets them. Each section
says where the control is and links to the page with the details. To install
inLUMEN first, follow the [walkthrough](prototype-quickstart.md); it also
takes you through one complete example without an LLM key.

![The inLUMEN editor: library on the left, canvas in the middle, chat on the right](images/inlumen-editor.jpg)

## The workspace

The editor has four parts. The header buttons **Library**, **Chat**,
**Inspector** and **Versions** show or hide them.

- **Library** (left): the building blocks you drag onto the canvas, in three
  tabs: **Lab** (components, plugins, reusable pipelines), **Overview**
  (description and validation of the pipeline) and **Run** (code generation,
  runs and exports).
- **Canvas** (middle): the pipeline as a graph of steps. The bar above it has
  **Import**, **JSON** (export), undo and redo, and the switch that shows the
  port names and data types.
- **Chat** (right): the design agent.
- **Inspector**: the settings of the selected step: parameters, secrets, input
  files and the runtime package of a Task.

### The tour

On first use a short tour shows these parts. It opens once per browser. Close
it with **Skip** or the Escape key; start it again from **Help** →
**Start the tour**.

## 1. Design a pipeline by hand

A pipeline has five kinds of step: **Source** (brings data in), **Task**
(processes data), **Destination** (writes results out), **Flow** (Condition
and Parallel Map) and **Subpipeline** (a reusable pipeline used as one step).

1. Drag components from **Library → Lab** onto the canvas. Without a mouse,
   move to a component with Tab and press Enter or Space: the step is added
   to the canvas.
2. Connect two steps by dragging from an output port of one to an input port
   of the other. Each port has a data type; a connection between different
   kinds of data is shown as a validation error.
3. Select a step and set its parameters in the **Inspector**. Fields for keys,
   tokens and passwords are hidden by default and stored encrypted.
4. **Overview** shows whether the pipeline is valid.

To delete a step or a connection, right-click it and choose **Delete**, or
select it and press Delete or Backspace. With several steps selected, Delete
removes all of them. On a focused step the context-menu key or Shift+F10
opens the same menu. **Undo** brings a deleted step back.

The rules for Flow steps (Condition, Parallel Map and Collect) are in the
[project description](README.md#using-flow-components) and in
[ADR 0004](adr/0004-parallel-map-and-collect.md).

## 2. Design with the chat agent

The chat needs a language model. Open **Settings** in the header and enter a
provider (OpenRouter, Ollama Cloud or another OpenAI-compatible endpoint), the
model and the API key. The key is stored encrypted and never sent back to the
browser.

Describe the pipeline in plain words, for example "Read invoice PDFs, extract
the totals and save one CSV". The agent draws or edits the graph. With the
preview switch on the canvas bar turned on, you see the proposed changes and
accept or reject them before they are applied. Plain requests such as "delete
the language detection step" are carried out directly.

## 3. Import a design

**Import** on the canvas bar accepts four kinds of file. Each import replaces
the canvas.

| File | Result | Model used |
|---|---|---|
| Project JSON (from the **JSON** button) | The saved design | No |
| inLUMEN bundle ZIP, or its `bundle-manifest.json` | Steps, ports and connections of the bundle, with Task code, Source data and parameters | No |
| Argo Workflows file (YAML or JSON) | One step per task, one connection per dependency | No |
| ZIP of code | Steps read from the code by the model, after you agree to the list of files that are sent | Yes |

If the canvas held steps, the message after the import has an **Undo** button
that brings them back. Nothing in an imported file is run. Details:
[Design from a deployment artifact or from code](design-from-artifact.md).

## 4. Save, versions and the design file

- **Save** stores the canvas as a named version. **Versions** lists them; a
  version can be restored, made the main version (**Set as Main**) or deleted.
- **JSON** downloads the design as Project JSON. The file holds the design
  only: attached files and secret values are not in it.

## 5. Add code to the Tasks

A Task needs a runtime package: `main.py` and `inlumen.task.json`, which
declares the output, and `requirements.txt` when the code needs other packages.
Sources and Destinations need no code.

- **Generate code** (**Library → Run → Runtime code**) asks the code model,
  selected in **Settings**, to write the code of every Task. The job runs in
  the background; you can close its panel and come back to it.
- Or attach files to a Task in the **Inspector**, or upload a ZIP with one
  folder per Task (**Upload code ZIP**). **Download code ZIP** gives the
  attached code back in the same layout.

Package rules: [Portable Task packages](task-packages.md).

## 6. Run the pipeline and read the outputs

1. Attach the input files to each Source in the **Inspector**.
2. Open **Library → Run** and choose **Run current pipeline**. The run uses the
   saved graph and attached files at that moment, and goes on when you close
   the browser.
3. The panel shows the queue, the step that is running and the logs. After a
   failure, **Resume from failed step** runs again from there; results of
   steps that did not change are reused.
4. Open the outputs of each step under **Results** (tables, JSON and text are
   shown in the application), or download them. **Run details and technical logs** →
   **Download tested snapshot** gives the exact Dagster project that ran.

Details: [Pipeline run outputs and lineage](operations/run-artifacts.md).

## 7. Export for Dagster or Argo

Under **Library → Run → Build deployment artifacts**:

- **Build Dagster bundle** gives a ZIP that runs with `docker compose up --build`;
  Dagster then opens at `http://localhost:3000`.
- **Export Argo bundle** gives a ZIP with an image build, setup and submit
  scripts for Argo Workflows on Kubernetes. inLUMEN does not run or watch the
  Argo workflow. **Download Argo Workflow YAML** gives the workflow file alone.

Details: [Argo bundle release check](operations/argo-bundle-verification.md).

## 8. Reusable pipelines

**Library → Lab → Reusable pipelines → Manage → Save current canvas** saves the
canvas as a reusable pipeline. Drag it from the catalog onto another canvas to
use it as one Subpipeline step. A saved reusable pipeline cannot be edited;
save a new one under another name. Only one level is supported: a reusable
pipeline cannot contain another one. See the
[walkthrough](prototype-quickstart.md#save-a-reusable-pipeline).

## 9. Plugins

A plugin is a third-party tool with a REST API, used as a Source, Task or
Destination. Installed plugins are in the **Plugins** group of the library;
drag one onto the canvas and set its parameters and secrets in the
**Inspector**. Administrators install plugins from a manifest. A tool that is
reachable only on a private Docker network needs the setup in
[Plugins](plugins.md#tools-on-a-private-address).

## 10. Provenance

The header button **Download provenance** saves a report of the decisions made
by the user and the agents during design and runs.

## When something goes wrong

A message about a server error ends with a reference, for example
"(Reference: 01234567)". Give it when you report the problem: an operator
finds the request in the server log with it. See
[Troubleshooting](troubleshooting.md).
