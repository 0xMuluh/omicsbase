# Figures and tables

## Relevance test

Before adding a display, answer:

1. Which scientific question does it answer?
2. Why is a display clearer than prose or a table?
3. Are its grouping variables part of that question?

If these answers are weak, omit the display.

## Plot semantics

- Encode significance consistently. If colour indicates FDR, the vertical axis
  and threshold line should also use FDR unless the distinction is deliberate
  and explained.
- Show threshold lines and name legends.
- Label effect direction and reference.
- Use colour-blind-safe, named scales.
- Do not hide a necessary legend.
- Avoid clipped titles, captions and pathway names.
- Label only the strongest relevant features when all labels would overlap.

## Multi-panel figures

- Wrap related comparisons rather than stacking them indefinitely.
- Use stable panel order.
- Share axes only when quantities and scales match.
- Collect legends only when aesthetics represent the same variable.
- Give paired visits one coherent visual treatment.

## Heatmaps

Use a heatmap when patterns across many samples or features are the question.

- Group columns only by scientifically relevant variables.
- State whether columns or rows are clustered.
- State transformation and row scaling.
- Use a manageable feature set, such as documented prevalent features or top
  taxa plus Other, and explain the choice.
- Do not add intervention blocks to a visit-focused question.
- Do not use a dense heatmap merely because the package can create one.

## Ordination and loadings

- Report feature level and distance.
- State whether the ordination is descriptive or constrained.
- Use actual arm and visit labels.
- Call loading plots “largest loadings”, not “significant taxa”.
- Keep the loading plot near its ordination and test.

## Volcano-style plots

- x-axis: named effect estimate
- y-axis: `-log10` of the inferential quantity being highlighted
- horizontal line: declared threshold
- colour: named yes/no threshold legend
- labels: a small reproducible subset

Do not label raw q-values as a volcano y-axis without transformation.

## Overlap diagrams

Draw a Venn or UpSet plot only when at least two non-empty sets can overlap.
For one non-empty set, use a count or concise table. Never fill a large panel
with “method X alone”.

## Tables

- Use human-readable headers.
- State sample size and tested-feature denominator where relevant.
- Render small tables completely.
- Use filters, pagination and export controls only for genuinely large tables.
- Keep effect, uncertainty, p-value and adjusted value together.
- Format p-values consistently and never as `0.000`.
- Captions identify comparison, direction, scale and adjustment.

## Galleries

Feature galleries may be long when they support inspection of individual
findings. Keep them on the relevant analysis page, use consistent dimensions,
and avoid repeating legends and methodological captions for every feature.
