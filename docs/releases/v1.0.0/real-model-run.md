# 1.0.0: one run with a real model

Date: 29 November 2026. This check was listed as not done in the
[release notes](release-notes.md#not-verified-in-this-release). It was made
after the release, on the code of the tag `v1.0.0` (`0316994`).

## Result

A pipeline that a real model designed and wrote was validated in the non-root
sandbox and ran to the end.

| Step | Result |
|---|---|
| Design in the chat | One request; the model proposed three steps (Source "Orders CSV", Task "Aggregate Orders", Destination "Summary JSON") with two connections |
| Code generation, first time (scope "Missing or changed") | Validated; 1 model request, 5,998 tokens, 3 s |
| Code generation, second time (scope "Entire pipeline") | Validated; 1 model request, 6,348 tokens, 3 s |
| Run after the first generation | `succeeded`, 16 s (run `3602558d`) |
| Run after the second generation | `succeeded` (run `e2e1c6f6`) |
| Output | 3 orders, total 49.75, as expected for `examples/order-summary/orders.csv` |

The generation was repeated once because the first sandbox container lived
for about one second and its user was not recorded. No prompt or code was
changed between the two.

## Sandbox containers

Read with `docker inspect` at the moment each container was created:

| Container | User | Root file system | Processes | Capabilities | Other |
|---|---|---|---|---|---|
| Validation of the generated code (second generation) | `65532:65532` | read-only | 256 | all dropped | `no-new-privileges`, 2 GiB memory |
| Pipeline run (second run) | `65532:65532` | read-only | 256 | all dropped | `no-new-privileges`, 1 GiB memory |

These are the values of the
[hardening guide](../../hardening-and-operations.md#sandbox-user-and-container-limits).
The code generation service ran as root, as in the shipped Compose files, and
`CODEGEN_SANDBOX_USER` was not set.

## Setup

- A second, temporary stack on the owner's machine (macOS, arm64), built from
  a checkout of `v1.0.0` with the development Compose file,
  `AUTH_ENABLED=false`, its own Compose project, network, ports, volumes and
  validation folder. The owner's running stack was not changed.
- Model: `openai/gpt-oss-120b` through OpenRouter (provider `cerebras`). The
  key was passed from the owner's stack to the temporary one through a pipe
  between two processes; it was not displayed and not written to a file
  outside the temporary stack.
- Request in the chat: "Read a CSV file of orders with the columns order_id
  and amount, compute the number of orders and the total amount, and write
  them to summary.json." `orders.csv` was attached to the Source through the
  API, because the automated browser cannot choose a file.
- After the check the stack, its volumes, images, folders and the checkout
  were removed.

## Observations

- **The file name of the request was not followed.** The Destination delivered
  `aggregate_orders.csv` with the header `order_id,amount` and the row
  `3,49.75`, not `summary.json`. The numbers are right; the file name, the
  format and the column names are not what was asked.
- **Save conflict after applying the proposal** (#299): the editor showed
  "Couldn't save" after "Apply to canvas"; "Reload saved graph" ended it and
  nothing was lost. Seen once.
- The validation container of the whole pipeline had network access
  (`bridge`), which the hardening guide allows for a whole pipeline.

## Limits of this check

One small pipeline, one model, one machine, local mode with one workspace. It
does not measure a success rate, and ServiceCraftBench was not run. The user
of the first validation container and of the first run container was not
recorded.
