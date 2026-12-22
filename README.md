# begin-sandbox

Starts a XenoBox sandbox inside a GitHub Actions job that runs on a XenoBox Mac. `box sandbox warmup` dispatches your sandbox workflow with a `tbx_` id; this action signs the job in to XenoBox with the job's GitHub OIDC token, installs the SSH key the CLI asked for and opens the tunnel the CLI connects through. No port is opened on the runner.

Put it right after checkout, add the setup steps your project needs, and end the job with [run-sandbox](https://github.com/xenobox-dev/run-sandbox). `box sandbox init` writes this workflow for you.

```yaml
name: XenoBox Sandbox
on:
  workflow_dispatch:
    inputs:
      sandbox_id:
        type: string
        default: ""
permissions:
  contents: read
  id-token: write
jobs:
  sandbox:
    runs-on: xenobox-macos-latest
    steps:
      - uses: actions/checkout@v4
      - uses: xenobox-dev/begin-sandbox@v1
        with:
          sandbox_id: ${{ inputs.sandbox_id }}
      - run: npm ci
      - uses: xenobox-dev/run-sandbox@v1
        if: always()
```

## Inputs

| Name | Default | Meaning |
|---|---|---|
| `sandbox_id` | empty | The `tbx_` id from `box sandbox warmup`. On `workflow_dispatch` it is required; on other events (for example `pull_request`) an empty value only checks the workflow. |
| `api_url` | `https://api.xenobox.dev` | XenoBox API base. Change it only when XenoBox support asks you to. |

## Requirements

- `runs-on: xenobox-macos-latest` (the action does nothing on runners that are not XenoBox Macs).
- `permissions: id-token: write`.
- The workflow is on the default branch and has `on: workflow_dispatch` with a `sandbox_id` input.

## License

MIT, see [LICENSE](LICENSE).
