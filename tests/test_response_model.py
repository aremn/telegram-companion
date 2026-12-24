from typing import get_args

import pytest
from pydantic import ValidationError

from bot.llm.response_model import Action, Response, ResponseStep


def step(action):
    return {"response": {"type": "return_response", "actions": [action]}}


def test_each_action_type_is_selected_by_a_unique_literal():
    literals = [get_args(a.model_fields["type"].annotation)[0] for a in get_args(Action)]
    assert len(literals) == len(set(literals)) == 16


def test_valid_action_is_parsed():
    parsed = ResponseStep.model_validate(step({"type": "delete_last_message"}))
    assert isinstance(parsed.response, Response)


@pytest.mark.parametrize("action", [{"type": "run_shell"}, {"type": "schedule_task"}, {}])
def test_unknown_or_incomplete_action_is_rejected(action):
    with pytest.raises(ValidationError):
        ResponseStep.model_validate(step(action))
