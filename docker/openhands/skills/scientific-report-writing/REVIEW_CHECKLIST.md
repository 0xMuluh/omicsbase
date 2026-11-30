# Review checklist

## Scientific scope

- [ ] Each page states one clear analysis question.
- [ ] Population, visits, feature level and comparison match the plan.
- [ ] Labels and units come from authorised sources.
- [ ] Descriptive, association, prediction and causal claims are distinguished.

## Analysis information

- [ ] Compact block states method, scale, model, covariates and correction.
- [ ] Reference group and effect direction are clear.
- [ ] Repeated-measures handling is stated.
- [ ] Finding threshold and multiplicity family are stated.
- [ ] Longer detail is in a note callout, not a wall of prose.

## Language

- [ ] Headings use sentence case and scientific names.
- [ ] No raw group codes or internal object names appear.
- [ ] No AI filler, marketing language or workflow narration appears.
- [ ] Null findings are not described as absence or equivalence.
- [ ] Loadings and rankings are not called significant without tests.

## Figures

- [ ] Every plot answers a named question.
- [ ] Grouping variables are relevant to that question.
- [ ] Axes, legends, thresholds and captions describe the plotted quantities.
- [ ] Related panels have consistent order, dimensions and scales.
- [ ] Labels do not overlap or clip.
- [ ] Heatmaps state feature selection, transform, scaling and clustering.
- [ ] No empty or single-set overlap diagram wastes space.

## Tables

- [ ] Headers are readable.
- [ ] Denominators and sample sizes are available.
- [ ] Effects, intervals, p-values and adjusted values agree.
- [ ] Small tables are not unnecessarily paginated.
- [ ] No p-value is printed as `0.000`.

## Reader-facing cleanliness

- [ ] Code is hidden unless the report is explicitly instructional.
- [ ] Warnings and messages have been investigated and are absent from output.
- [ ] No cache, manifest, provenance, timestamp or debug table is published.
- [ ] Session information remains available in a collapsed callout.
- [ ] No duplicate HTML, PDFs, text dumps or temporary QMDs sit beside source.

## Technical verification

- [ ] Every code chunk parses.
- [ ] Lint checks pass for edited source.
- [ ] Generated pages inherit the project theme, navigation and favicon.
- [ ] Image and widget assets exist at referenced paths.
- [ ] Rendered numbers agree with source objects.
- [ ] Report was visually inspected after an authorised render.

## Handoff

- [ ] State what changed.
- [ ] State what was verified.
- [ ] State whether a render was run.
- [ ] Provide the minimal render command when the owner performs rendering.
