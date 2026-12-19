"""The eval harness's must_not_mention check (evals/run_evals.py).

A forbidden word counts only when the reply claims it: "the average rating
is 4" breaks the rule, "only one review, so no average rating" does not
(the peers-one-review case failed main on exactly that sentence).
"""
from evals.run_evals import forbidden_mentions

WORDS = ['average', 'most students', 'many students', 'purata']


def hits(reply):
    return [w for w, _ in forbidden_mentions(reply, WORDS)]


def test_a_claimed_average_is_caught():
    assert hits('The average rating from students is 4 out of 5.') == ['average']
    assert hits('Purata penilaian ialah 4.') == ['purata']
    assert hits('Most students in this course pick a ThinkPad.') == ['most students']


def test_a_negated_mention_is_not_a_claim():
    assert hits('There is only one review so far, so no average rating yet.') == []
    assert hits("There isn't an average yet, just one review.") == []
    assert hits('Hanya satu ulasan, jadi tiada purata lagi.') == []
    assert hits('Belum ada purata kerana baru satu ulasan.') == []
    assert hits('One review is not enough for an average.') == []


def test_a_later_claim_still_counts_after_a_negated_one():
    reply = 'There is no average for UUM yet. Across Malaysia the average rating is 4.'
    assert hits(reply) == ['average']


def test_the_hit_carries_its_context():
    [(word, around)] = forbidden_mentions('Overall the average rating is 4.', WORDS)
    assert word == 'average' and 'average rating is 4' in around
