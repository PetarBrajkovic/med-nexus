# E09: Frozen PubMedQA evaluation

Rebuilt offline from the saved E07 runs and separate saved ratings. See the
[rebuild and publication notes](README.md) for provenance and limitations.
Estimates are proportions or unitless scores, followed by 95% percentile
bootstrap intervals (5,000 draws, seed 101, linear interpolation).
Question draws are shared across arms within each comparison. A dash means
undefined, not zero. These intervals do not account for systematic bias.

## Retrieval

Six document-level ablations over 400 report questions with golds present.
Each request retrieves up to 50 chunks; collapse to each PMID's best rank.
The 100 report questions with held-out golds are excluded from Recall@k and MRR.
Indexed titles can nearly duplicate benchmark questions and inflate retrieval
performance.

| Arm | Recall@1 | Recall@3 | Recall@5 | Recall@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| dense-off | 0.950 [0.927, 0.970] | 0.998 [0.993, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 0.973 [0.961, 0.984] |
| dense-on | 0.980 [0.965, 0.993] | 0.998 [0.993, 1.000] | 0.998 [0.993, 1.000] | 1.000 [1.000, 1.000] | 0.988 [0.979, 0.996] |
| sparse-off | 0.943 [0.917, 0.965] | 0.993 [0.983, 1.000] | 0.998 [0.993, 1.000] | 1.000 [1.000, 1.000] | 0.967 [0.953, 0.980] |
| sparse-on | 0.983 [0.970, 0.995] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 0.990 [0.982, 0.997] |
| hybrid-off | 0.955 [0.932, 0.975] | 0.998 [0.993, 1.000] | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 0.976 [0.965, 0.986] |
| hybrid-on | 0.978 [0.963, 0.990] | 0.998 [0.993, 1.000] | 0.998 [0.993, 1.000] | 1.000 [1.000, 1.000] | 0.987 [0.978, 0.995] |

Exact two-sided McNemar tests on paired retrieval hits (400 pairs per test).
Each cell is **left-only hits / right-only hits; p**. The 60 p-values are
unadjusted and exploratory, not independent confirmations.

| Left vs right | Recall@1 | Recall@3 | Recall@5 | Recall@10 |
| --- | --- | --- | --- | --- |
| dense-off vs dense-on | 5/17; 0.0169 | 1/1; 1 | 1/0; 1 | 0/0; 1 |
| dense-off vs sparse-off | 14/11; 0.69 | 3/1; 0.625 | 1/0; 1 | 0/0; 1 |
| dense-off vs sparse-on | 4/17; 0.007197 | 0/1; 1 | 0/0; 1 | 0/0; 1 |
| dense-off vs hybrid-off | 4/6; 0.7539 | 1/1; 1 | 0/0; 1 | 0/0; 1 |
| dense-off vs hybrid-on | 6/17; 0.03469 | 1/1; 1 | 1/0; 1 | 0/0; 1 |
| dense-on vs sparse-off | 19/4; 0.002599 | 3/1; 0.625 | 1/1; 1 | 0/0; 1 |
| dense-on vs sparse-on | 1/2; 1 | 0/1; 1 | 0/1; 1 | 0/0; 1 |
| dense-on vs hybrid-off | 14/4; 0.03088 | 1/1; 1 | 0/1; 1 | 0/0; 1 |
| dense-on vs hybrid-on | 1/0; 1 | 0/0; 1 | 0/0; 1 | 0/0; 1 |
| sparse-off vs sparse-on | 3/19; 0.0008554 | 0/3; 0.25 | 0/1; 1 | 0/0; 1 |
| sparse-off vs hybrid-off | 5/10; 0.3018 | 0/2; 0.5 | 0/1; 1 | 0/0; 1 |
| sparse-off vs hybrid-on | 5/19; 0.006611 | 1/3; 0.625 | 1/1; 1 | 0/0; 1 |
| sparse-on vs hybrid-off | 14/3; 0.01273 | 1/0; 1 | 0/0; 1 | 0/0; 1 |
| sparse-on vs hybrid-on | 2/0; 0.5 | 1/0; 1 | 1/0; 1 | 0/0; 1 |
| hybrid-off vs hybrid-on | 5/14; 0.06357 | 1/1; 1 | 1/0; 1 | 0/0; 1 |

## Paired answer quality

| Metric | rag | no-rag |
| --- | --- | --- |
| Accuracy, abstentions wrong | 0.572 [0.530, 0.616] (n=500) | 0.418 [0.376, 0.462] (n=500) |
| Accuracy, answered only | 0.711 [0.667, 0.755] (n=402) | 0.418 [0.376, 0.462] (n=500) |
| Macro-F1 (yes/no/maybe) | 0.473 [0.422, 0.522] (n=500) | 0.324 [0.286, 0.363] (n=500) |

All 500 report questions have both responses. On overall accuracy,
137 were correct only with RAG and 60 only without RAG
(exact two-sided McNemar p = 4.172e-08).
The baseline and amended RAG arm used different service revisions after
report-question exposure. The difference compares complete answer paths,
not a retrieval-only effect or confirmation on an untouched holdout.

## Abstention

| Metric | rag | no-rag |
| --- | --- | --- |
| Rate | 0.196 [0.162, 0.232] (n=500) | 0.000 [0.000, 0.000] (n=500) |
| Precision | 0.806 [0.726, 0.882] (n=98) | — (n=0) |
| Recall | 0.790 [0.706, 0.865] (n=100) | 0.000 [0.000, 0.000] (n=100) |

Precision is the share of abstentions on held-out questions; recall is the
share of held-out questions for which the system abstained. These are proxy
negatives: other abstracts can still provide evidence, and a retained gold
can be missed or insufficient. No-RAG precision is undefined when there
are no abstentions. The cutoff was fitted on tune only and was not refitted.

## Citation support: exploratory AI assessment

| AI label | Findings | Proportion [95% CI] |
| --- | --- | --- |
| supported | 90 | 0.9091 [0.8500, 0.9600] |
| partial | 7 | 0.0707 [0.0300, 0.1212] |
| unsupported | 2 | 0.0202 [0.0000, 0.0510] |

The method changed after the first 20 human-rated findings. The frozen E07
sample, answer runs and cutoff did not change. A separate external GPT-6.3
Astra session (medium effort), unlike the local application, received all
99 findings from 50 non-abstained RAG answers in shuffled order
(seed 101), each with only its cited passages and no human ratings. The rubric
was **supported** for complete support, **partial** for incomplete support
or a missing qualification, and **unsupported** for absent or contradictory
evidence. Rebuilding uses saved decisions only; it does not call a judge.

The intervals resample whole answers with replacement, keeping all their
findings together and recomputing the finding denominator on each draw.
They reflect sample variation, not judge reliability or clinical accuracy.

## Human review: separate convenience subset

| Human label | Findings |
| --- | --- |
| supported | 20 |
| partial | 0 |
| unsupported | 0 |
| Missing | 79 |

Human coverage: 20/99 findings (20.2%) from the first
10/50 sampled answers. Exact agreement on the overlap:
18/20 (90.0%); blanks are excluded. The first
10 answers are a convenience subset with just one human label class.
Agreement cannot establish detection of partial or unsupported claims,
clinical correctness, or equivalence to human review. Ratings are not pooled;
the AI assessment is not human-validated.
