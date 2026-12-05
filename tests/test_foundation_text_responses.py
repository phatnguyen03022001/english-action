"""Bounded Foundation response behavior; no learner score or policy invention."""
import unittest

from english_action.content.foundation_text import compare_text_response


class FoundationTextResponseTests(unittest.TestCase):
    def test_designated_error_positions_are_not_an_unordered_option_set(self):
        answer = {"kind": "choice", "mode": "position_set",
                  "options": {"a": "first", "b": "second", "c": "third"},
                  "correctKeys": ["a", "b"], "minSelections": 2, "maxSelections": 2,
                  "optionReuse": "forbidden",
                  "positions": [{"key": "p", "correctOptionKey": "a"},
                                {"key": "q", "correctOptionKey": "b"}]}
        self.assertEqual(compare_text_response(answer, {"p": "a", "q": "b"})["status"], "key_match")
        self.assertEqual(compare_text_response(answer, {"p": "b", "q": "a"})["status"], "key_mismatch")
        self.assertEqual(compare_text_response(answer, ["a", "b"])["status"], "unavailable")
        answer["positions"][1]["key"] = "p"
        self.assertEqual(compare_text_response(answer, {"p": "a"})["status"], "unavailable")

    def test_matching_pairs_and_reuse_constraints(self):
        answer = {"kind": "matching_ordering", "mode": "matching",
                  "relationMode": "pairing",
                  "tokens": {"p": "paragraph one", "q": "paragraph two",
                             "a": "heading one", "b": "heading two", "c": "distractor"},
                  "relations": [{"from": "p", "to": "a"}, {"from": "q", "to": "b"}],
                  "optionReuse": "forbidden"}
        self.assertEqual(compare_text_response(answer, {"p": "a", "q": "b"})["status"], "key_match")
        self.assertEqual(compare_text_response(answer, {"p": "b", "q": "a"})["status"], "key_mismatch")
        self.assertEqual(compare_text_response(answer, {"p": "a", "q": "a"})["status"], "unavailable")
        self.assertEqual(compare_text_response(answer, {"p": "a", "q": "missing"})["status"], "unavailable")
        answer["relations"].append({"from": "p", "to": "c"})
        self.assertEqual(compare_text_response(answer, {"p": "a", "q": "b"})["status"], "unavailable")

    def test_option_bank_uses_keys_not_normalized_labels(self):
        answer = {"kind": "fill_blank", "mode": "drag_drop", "options": {"a": "is", "b": "are", "c": "was"},
                  "blanks": {"one": {"acceptedOptionIds": ["a"]}, "two": {"acceptedOptionIds": ["b"]}},
                  "normalization": "trim_case_fold", "ambiguity": "none", "optionReuse": "forbidden"}
        self.assertEqual(compare_text_response(answer, {"one": "a", "two": "b"})["status"], "key_match")
        self.assertEqual(compare_text_response(answer, {"one": "c", "two": "b"})["status"], "key_mismatch")
        self.assertEqual(compare_text_response(answer, {"one": "is", "two": "are"})["status"], "unavailable")
        self.assertEqual(compare_text_response(answer, {"one": "a", "two": "a"})["status"], "unavailable")

    def test_open_expression_never_compares_to_sample(self):
        answer = {"kind": "extended_text", "mode": "open", "requirements": ["Preserve facts"],
                  "checklist": ["Meaning"], "reviewedExamples": ["One example"],
                  "limitations": ["No automatic score"]}
        self.assertEqual(compare_text_response(answer, "A different valid expression")["status"], "self_review")
        self.assertEqual(compare_text_response(answer, "")["status"], "unavailable")
        answer.update(kind="speech_response", mode="recorded", evidenceRequired="audio_recording")
        self.assertEqual(compare_text_response(answer, "A transcript is not audio evidence")["status"], "unavailable")

    def test_ambiguous_blanks_and_unresolved_adjacency_policy_stay_unavailable(self):
        answer = {"kind": "fill_blank", "mode": "typed", "normalization": "exact",
                  "ambiguity": "none", "blanks": {"gap": {"acceptedValues": ["is"],
                  "contextAlternatives": [{"condition": "past context", "acceptedValues": ["was"]}]}}}
        for value in ("is", "was"):
            self.assertEqual(compare_text_response(answer, {"gap": value})["status"], "unavailable")
        adjacency = {"kind": "matching_ordering", "mode": "ordering", "relationMode": "adjacency",
                     "tokens": {"a": "first", "b": "second"}, "relations": [{"from": "a", "to": "b"}],
                     "optionReuse": "forbidden", "partialCreditPolicyRef": {"locator": "unverified"}}
        self.assertEqual(compare_text_response(adjacency, ["a", "b"])["status"], "unavailable")

    def test_contextual_blanks_compare_only_complete_reviewed_response_sets(self):
        answer = {"kind": "fill_blank", "mode": "typed", "normalization": "exact", "ambiguity": "none",
                  "blanks": {"subject": {"acceptedValues": ["she"],
                              "contextAlternatives": [{"condition": "plural reading", "acceptedValues": ["they"]}]},
                             "verb": {"acceptedValues": ["is"],
                              "contextAlternatives": [{"condition": "plural reading", "acceptedValues": ["are"]}]}},
                  "acceptedResponseSets": [{"subject": "she", "verb": "is"}, {"subject": "they", "verb": "are"}]}
        for row in answer["acceptedResponseSets"]:
            self.assertEqual(compare_text_response(answer, row)["status"], "key_match")
        self.assertEqual(compare_text_response(answer, {"subject": "she", "verb": "are"})["status"], "key_mismatch")
        answer["acceptedResponseSets"].pop()
        self.assertEqual(compare_text_response(answer, {"subject": "she", "verb": "is"})["status"], "unavailable")

    def test_contextual_option_bank_allows_reuse_across_but_not_inside_solutions(self):
        answer = {"kind": "fill_blank", "mode": "dropdown", "normalization": "exact", "ambiguity": "none",
                  "optionReuse": "forbidden", "options": {"a": "first", "b": "second"},
                  "blanks": {"one": {"acceptedOptionIds": ["a", "b"]}, "two": {"acceptedOptionIds": ["a", "b"]}},
                  "acceptedResponseSets": [{"one": "a", "two": "b"}, {"one": "b", "two": "a"}]}
        for row in answer["acceptedResponseSets"]:
            self.assertEqual(compare_text_response(answer, row)["status"], "key_match")
        self.assertEqual(compare_text_response(answer, {"one": "a", "two": "a"})["status"], "unavailable")

    def test_dictation_diagnostics_do_not_infer_meaning_or_exam_credit(self):
        answer = {"kind": "short_text", "mode": "typed", "spelling": "strict",
                  "normalization": "dictation_words", "acceptedValues": ["Nine people arrived."]}
        self.assertEqual(compare_text_response(answer, "nine people arrived")["status"], "key_match")
        self.assertEqual(compare_text_response(answer, "9 people arrived")["status"], "key_mismatch")
        result = compare_text_response(answer, "Nine people arrive")
        self.assertEqual(result["status"], "key_mismatch")
        self.assertEqual(result["wordDiff"], [{"operation": "replace", "expected": ["arrived"], "actual": ["arrive"]}])
        answer["acceptedValues"].append("9 people arrived.")
        self.assertEqual(compare_text_response(answer, "9 people arrived")["status"], "key_match")
        self.assertEqual(compare_text_response(answer, "Nine arrived")["wordDiff"][0]["operation"], "delete")
        self.assertEqual(compare_text_response(answer, "Nine people finally arrived")["wordDiff"][0]["operation"], "insert")
