## Design compliant AI pipelines together with AI agents

**inLUMEN 1.0.2** is now available. It helps data scientists and pipeline designers to build AI, machine learning and data pipelines, and to show how compliance requirements were taken into account along the way.

Users describe what the pipeline should do, and a chat agent draws it as a graph that they can edit by hand at any time. inLUMEN then writes the code of each step, runs the pipeline in the background, and exports it ready to deploy with Dagster or Argo Workflows. Every decision taken by the user and by the agents is recorded, so the design can be traced and reviewed later. Existing pipelines can also be imported, from an Argo workflow or from a ZIP of code.

inLUMEN is a new tool developed within DataPACT, and 1.0 is its first stable version. Its file formats and its API will stay compatible for all 1.x releases, and it can run on a single computer or as a shared service with user accounts. Models can be hosted in the cloud or on the organisation's own servers.

The tool is available to try at [inlumen-ui.zooverse.dev](https://inlumen-ui.zooverse.dev/) and to deploy from [GitHub](https://github.com/DATAPACT/inLUMEN). A first example runs without any AI model key: see the [walkthrough](https://github.com/DATAPACT/inLUMEN/blob/main/docs/prototype-quickstart.md). For questions, contact Roberto Avogadro or Adela Nedisan Videsjorden (SINTEF).

More information: https://github.com/DATAPACT/inLUMEN/blob/main/docs/README.md

**Acknowledgement: The development and integration of this tool was funded by the DataPACT project, EC Horizon Europe Grant Agreement No. 101189771 (https://cordis.europa.eu/project/id/101189771)
