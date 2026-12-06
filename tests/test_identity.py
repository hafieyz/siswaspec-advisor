"""The advisor's name is "SiswaSpecs AI" (owner, 2026-12-06), not "Tanya":
"Tanya" is the button label, not the assistant's name."""
from test_shop_dates import DATES, LZ, SP, data

from advisor.prompts import system_prompt


def test_the_prompt_names_the_advisor_siswaspecs_ai():
    p = system_prompt(data(DATES, SP, LZ))
    assert p.startswith('You are "SiswaSpecs AI"')
    assert 'Tanya SiswaSpecs' not in p


def test_the_prompt_says_how_to_answer_who_are_you():
    p = system_prompt(data(DATES, SP, LZ))
    assert 'who you are' in p and 'SiswaSpecs AI' in p.split('who you are', 1)[1][:200]
