from collections import Counter

from dataset import ManifestRow

from .evidence import DECISIONS


def ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def score_arm(questions: dict[str, ManifestRow], responses: dict[str, dict]) -> dict:
    confusion: Counter[tuple[str, str | None]] = Counter()
    held_out_count = true_abstentions = 0
    for qid, response in responses.items():
        question = questions[qid]
        decision = response["decision"]
        confusion[question["decision"], decision] += 1
        held_out_count += question["held_out"]
        true_abstentions += question["held_out"] and response["abstained"]

    valid = len(responses)
    abstained = sum(confusion[label, None] for label in DECISIONS)
    correct = sum(confusion[label, label] for label in DECISIONS)
    f1 = []
    for label in DECISIONS:
        gold = sum(confusion[label, predicted] for predicted in (*DECISIONS, None))
        predicted = sum(confusion[actual, label] for actual in DECISIONS)
        denominator = gold + predicted
        f1.append(2 * confusion[label, label] / denominator if denominator else 0.0)
    return {
        "question_count": len(questions),
        "valid_response_count": valid,
        "missing_response_count": len(questions) - valid,
        "answered_count": valid - abstained,
        "abstention_count": abstained,
        "correct_count": correct,
        "scored_held_out_count": held_out_count,
        "true_abstention_count": true_abstentions,
        "accuracy_abstention_wrong": ratio(correct, valid),
        "accuracy_answered_only": ratio(correct, valid - abstained),
        "macro_f1": sum(f1) / len(DECISIONS) if valid else None,
        "abstention_rate": ratio(abstained, valid),
        "abstention_precision": ratio(true_abstentions, abstained),
        "abstention_recall": ratio(true_abstentions, held_out_count),
    }
