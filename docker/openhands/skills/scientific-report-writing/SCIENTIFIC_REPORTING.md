# Scientific reporting

## Evidence

Every statement must trace to:

1. data and documentation belonging to the analysis,
2. the analysis plan or protocol, or
3. a source explicitly authorised by the project owner.

Do not import labels, units or design assumptions from a sibling analysis.
When a unit or code meaning is undocumented, omit it or say so once.

## Analysis-plan alignment

Before writing results, compare implementation with the plan:

- population and exclusions
- visits and pairing
- outcomes and feature levels
- transformations
- covariates
- statistical model
- correction family and threshold

State deviations on the page displaying the affected result.

## Model summary

The compact analysis-information block should let a reader recover:

- what was tested,
- on which scale,
- against which reference,
- with which adjustment variables,
- under which repeated-measures structure,
- with which multiplicity correction.

Do not list operational settings unless they affect interpretation.

## Transformations and direction

- Distinguish `ln` from `log10`.
- State pseudocounts or offsets when they affect zero values.
- Define change direction, for example Visit 2 minus Visit 1.
- Define coefficient direction and reference category.
- For CLR analyses, say whether pooled “Other” remained in the denominator.
- Do not call an offset log difference a raw log ratio.

## Multiplicity

- Define the family over which adjustment is applied.
- Keep one declared finding threshold unless the plan specifies otherwise.
- Report denominators: features tested and findings passing the threshold.
- Label exploratory thresholds explicitly.
- Do not highlight nominal results as findings when they fail adjustment.

## Repeated measurements

- State whether a model uses pairing, a random intercept, a correlation block or
  restricted permutations.
- A participant measured twice is not two independent observations.
- A within-arm time change is not a treatment effect.
- Test between-arm differences in change with an interaction or equivalent
  contrast.

## Ordination

- Unsupervised ordination is descriptive.
- PERMANOVA tests overall compositional association, not individual taxa.
- Check whether dispersion threatens PERMANOVA interpretation when relevant.
- RDA loadings are descriptive weights unless separate feature-level tests exist.
- Label constrained axes and report what variables constrained the model.

## Prediction

- Separate tuning from external or outer validation.
- State forced covariates and the comparator model.
- Use out-of-sample metrics for performance claims.
- Disclose preprocessing performed before cross-validation.
- Variation across repeats is not a confidence interval.

## Provenance

Keep cache manifests, timestamps, fingerprints and reuse status internal. Publish
provenance only when uncertainty about result origin changes trust in the result.
Scientific reproducibility is served by clear methods, source control, session
information and retained validation scripts—not by operational cache tables in
the report.
