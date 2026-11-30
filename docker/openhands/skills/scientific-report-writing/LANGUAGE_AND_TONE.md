# Language and tone

## Voice

Write like a careful analyst:

- direct, specific and restrained
- confident only where evidence permits
- neutral about null or unexpected findings
- explicit about uncertainty and model scope

Avoid:

- “comprehensive”, “robust”, “valuable insights” and similar promotional terms
- “explore”, “discover” or dashboard instructions when the page is a report
- apologies, congratulations and conversational filler
- “obviously”, “clearly” or “interestingly”
- workflow narration such as “we then proceeded to”

## Claims

Match verbs to the design:

- descriptive: “was higher”, “varied”, “clustered”
- association: “was associated with”
- prediction: “improved out-of-sample prediction”
- randomised contrast: “estimated intervention effect” only when the contrast
  and design support it

Do not use “caused”, “led to” or “resulted in” for observational associations.
Do not call within-arm change an intervention effect without a between-arm
contrast.

## Statistical language

- State the exact threshold and adjustment family.
- Say “q-value” or “FDR-adjusted p-value” consistently with the method.
- Label raw p-values as uncorrected.
- Never print `p = 0.000`; use `p < 0.001`.
- Do not use “trend” as a substitute for a non-significant result.
- A non-significant result does not establish equivalence or absence.
- Agreement between methods on the same samples is consistency, not independent
  validation.

## Labels

Use reader-facing labels:

- `Control`, not `4`
- `Visit 1` and `Visit 2`, not `before` and `after`, unless those terms are the
  documented study labels
- `Relative abundance`, not an assay object name
- `-log10(FDR)`, not `qval_joint(<0.25)`

Define SGB as “species-level genome bin”; do not call it a strain.

## Headings

Use sentence case and describe content:

- `Analysis information`
- `Within-arm change`
- `Treatment differences at Visit 2`
- `Taxa with the largest RDA loadings`

Avoid internal headings such as `Group B`, `Run 2`, `Output`, or `Post-hoc stuff`.

## Captions

A caption should state:

1. what is plotted,
2. the comparison or direction,
3. the transform or scale when not obvious,
4. what symbols, colours or thresholds mean.

Do not pack a methods section into a caption. Move longer detail to a callout.

## Internal comments

Comments explain non-obvious decisions, not visible code:

```r
# Keep Other in the CLR denominator, then exclude it from testing.
```

Remove comments such as `# Load data`, `# Make plot`, and obsolete debugging
history.
