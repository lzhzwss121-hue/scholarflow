"""Single-fact comparisons for the offline evaluator, not runtime answer rules."""
from __future__ import annotations

import unittest

from scholarflow_api.real_paper_dataset import AnswerExpectation, _contains_term, compare_answer_expectation


def quantity(value: float, unit: str, **kwargs) -> AnswerExpectation:
    return AnswerExpectation(
        comparator="numeric_with_unit", expected_value=value, expected_unit=unit, **kwargs,
    )


class RealPaperFactBindingTest(unittest.TestCase):
    def assert_fact(self, expected, text, correct, reference=""):
        result = compare_answer_expectation(expected, text, expected_reference=reference)
        self.assertEqual(result.correct_without_citation, correct, (text, result))

    def test_number_and_unit_may_not_come_from_separate_measurements(self):
        for expected, positive, negative in (
            (quantity(28.4, "BLEU"), "The BLEU score was 28.4.", "28.4 seconds and 11 BLEU."),
            (quantity(28.4, "BLEU"), "28.4 BLEU, 11 seconds.", "BLEU: 11; latency: 28.4 seconds."),
            (quantity(5, "秒"), "5 秒", "5 毫秒"),
            (quantity(5, "s"), "5 seconds", "5ms"),
            (quantity(5, "milliseconds"), "5 毫秒", "5 秒"),
            (quantity(12, "%"), "12 percent", "12 秒且 31%"),
            (quantity(12, "%"), "12％", "12个百分点"),
            (quantity(12, "percentage point"), "12 percentage points", "12 percent"),
            (quantity(12, "percent"), "百分之12", "12 pp"),
        ):
            with self.subTest(expected=expected, text=negative):
                self.assert_fact(expected, positive, True)
                self.assert_fact(expected, negative, False)

    def test_sign_identifiers_and_tolerance(self):
        for expected, positive, negative in (
            (quantity(-2.5, "dB"), "−2.5 dB", "+2.5 dB"),
            (quantity(12, "%"), "12%", "−12%"),
            (quantity(0.1, "%", absolute_tolerance=1), "0.2%", "-0.1%"),
            (quantity(28.4, "BLEU", absolute_tolerance=.05), "28.45 BLEU", "28.451 BLEU"),
            (quantity(10, "%", relative_tolerance=.01), "10.1%", "10.2%"),
            (quantity(1, "F1"), "F1: 1.0.", "F1: 0.3."),
            (AnswerExpectation(comparator="numeric", expected_value=50), "50", "ResNet-50 has 3 layers"),
            (AnswerExpectation(comparator="numeric", expected_value=1), "1", "Table 1 reports 10."),
        ):
            with self.subTest(expected=expected):
                self.assert_fact(expected, positive, True)
                self.assert_fact(expected, negative, False)

    def test_condition_and_metric_belong_to_the_measurement(self):
        expected = quantity(76.2, "%", required_terms=["zero-shot", "accuracy", "ImageNet"])
        self.assert_fact(expected, "At 76.2%, zero-shot accuracy is reported on ImageNet.", True)
        for text in (
            "Zero-shot accuracy on ImageNet is 50%, while CIFAR recall is 76.2%.",
            "ImageNet accuracy is 76.2%; zero-shot accuracy is 58%.",
            "ImageNet zero-shot accuracy 51%, recall 76.2%.",
            "ImageNet zero-shot accuracy is 76.2% and 99%.",
        ):
            with self.subTest(text=text):
                self.assert_fact(expected, text, False)

    def test_reference_object_direction_and_condition_even_without_required_terms(self):
        expected = quantity(12, "percent")
        gold = "Method Alpha reports an error rate of 12 percent on Dataset A."
        self.assert_fact(expected, "On Dataset A, Method Alpha reports an error rate of 12%.", True, gold)
        for text in (
            gold.replace("Dataset A", "Dataset B"),
            gold.replace("Alpha", "Beta"),
            gold.replace("error rate", "accuracy"),
            gold.replace("reports", "does not report"),
            gold.replace("reports an error rate of", "reduces the error rate by"),
            gold + " Method Alpha reports an error rate of 99 percent on Dataset A.",
        ):
            with self.subTest(text=text):
                self.assert_fact(expected, text, False, gold)
        delta = "Method A reduces error by 12%."
        self.assert_fact(expected, "Method A increases error by 12%.", False, delta)
        self.assert_fact(expected, "Method A reduces error to 12%.", False, delta)

    def test_slots_must_describe_the_same_fact(self):
        expected = AnswerExpectation(
            comparator="required_fact_slots", expected_unit="%", absolute_tolerance=.05,
            expected_value={"dataset": "ImageNet", "metric": "accuracy",
                            "value": 76.2, "condition": "zero-shot"},
        )
        self.assert_fact(expected, "At 76.24 percent, zero-shot accuracy is reported on ImageNet.", True)
        for text in (
            "ImageNet zero-shot accuracy is 60%; CIFAR recall is 76.2%.",
            "ImageNet accuracy is 76.2%. CIFAR is evaluated zero-shot.",
            "ImageNet zero-shot accuracy is 76.2 seconds and recall is 11%.",
            "ImageNet zero-shot recall 76.2%, accuracy 61%.",
            "ImageNet zero-shot accuracy is 76.2 percentage points.",
        ):
            with self.subTest(text=text):
                self.assert_fact(expected, text, False)
        text_slots = AnswerExpectation(
            comparator="required_fact_slots",
            expected_value={"model": "CLIP", "metric": "accuracy", "condition": "zero-shot"},
        )
        self.assert_fact(text_slots, "CLIP reports zero-shot accuracy.", True)
        self.assert_fact(text_slots, "CLIP is evaluated. ViT reports zero-shot accuracy.", False)

    def test_multi_metric_slots_do_not_swap_or_reuse_values(self):
        expected = AnswerExpectation(
            comparator="required_fact_slots", expected_unit="%",
            expected_value={"precision": 80, "recall": 60},
        )
        reference = "precision 80%, recall 60%"
        self.assert_fact(expected, "recall 60 percent; precision 80%.", True, reference)
        self.assert_fact(expected, "recall 80%; precision 60%.", False, reference)
        self.assert_fact(expected, "precision 80%.", False, reference)
        self.assert_fact(expected.model_copy(update={"expected_value": {"recall": 60}}),
                         "recall 60%", True, reference)
        equal = expected.model_copy(update={"expected_value": {"precision": 80, "recall": 80}})
        self.assert_fact(equal, "precision and recall 80%", False)

    def test_unmeasured_context_cannot_supply_a_different_object_or_metric(self):
        expected = quantity(12, "%", required_terms=["Dataset A", "accuracy"])
        for text in (
            "Accuracy on Dataset AA is 12%.",
            "Dataset A accuracy was not reported, Dataset B recall is 12%.",
            "Accuracy on Dataset A is unknown and Dataset B recall is 12%.",
            "On Dataset A, accuracy is unavailable and recall is 12%.",
        ):
            with self.subTest(text=text):
                self.assert_fact(expected, text, False)
        self.assert_fact(expected, "On Dataset A, accuracy is 12%.", True)

    def test_scalar_and_named_units_are_not_interchangeable(self):
        scalar = AnswerExpectation(comparator="numeric", expected_value=12)
        self.assert_fact(scalar, "The value is 12.", True, "The value is 12.")
        self.assert_fact(scalar, "The value is 12%.", False, "The value is 12.")
        self.assert_fact(scalar, "The value is 12 seconds.", False, "The value is 12%.")
        self.assert_fact(quantity(28.4, "BLEU"), "BLEU: 28.4 seconds.", False)
        self.assert_fact(quantity(28.4, "BLEU"), "BLEU: 28.4.", True)
        self.assert_fact(quantity(12, "%"), "12% or 99 seconds", False, "12%")
        self.assert_fact(quantity(12, "%"), "12%-points", False, "12%")
        self.assert_fact(quantity(12, "%"), "12% and 99", False, "12%")
        self.assert_fact(quantity(12, "ROUGE-L"), "12 ROUGE-L", True)
        self.assert_fact(quantity(12, "ROUGE"), "12 ROUGE-L", False)

    def test_single_value_cannot_borrow_the_previous_subject_or_be_retracted(self):
        expected = quantity(12, "%", required_terms=["Method Alpha", "Dataset A", "error rate"])
        reference = "Method Alpha reports an error rate of 12 percent on Dataset A."
        for text in (
            "Method Alpha reports an error rate on Dataset A and Method B reports accuracy 12%.",
            "Method Alpha reports an error rate on Dataset B, unlike Dataset A where accuracy is 12%.",
            "Method Alpha reports an error rate of 12 percent on Dataset A but actually 12 seconds.",
            "Method Alpha reports an error rate of 12 percent on Dataset A. This result is incorrect.",
        ):
            with self.subTest(text=text):
                self.assert_fact(expected, text, False, reference)
        self.assert_fact(expected, "On Dataset A, Method Alpha reports an error rate of 12%.", True, reference)
        self.assert_fact(expected, "Method Alpha reports an error rate of 12% on Dataset A, in 5 seconds.",
                         True, reference)

    def test_named_terms_cannot_use_substrings_of_different_entities(self):
        for name, different in (
            ("Dataset Z", "Dataset ZZ"), ("Dataset Z", "Dataset Z-2"),
            ("Method 3", "Method 3.1"), ("ImageNet", "ImageNet-1k"),
        ):
            with self.subTest(name=name, different=different):
                self.assertFalse(_contains_term(different, name))
                self.assertTrue(_contains_term(f"evaluated on {name}.", name))
