"""The code of a door, a lock or an alarm that a plugin keeps in a device state
is hidden wherever the state is shown; the number of a slot is not."""
import json

import pytest

from mcp_server.common import device_props as props
from mcp_server.tools.plugin_dev_tools import history_masking as history

MASK = props.MASK


@pytest.mark.parametrize("value, is_one", [
    ("4821", True), (4821, True), (4821.0, True), ("48 21", True), ("4-8-2-1", True),
    ("Jane 4821", True), (["12", "4821"], True), ({"3": "4821"}, True),
    ("482", False), (3, False), ("slot 12", False), ("", False), (None, False), (True, False),
    ("2026-12-20 18:05:11", False), ("Jane", False), ([1, 2, 3], False)])
def test_what_holds_a_code(value, is_one):
    assert props.holds_a_code(value) is is_one


def test_a_code_and_its_twin_are_hidden_and_the_slot_is_not():
    states = {"userCode1": "4821", "userCode1.ui": "4821", "lastUserCode": 3, "lastUserCode.ui": "3",
              "lastUser": "Jane", "users": '{"doorCode": "4821", "slot": 3}'}
    out = props.redact_states(states)
    assert out["userCode1"] == out["userCode1.ui"] == MASK
    assert out["lastUserCode"] == 3 and out["lastUserCode.ui"] == "3" and out["lastUser"] == "Jane"
    assert "4821" not in json.dumps(out) and '"slot": 3' in out["users"]


def test_a_boards_pin_is_no_code_whatever_it_reads():
    states = {"analogPin": 1023, "ledPins": "1023", "pin": "1023"}
    assert props.redact_states(states) == {"analogPin": 1023, "ledPins": "1023", "pin": MASK}


def test_the_state_shown_in_the_clients_list_is_hidden_too():
    out = props.redact_entity_data({
        "displayStateId": "userCode1", "displayStateValRaw": "4821", "displayStateValUi": "4821",
        "displayStateVal": "4821", "states": {"userCode1": "4821"}})
    assert "4821" not in json.dumps(out)
    out = props.redact_entity_data({
        "displayStateValRaw": "4821", "states": {"userCode1": "4821", "count": 5}})
    assert "4821" not in json.dumps(out)


def test_what_a_trigger_compares_with():
    assert props.shown_state_value("userCode1", "4821") == MASK
    assert props.shown_state_value("lastUserCode", "3") == "3"


@pytest.mark.parametrize("own", [None, {"lastusercode": "lastUserCode"}])
def test_a_history_column_is_hidden_when_one_row_holds_a_code(own):
    rows = [{"id": 1, "ts": "x", "lastusercode": "3"}, {"id": 2, "ts": "y", "lastusercode": "4821"}]
    shown, carried, last, hidden = history.mask_read(
        ["id", "ts", "lastusercode"], rows, {"lastusercode": ("w", "12")}, None, own)
    assert hidden == ["lastusercode"] and {r["lastusercode"] for r in shown} == {MASK}
    assert carried == {"lastusercode": ("w", MASK)}
    shown, _, _, hidden = history.mask_read(["lastusercode"], rows[:1], None, None, own)
    assert hidden == [] and shown[0]["lastusercode"] == "3"
    # The row before the window counts as well.
    _, _, _, hidden = history.mask_read(["lastusercode"], rows[:1], {"lastusercode": ("w", "4821")},
                                        None, own)
    assert hidden == ["lastusercode"]


def test_the_list_of_columns_says_it_may_be_hidden():
    out = history.note_columns_to_be_hidden(
        {}, iter([("lastusercode", "text"), ("userpin", "text"), ("onoffstate", "boolean")]))
    assert out["masked_columns"] == ["userpin"]
    assert "Those of lastusercode will be hidden if one of them is a code" in out["masked_note"]
    assert "onoffstate" not in out["masked_note"]


@pytest.mark.parametrize("name, may", [
    ("usercode1", True), ("last_user_code", True), ("lastusercode", True), ("doorcodes", True),
    ("usercodecount", False), ("codesinuse", False), ("errorcode", False), ("postcode", False),
    ("weathercode", False), ("ledpin", False), ("doorstate", False)])
def test_which_columns_may_hold_one(name, may):
    assert history.may_hold_a_code(name) is may
