# Examples

## Analysis information

Avoid a paragraph that mixes design, software settings and interpretation.

Prefer:

```markdown
## Analysis information

- **Feature level:** Genus
- **Visits:** Visit 1 and Visit 2 analysed separately
- **Transformation:** Centred log-ratio
- **Method:** PERMANOVA, 999 permutations
- **Model 1:** Marker + intervention arm
- **Model 2:** Model 1 + pre-pregnancy BMI
- **Multiple testing:** BH across both distances within marker and visit
- **Finding threshold:** Model 2 q-value < 0.05

::: {.callout-note collapse="true" title="Model details and interpretation"}
Bray–Curtis uses relative abundance; Aitchison uses Euclidean distance on CLR
coordinates. PERMANOVA tests overall composition and does not identify taxa.
:::
```

## Internal versus reader-facing text

Avoid:

> Results reused from cache because manifest matches. Output produced
> 2026-09-24 14:32.

Keep that information in a validation log. In the report, state the method and
software version only if useful.

## Group labels

Avoid:

> Group C changed between timepoint 1 and timepoint 2.

Prefer:

> HMP + HK-LGG changed from Baseline to Week 8.

## RDA loadings

Avoid:

> Significant taxa identified by RDA.

Prefer:

> Taxa with the largest loadings on the first two constrained axes.

Then state that loadings are descriptive and link feature-level significance to
the differential-abundance analysis.

## Within-arm change

Avoid:

> The intervention increased the taxon because it changed significantly in the
> treated arm.

Prefer:

> The taxon changed within the treated arm. This does not establish an
> intervention effect; that requires a between-arm difference in change.

## Plot relevance

Avoid:

> A heatmap split by every available intervention and visit variable.

Prefer:

> If the question is visit-specific, group columns by visit only. Add
> intervention blocks only when arm differences are being interpreted.

## Significance plot

Avoid:

```r
ggplot(results, aes(effect, q_value, colour = q_value < 0.25))
```

Prefer:

```r
ggplot(results, aes(effect, -log10(q_value), colour = q_value < 0.25)) +
  geom_hline(yintercept = -log10(0.25), linetype = "dashed") +
  labs(y = "-log10(FDR)", colour = "FDR < 0.25")
```

## Method agreement

Avoid:

> Agreement validates the finding.

Prefer:

> The methods give concordant estimates on the same samples. This is a
> consistency check, not independent validation.

## Concise handoff

```markdown
Updated the beta-diversity report:

- added a compact analysis-information block,
- moved model details into a collapsed note,
- corrected SGB terminology, and
- labelled RDA loadings as descriptive.

Static checks pass. No render was run.
```
