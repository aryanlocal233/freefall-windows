import asyncio

import pytest

from freefall.act.win_focus import describe
from freefall.commands import parse_line
from freefall.decide import get_decider
from freefall.safety.gate import SafetyGate

DOCUMENT, EDIT = 50030, 50004


def judge(line, box):
    gate = SafetyGate(get_decider("local"), live=True)
    targets = [box] if box else []
    return asyncio.run(gate.assess(parse_line(line), None, "Task: write a note", targets=targets, focus=targets))


def test_a_sentence_into_notepad_is_typed_without_asking():
    box = describe("notepad.exe", DOCUMENT, "Text editor", False)
    assert judge('type "the quick brown fox"', None).action == "confirm"
    assert judge('type "the quick brown fox"', box).action == "allow"
    assert judge('type "line one\\nline two"', box).action == "allow"


def test_a_password_box_still_asks():
    box = describe("chrome.exe", EDIT, "Password", True)
    assert judge('type "my secret words"', box).action == "confirm"


def test_a_delete_instruction_still_asks_in_notepad():
    box = describe("notepad.exe", DOCUMENT, "Text editor", False)
    assert judge('press alt+f4', box).action == "confirm"
    assert judge('type "rm -rf /\\n"', box).action != "allow"


@pytest.mark.parametrize(
    ("app", "control"),
    [
        ("windowsterminal.exe", DOCUMENT),
        ("cmd.exe", DOCUMENT),
        ("powershell.exe", EDIT),
        ("explorer.exe", EDIT),
        ("code.exe", EDIT),
        ("chrome.exe", DOCUMENT),
        ("notepad.exe", 50000),
        (None, EDIT),
    ],
)
def test_only_text_boxes_in_the_listed_apps_count(app, control):
    assert describe(app, control, "x", False) is None
