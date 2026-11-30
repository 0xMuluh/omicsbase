---
name: scientific-report-writing
description: Creates and reviews clear, compact scientific analysis reports with accurate methods summaries, restrained interpretation, relevant figures, readable tables and clean reader-facing presentation. Use when drafting, restructuring, editing or auditing Quarto, R Markdown, HTML or manuscript-style analysis reports.
---

# Scientific report writing

## Purpose

Write reports for scientific readers, not for the analyst who built the
pipeline. Preserve methodological accuracy while removing operational noise.

## Core rules

1. Start from the scientific question.
2. Show a compact analysis-information block before detailed results.
3. Put longer methodological prose in a collapsible note callout.
4. Keep each result, plot and caveat on the page where it is interpreted.
5. Display only outputs that help answer the stated question.
6. Use human labels, not internal codes, object names or cache terminology.
7. Distinguish description, association, prediction and causal effects.
8. Keep reproducibility machinery in source code; retain session information as
   a collapsed reader-facing callout unless the project says otherwise.
9. Suppress code, package messages and warnings in the published report after
   investigating them. Never suppress an unexplained warning.
10. Do not render when the project owner has reserved rendering for themselves.

## Workflow

### 1. Establish the evidence

- Read the analysis plan, data documentation and current source.
- Use only labels, units and claims supported by sources available to that
  analysis.
- Identify the population, feature level, visits, exposure or grouping
  variable, outcome, covariates, transformation and inferential family.
- Resolve contradictions before polishing prose.

Read [scientific reporting](SCIENTIFIC_REPORTING.md) when models, evidence or
interpretation are in scope.

### 2. Define the page's job

State the page's primary question in one sentence. For every section or output,
ask:

> What reader question does this answer?

Remove or relocate outputs with no defensible answer. A plot is not justified
because it already exists in the code.

### 3. Build the reader-facing hierarchy

Use this default order:

1. Analysis question
2. Analysis information
3. Collapsible model details
4. Results grouped by scientific comparison
5. Interpretation and limitations beside the affected result
6. Collapsed session information

Read [organisation](ORGANISATION.md) for page templates and exceptions.

### 4. Write compactly

- Lead with the finding or decision.
- Prefer concrete nouns and active verbs.
- Use sentence-case headings.
- Remove filler, marketing language, apologies and workflow narration.
- Replace raw codes such as `4`, `B` and `C` with documented arm names.
- Expand abbreviations once when the audience may not know them.
- Keep internal column names out of prose and plot labels.

Read [language and tone](LANGUAGE_AND_TONE.md) for wording rules.

### 5. Design displays around the question

- Use the same statistical quantity for a plot's significance position,
  threshold and colour encoding.
- Label effect direction and reference group.
- Facet or wrap related comparisons; collect legends only when they encode the
  same variable.
- Group samples only by variables relevant to the question.
- Do not call loadings, ranks or selected features statistically significant
  without a corresponding test.
- Prefer a concise table or sentence to an empty or single-set diagram.

Read [figures and tables](FIGURES_AND_TABLES.md) before adding or revising
displays.

### 6. Separate report content from diagnostics

Do not publish:

- cache status, manifests or result provenance tables
- temporary paths, timestamps or file-existence checks
- debug output, package chatter or raw warnings
- duplicated HTML beside source files
- internal validation tables that do not alter interpretation

Keep these in logs, validation scripts or source comments. Publish a technical
detail only when it changes what the reader may conclude.

### 7. Verify before handoff

- Check numbers, labels, denominators and effect direction against source
  objects.
- Parse code and inspect lint errors.
- Check generated-file paths and remove source-side render artefacts.
- If authorised to render, inspect the actual HTML at desktop width.
- Confirm navigation, favicon, tables, captions, legends and image assets.
- Check that no text is clipped or overlapping.

Use the [review checklist](REVIEW_CHECKLIST.md) for the final pass.

## Decision rules

### Keep a figure when

- it answers a named question,
- its grouping reflects the design,
- its encoding is interpretable without reading source code, and
- it adds information not conveyed more clearly by a short table.

### Use a callout when

- detail is scientifically useful but interrupts the main result,
- interpretation requires a non-obvious model distinction, or
- a limitation applies to a specific result.

Do not use callouts to hide essential findings.

### Keep technical material when

- it defines the estimand, model, threshold or denominator,
- it explains a deviation from the analysis plan, or
- omitting it would make the result misleading.

Otherwise keep it out of the reader-facing report.

## Supporting references

- [Language and tone](LANGUAGE_AND_TONE.md)
- [Organisation](ORGANISATION.md)
- [Scientific reporting](SCIENTIFIC_REPORTING.md)
- [Figures and tables](FIGURES_AND_TABLES.md)
- [Review checklist](REVIEW_CHECKLIST.md)
- [Examples](EXAMPLES.md)
