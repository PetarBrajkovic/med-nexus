from collections import Counter
from itertools import combinations
from math import comb
from random import Random
from statistics import fmean, quantiles

from answer_runner.metrics import ratio, score_arm
from retrieval_metrics import CUTOFFS

ACCURACY = "accuracy_abstention_wrong"
ANSWER_DENOMINATORS = {
    ACCURACY: "valid_response_count",
    "accuracy_answered_only": "answered_count",
    "macro_f1": "valid_response_count",
    "abstention_rate": "valid_response_count",
    "abstention_precision": "abstention_count",
    "abstention_recall": "scored_held_out_count",
}
LABELS = ("supported", "partial", "unsupported")


def answer_scores(rows):
    questions = {i: question for i, (question, _) in enumerate(rows)}
    responses = {i: response for i, (_, response) in enumerate(rows)}
    scores = score_arm(questions, responses)
    return {key: (scores[key], scores[count]) for key, count in ANSWER_DENOMINATORS.items()}


def retrieval_scores(rows):
    n = len(rows)
    scores = {f"recall_at_{k}": (ratio(sum(row["recall_at"][str(k)] for row in rows), n), n)
              for k in CUTOFFS}
    scores["mrr"] = (fmean(row["reciprocal_rank"] for row in rows) if n else None, n)
    return scores


def finding_scores(rows):
    counts = Counter(label for cluster in rows for label in cluster)
    n = counts.total()
    return {label: (ratio(counts[label], n), n) for label in LABELS}


def interval(values):
    if not values:
        return None
    if len(values) == 1:
        return [values[0], values[0]]
    cuts = quantiles(values, n=40, method="inclusive")
    return [cuts[0], cuts[-1]]


def bootstrap(ids, arms, score, seed, draws):
    if draws < 1:
        raise ValueError("draws must be positive")
    population = sorted(ids)
    rng = Random(seed)
    points = {arm: score([rows[q] for q in population if q in rows]) for arm, rows in arms.items()}
    samples = {arm: {key: [] for key in metrics} for arm, metrics in points.items()}
    for _ in range(draws):
        selected = rng.choices(population, k=len(population))
        for arm, rows in arms.items():
            scores = score([rows[q] for q in selected if q in rows])
            for key, (value, _) in scores.items():
                if value is not None:
                    samples[arm][key].append(value)
    return {
        arm: {key: {"estimate": value, "denominator": n,
                    "ci95": interval(samples[arm][key]), "valid_draws": len(samples[arm][key])}
              for key, (value, n) in metrics.items()}
        for arm, metrics in points.items()
    }


def mcnemar(ids, left, right):
    paired = set(ids).intersection(left, right)
    b = sum(left[q] and not right[q] for q in paired)
    c = sum(right[q] and not left[q] for q in paired)
    discordant = b + c
    tail = sum(comb(discordant, i) for i in range(min(b, c) + 1))
    p = min(1.0, 2 * tail / 2**discordant) if paired else None
    return {"eligible": len(ids), "paired": len(paired), "missing_pairs": len(ids) - len(paired),
            "left_only_correct": b, "right_only_correct": c, "p_two_sided": p}


def compare(ids, outcomes):
    return [{"metric": metric, "left": left, "right": right,
             **mcnemar(ids, arms[left], arms[right])}
            for metric, arms in outcomes.items() for left, right in combinations(arms, 2)]
