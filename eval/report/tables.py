from itertools import combinations

from citations import ANSWERS, DRAWS, FINDINGS, HUMAN_ANSWERS, SEED
from inference import ACCURACY, LABELS
from retrieval_metrics import CUTOFFS


def table(headers, rows):
    return "\n".join("| " + " | ".join(row) + " |" for row in [headers, ["---"] * len(headers), *rows])


def estimate(metric, digits=3):
    if metric["estimate"] is None:
        return "—"
    point = metric["estimate"]
    low, high = metric["ci95"]
    return f"{point:.{digits}f} [{low:.{digits}f}, {high:.{digits}f}]"


def paired_cell(test):
    return f"{test['left_only_correct']}/{test['right_only_correct']}; {test['p_two_sided']:.4g}"


def markdown(stats, citations):
    retrieval_keys = [f"recall_at_{k}" for k in CUTOFFS]
    retrieval = {arm.removeprefix("report-"): scores for arm, scores in stats["retrieval"].items()}
    paired, *tests = stats["mcnemar"]
    tests = {(t["left"], t["right"], t["metric"]): t for t in tests}
    retrieval_table = table(["Arm", *[f"Recall@{k}" for k in CUTOFFS], "MRR"], [
        [arm, *[estimate(scores[k]) for k in (*retrieval_keys, "mrr")]] for arm, scores in retrieval.items()
    ])
    comparisons = table(["Left vs right", *[f"Recall@{k}" for k in CUTOFFS]], [
        [f"{left} vs {right}", *[paired_cell(tests[f"report-{left}", f"report-{right}", key])
                                 for key in retrieval_keys]]
        for left, right in combinations(retrieval, 2)
    ])
    answers = stats["answers"]
    arms = list(answers)

    def answer_table(metrics):
        return table(["Metric", *arms], [
            [name, *[f"{estimate(answers[arm][key])} (n={answers[arm][key]['denominator']})" for arm in arms]]
            for name, key in metrics
        ])

    quality = answer_table([
        ("Accuracy, abstentions wrong", ACCURACY), ("Accuracy, answered only", "accuracy_answered_only"),
        ("Macro-F1 (yes/no/maybe)", "macro_f1"),
    ])
    abstention = answer_table([
        ("Rate", "abstention_rate"), ("Precision", "abstention_precision"), ("Recall", "abstention_recall"),
    ])
    ai = table(["AI label", "Findings", "Proportion [95% CI]"], [
        [label, str(citations["ai_counts"][label]), estimate(citations["ai_metrics"][label], 4)] for label in LABELS
    ])
    human = table(["Human label", "Findings"], [
        *[[label, str(citations["human_counts"][label])] for label in LABELS],
        ["Missing", str(FINDINGS - citations["overlap"])],
    ])
    overlap = citations["overlap"]
    agreement = citations["agreements"]
    questions, held = stats["questions"], stats["held_out"]
    return f"""# E09: Frozen PubMedQA evaluation

Rebuilt offline from the saved E07 runs and separate saved ratings. See the
[rebuild and publication notes](README.md) for provenance and limitations.
Estimates are proportions or unitless scores, followed by 95% percentile
bootstrap intervals ({DRAWS:,} draws, seed {SEED}, linear interpolation).
Question draws are shared across arms within each comparison. A dash means
undefined, not zero. These intervals do not account for systematic bias.

## Retrieval

Six document-level ablations over {questions - held} report questions with golds present.
Each request retrieves up to 50 chunks; collapse to each PMID's best rank.
The {held} report questions with held-out golds are excluded from Recall@k and MRR.
Indexed titles can nearly duplicate benchmark questions and inflate retrieval
performance.

{retrieval_table}

Exact two-sided McNemar tests on paired retrieval hits ({questions - held} pairs per test).
Each cell is **left-only hits / right-only hits; p**. The 60 p-values are
unadjusted and exploratory, not independent confirmations.

{comparisons}

## Paired answer quality

{quality}

All {paired['paired']} report questions have both responses. On overall accuracy,
{paired['left_only_correct']} were correct only with RAG and {paired['right_only_correct']} only without RAG
(exact two-sided McNemar p = {paired['p_two_sided']:.4g}).
The baseline and amended RAG arm used different service revisions after
report-question exposure. The difference compares complete answer paths,
not a retrieval-only effect or confirmation on an untouched holdout.

## Abstention

{abstention}

Precision is the share of abstentions on held-out questions; recall is the
share of held-out questions for which the system abstained. These are proxy
negatives: other abstracts can still provide evidence, and a retained gold
can be missed or insufficient. No-RAG precision is undefined when there
are no abstentions. The cutoff was fitted on tune only and was not refitted.

## Citation support: exploratory AI assessment

{ai}

The method changed after the first 20 human-rated findings. The frozen E07
sample, answer runs and cutoff did not change. A separate external GPT-6.3
Astra session (medium effort), unlike the local application, received all
{FINDINGS} findings from {ANSWERS} non-abstained RAG answers in shuffled order
(seed {SEED}), each with only its cited passages and no human ratings. The rubric
was **supported** for complete support, **partial** for incomplete support
or a missing qualification, and **unsupported** for absent or contradictory
evidence. Rebuilding uses saved decisions only; it does not call a judge.

The intervals resample whole answers with replacement, keeping all their
findings together and recomputing the finding denominator on each draw.
They reflect sample variation, not judge reliability or clinical accuracy.

## Human review: separate convenience subset

{human}

Human coverage: {overlap}/{FINDINGS} findings ({overlap / FINDINGS:.1%}) from the first
{HUMAN_ANSWERS}/{ANSWERS} sampled answers. Exact agreement on the overlap:
{agreement}/{overlap} ({agreement / overlap:.1%}); blanks are excluded. The first
{HUMAN_ANSWERS} answers are a convenience subset with just one human label class.
Agreement cannot establish detection of partial or unsupported claims,
clinical correctness, or equivalence to human review. Ratings are not pooled;
the AI assessment is not human-validated.
"""
