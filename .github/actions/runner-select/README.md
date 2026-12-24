# runner-select

Run this action in a plan job. Read `small`, `standard`, `large`, `xlarge`
or the `runners` JSON object through step outputs. No caller overrides.
Public callers use `ubuntu-latest`. Private callers get `sylphx-linux-<size>`
except during `merge_group`, when all four outputs are `sylphx-linux-merge`
(xlarge). See [merge lane](../../../docs/merge-lane.md) for bootstrap jobs.
