# Organisation

## Default analysis page

```markdown
# [Page title]

## Analysis question

[One sentence naming the population, comparison/exposure and outcome.]

## Analysis information

- **Feature level:** [...]
- **Samples/design:** [...]
- **Transformation:** [...]
- **Statistical method:** [...]
- **Model:** [...]
- **Covariates:** [...]
- **Multiple testing:** [...]
- **Finding threshold:** [...]

::: {.callout-note collapse="true" title="Model details and interpretation"}
[Longer explanation of estimands, special transformations and caveats.]
:::

## Results

### [Scientifically named comparison]
[Table or plot, then concise interpretation.]

## Session information

::: {.callout-note collapse="true" title="Show session information"}
...
:::
```

Include only fields that apply. A compact block is a summary, not a dump of
every function argument.

## Page boundaries

Put outputs on the page where readers need them:

- taxon plots with the corresponding taxonomic analysis
- pathway plots with pathway results
- ordination loadings with the constrained ordination
- assumptions beside the result they constrain

Do not create an overview page solely to stack plots already belonging to other
pages.

## Grouping

Organise sections by the scientific design:

- visit, when the question is visit-specific
- intervention arm, when the question compares arms
- marker, when readers choose a biomarker-specific analysis
- taxonomic rank, when methods or multiplicity differ by rank

Do not split by intervention merely because that variable exists. Do not mix
within-arm change and between-arm effects under one ambiguous heading.

## Callouts

Use collapsed note callouts for:

- model details
- transformation interpretation
- caveats about estimands
- methodological deviations
- session information

Use visible warning or important callouts only for facts that materially alter
interpretation. Routine prose should not look like an alert.

## Navigation

- Use distinct page titles.
- Keep menu labels short and consistent.
- Avoid orphan reports and duplicate source-side HTML.
- Use one favicon and site identity across related analyses.
- Ensure generated parameterised pages inherit the project theme and navigation.

## Galleries

Keep a gallery when readers need feature-level plots. Wrap related panels and
use consistent dimensions. Do not move galleries to a generic overview page.

For paired visit panels:

- share axes when scales match,
- collect guides only when they encode the same variable,
- keep Visit 1 and Visit 2 visually adjacent,
- use one readable caption rather than repeated technical text.
