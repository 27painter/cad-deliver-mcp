# Paper sources

Manuscript accompanying this repository:

> **Abstention Is Not a Pass: Fail-Closed Quality Gates for LLM-Generated CAD Drawings**

Target venue: Springer *Software Quality Journal* (SQJ; presubmission / preprint prepared in `elsarticle` `preprint,12pt,a4paper` with `elsarticle-num.bst`). (The prior JSS submission is preserved in git history at commit `084d933`, and the prior ASME JCISE submission at tag `v1.1.1` / commit `78564e0`.)

## Build

Requires a LaTeX distribution with `pdflatex`, `bibtex`, `elsarticle`, `subcaption`, `tikz`, and `pgfplots` (TeX Live or MiKTeX).

```bash
cd paper
pdflatex main && bibtex main && pdflatex main && pdflatex main
pdflatex supplementary && pdflatex supplementary
```

Four passes for the main document (`elsarticle-num` resolves 19 references into `.bbl`), and two passes for the supplementary material (`S1`--`S4`, `Table S1`--`S5`). `highlights.txt` provides the five standalone Elsevier Highlights bullets (each <= 85 characters).

## What is committed, and what is not

| Committed | Not committed |
|---|---|
| `main.tex`, `supplementary.tex`, `references.bib`, `highlights.txt` | `*.pdf` |
| Archival legacy style files (`asmejour.*`) | `*.aux`, `*.log`, `*.bbl`, `*.blg`, `*.out`, `*.toc` |

## Reproducibility

For step-by-step open-science replication instructions covering all 96 tests (`4,993` core LOC, `2,814` test LOC via `wc -l`) and all frozen CSVs in `benchmarks/results/` (including `binary_gate_ablation.csv`, `threshold_sensitivity.csv`, and `iso216_profile.csv`), see [`../replication/README.md`](../replication/README.md).
