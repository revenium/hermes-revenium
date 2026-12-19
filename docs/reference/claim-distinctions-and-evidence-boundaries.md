# What a job estimate tells you

[Documentation](../README.md) · [Job value and ROI](value-and-roi.md)

A passing test shows that a fix worked in that test. It doesn't tell you whether anyone deployed the fix, whether the bug recurred or what the fix was worth.

| Question | Evidence to use |
|---|---|
| Did the job finish? | Check the transcript and test results. The reporter maps `SUCCESS` to `CONVERTED` even without deployment evidence. |
| Did anyone use the result? | Look for a merge, deployment and subsequent use. |
| Did the fix help? | Compare recurrence or cycle time for similar work with and without the fix. |
| What did it save? | Document the hours avoided, rate and costs. If several jobs contributed, don't credit each with the full benefit. |

## The product-truth boundary

`revenium jobs roi <id>` didn't show `evidence_class`, `evaluator` or `confidence` in the [tenant check](../records/live-tenant-proof.md). Check `basis.evidence` in `jobs outcome-history` for schema version 2. The local assessment also records `evidence_class_authority`. See [evidence precedence](../records/evidence-class-precedence.md) for conflicts between sources.

## Why a model-estimated value is a hypothesis

The evaluator sees the transcript. It estimates hours saved and a loaded hourly rate. The skill checks both limits and computes the amount rather than accepting a model-supplied total. Even with an exact cost, ROI based on that amount remains an estimate. Label it `MODEL_ESTIMATED` and include the assumptions.

A declared mechanism, an attribution percentage or a high confidence score cannot turn an estimate into a measured outcome. See the [evidence labels](../../skills/revenium/references/job-declaration.md).

## Abstention, zero, and negative value

- **Abstention:** the evaluator supplied no amount.
- **Withheld estimate:** the local assessment can have a `value_low` and a `reportability_status` of `candidate` even when no amount reaches Revenium.
- **Zero or negative net value:** supplied costs met or exceeded the reported value. The reporter keeps the result.

For a mistake, [append a correction](value-and-roi.md) rather than overwriting the original assessment. The correction reason goes to Revenium.
