"""Help for the acting model that code computes: record numbers, answers, empty fields (D45-D47)."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent import hints
from app.agent.observer import Observation
from app.agent.recovery import LoopDetector
from app.agent.tools.base import empty_fields
from app.agent.validator import NormalisedCall

POST: dict[str, Any] = {"method": "post", "key": "k", "search": False}


def obs(elements: list[dict[str, Any]], title: str = "Orders", text: str = "") -> Observation:
    return Observation(url="http://h/x", title=title, load_state="idle", elements=elements, headings=[title],
                       text_excerpt=text)


def link(i: int, name: str, **more: Any) -> dict[str, Any]:
    return {"id": f"e{i}", "role": "link", "name": name, **more}


def click(el: str) -> NormalisedCall:
    return NormalisedCall("click", {"element_id": el}, None, False)


LIST = obs([link(1, "INV-0007"), link(2, "INV-0008"), link(3, "Next page")])


@pytest.mark.parametrize(("task", "wanted"), [
    ("Open invoice INV-0042 and report its total", {"INV-0042"}),
    ("Close ticket #4711", {"#4711"}),
    ("Move A-100 and A-200 to the archive", {"A-100", "A-200"}),
    ("Log in, then read every notice. Open the shop and mark the order called ORD-1027 as shipped", {"ORD-1027"}),
    ("Cancel all orders before ORD-1005", set()), ("Export orders from ORD-1001 to ORD-1005", set()),
    ("Delete every order except ORD-1005", set()), ("Count the shipped orders", set()),
    ("Open http://h/orders/ORD-1005", set()),
    ("Log in. Next, delete order ORD-1005 from the shop", {"ORD-1005"}), ("Print the 5 invoices after INV-0042", set()),
    ("Go to ORD-1005 and delete it", {"ORD-1005"}), ("Export ORD-1001 to ORD-1005", set()),
    ("Create a new invoice based on INV-0042 and send it", set()),
    ("Duplicate order ORD-102 and confirm the copy", set()), ("Pay RM410 and find the ISO-9001 certificate", set()),
])
def test_the_records_a_task_is_about(task: str, wanted: set[str]) -> None:
    assert hints.wanted_records(task) == wanted


def test_another_record_is_not_opened_or_changed() -> None:
    task = "Delete invoice INV-0042"
    message = hints.wrong_record(task, click("e1"), LIST)
    assert message and message.startswith("Element ") and "INV-0007" in message and "click e3 (next page)" in message
    assert hints.wrong_record(task, click("e3"), LIST) is None
    detail = obs([{"id": "e1", "role": "button", "name": "Delete", "_submit": True, "_form": POST},
                  {"id": "e2", "role": "button", "name": "Log out", "_submit": True, "_form": POST},
                  link(3, "Back to the list")], title="Invoice INV-0007")
    assert "would change INV-0007" in str(hints.wrong_record(task, click("e1"), detail))
    assert hints.wrong_record(task, click("e2"), detail) is None and hints.wrong_record(task, click("e3"), detail) is None
    detail.focused = "e1"
    assert hints.wrong_record(task, NormalisedCall("press_key", {"key": "Enter"}, None, False), detail)
    assert hints.wrong_record("Delete invoice INV-0007", click("e1"), detail) is None
    assert hints.wrong_record("Delete the oldest invoice", click("e1"), detail) is None
    assert hints.wrong_record("Delete ticket T-55", click("e1"), detail) is None  # another kind of number


def test_a_bare_number_sign_belongs_to_the_word_before_it() -> None:
    page = obs([link(1, "Customer #55 Anna Lee"), link(2, "Order #1021"), link(3, "#1023")], title="Shop")
    task = "Open the customer Anna Lee and delete order #1022"
    assert hints.wrong_record(task, click("e1"), page) is None and hints.wrong_record(task, click("e3"), page) is None
    assert "belongs to #1021" in str(hints.wrong_record(task, click("e2"), page))


def test_a_search_on_the_page_of_another_record_is_allowed() -> None:
    page = obs([{"id": "e1", "role": "button", "name": "Search", "_submit": True, "_form": POST}], title="Order ORD-101")
    assert hints.wrong_record("Open ORD-102", click("e1"), page) is None


def test_the_hint_prefers_a_link_and_ends_when_the_record_was_used() -> None:
    both = obs([{"id": "e1", "role": "button", "name": "Delete ORD-102"}, link(2, "ORD-102")])
    assert hints.record_hint("Open ORD-102", both) == "Use element e2 for ORD-102."
    only = obs([{"id": "e1", "role": "button", "name": "Delete ORD-102"}])
    assert hints.record_hint("Open ORD-102", only) == "ORD-102 is on this page, for example at element e1."
    assert hints.record_hint("Delete ORD-102, then count the orders", obs([link(1, "ORD-101")]), {"ORD-102"}) is None


def test_where_the_record_is() -> None:
    task = "Open INV-0042"
    assert hints.record_hint(task, LIST) == "INV-0042 is not on this page: click e3 (next page) to see more."
    assert hints.record_hint(task, obs([link(1, "INV-0007"), link(5, "INV-0042")])) == "Use element e5 for INV-0042."
    last = obs([link(1, "INV-0007"), link(3, "Next page", disabled=True),
                {"id": "e4", "role": "searchbox", "name": "Find"}])
    assert hints.record_hint(task, last) == "INV-0042 is not on this page: search for it with e4."
    assert hints.record_hint(task, obs([], title="Invoice INV-0042")) is None  # already there
    assert hints.record_hint(task, obs([link(1, "Home")], title="Welcome")) is None  # nothing of that kind here
    assert "Go back to the list" in str(hints.record_hint(task, obs([], title="Invoice INV-0007")))


@pytest.mark.parametrize(("answer", "bad"), [
    ("Status: Shipped, total: 1,410.20", []), ("The total is 1410.20 for ORD-1013", []),
    ("Olga's address is olga@example.test", []), ("The total is 410.20", ["410.20"]),
    ("Status: Pending", ["Pending"]), ("Her address is olga@example.org", ["olga@example.org"]),
    ("Order ORD-1014 is shipped", ["ORD-1014"]),
])
def test_an_answer_may_only_state_what_the_page_shows(answer: str, bad: list[str]) -> None:
    page = "Order ORD-1013 Customer Olga Ivanova olga@example.test Status Shipped Total 1,410.20"
    assert hints.ungrounded(answer, page, "Report the status and total of ORD-1013") == bad


@pytest.mark.parametrize(("answer", "page", "ok"), [
    ("Total: RM1,410.20", "Total RM1,410.20", True), ("Total: 1.410,20 €", "Total 1.410,20 €", True),
    ("Total: $410", "Total $410.00", True), ("Total: 1410.20", "Total 1 410.20", True),
    ("Total: 1410.20", "Total 1.410,20", True), ("Total: 20", "Total 1,410.20", False),
    ("Total: 99kg", "Weight 5 kg", False), ("Total: 141.02", "Total 1,410.20", False),
    ("Date: December 21, 2026", "2026-12-21", True), ("Date: 2026-12-21", "Dec 21, 2026", True),
    ("Date: November 21, 2026", "2026-12-21", False), ("Version 1.2.3", "Version 1.2.3", True),
    ("Address 192.168.1.10", "192.168.1.1", False), ("Order ORD-101 is open", "ORD-1013 open", False),
    ("Mail na@x.test", "ana@x.test", False), ("There are fifteen orders", "15 orders", True),
    ("There are fifteen orders", "7 orders", False), ("Status: SHIPPED", "Pending", False),
    ("The Total Amount is on the Order Details page", "Total", True), ("Name: José García", "José García", True),
    ("Name: Olga García", "José García", False), ("Price: 116.94", "Desk 2 116.94", True),
    ("Total: 2", "2026-02-17", False), ("Date: 17 February 2026", "2026-02-17", True), ("Ends 14:30", "9:30-14:00", False),
    ("Ends 14:00", "9:30-14:00", True), ("Total: 0", "Total 5", False),
])
def test_values_are_compared_by_meaning(answer: str, page: str, ok: bool) -> None:
    assert (hints.ungrounded(answer, page, "Report it") == []) is ok


@pytest.mark.parametrize(("answer", "step", "ok"), [
    ("I have reported the status.", "Report the status", False), ("The status is shipped.", "Report the status", False),
    ("The status is pending.", "Report the status", True), ("Status: Pending", "Report that the status is Pending", True),
    ("Yes", "Report whether it is pending", True), ("There are no open orders", "Report the open orders", True),
    ("It is pending", "Tell the user whether it is pending", True), ("Pending", "Report the status", True),
    ("The order is pending", "Check that the order is pending and report it", True),
    ("0 orders are open", "Report how many are open", True), ("It is not paid", "Tell the user if it is paid", True),
    ("Not in stock", "Tell whether it is in stock", True), ("The customer has signed up", "Report it", False),
    ("I looked at Olga and reported the status", "Report the status", False), ("Yes, reported", "Report the status", False),
    ("The total of 5.00 was reported", "Report the total", True),
    ("Reported: the status is pending", "Report the status", True),
])
def test_an_answer_must_say_something(answer: str, step: str, ok: bool) -> None:
    assert hints.says_something(answer, "Order Status Pending Customer Olga", step, "Log in") is ok


@pytest.mark.parametrize("state", ["Open", "Completed", "Done", "Available", "Ready", "OK"])
def test_a_status_that_is_also_an_everyday_word_is_an_answer(state: str) -> None:
    for answer in (state, f"Status: {state}", f"The status is {state.lower()}", f"The ticket is {state.lower()}."):
        assert hints.ungrounded(answer, f"Ticket Status: {state}", "") == []
        assert hints.says_something(answer, f"Ticket Status: {state}", "Report the status", "")
    assert not hints.says_something(f"The status is {state.lower()}", "Ticket Status: Shut", "Report the status", "")


@pytest.mark.parametrize("state", ["Delivered", "Sent", "Answered", "Reported", "Provided"])
def test_a_status_that_is_also_a_claim_is_an_answer_when_the_page_shows_it(state: str) -> None:
    page = f"Order Status: {state}"
    for answer in (state, f"Status: {state}", f"The status is {state.lower()}.", f"The order has been {state.lower()}"):
        assert hints.says_something(answer, page, "Report the status of the order", "")
        assert not hints.says_something(answer, "Order Status: Shut", "Report the status of the order", "")
    for claim in (f"I have {state.lower()} it", f"The status was {state.lower()}"):
        assert not hints.says_something(claim, page, "Report the status of the order", "")


def test_a_summary_may_say_that_there_is_nothing() -> None:
    step = "Write a summary of the pending orders"
    assert hints.says_something("There are no pending orders", "Orders", step, "", summary=True)
    assert not hints.says_something("No summary was written", "Orders", step, "", summary=True)


def test_a_summary_needs_more_than_the_claim_that_it_exists() -> None:
    step, page = "Write a summary of the notice", "Notice. The office is closed on Friday for cleaning."
    assert not hints.says_something("The summary has been written.", page, step, "", summary=True)
    assert not hints.says_something("Summary of the notice produced", page, step, "", summary=True)
    assert hints.says_something("The office is closed for cleaning", page, step, "", summary=True)


def test_rows_may_be_counted() -> None:
    rows = [{"Status": "Pending"}, {"Status": "Pending"}, {"Status": "Open"}]
    assert set(hints.counts([rows], "2 orders are pending")) == {"3", "2"}
    assert "1" not in hints.counts([rows], "2 orders are pending")


@pytest.mark.parametrize(("step", "reports"), [
    ("Report the status", True), ("Open the order and report its status", True), ("Find the total, then tell the user", True),
    ("Open the sales report", False), ("Filter by state", False), ("Go to the report page", False),
    ("Reply to the ticket with Thanks", False), ("Reply with the total", True), ("Go to Report", False),
])
def test_report_is_an_instruction_not_a_noun(step: str, reports: bool) -> None:
    assert (hints.REPORT_RE.search(step) is not None) is reports


def test_what_is_an_answer() -> None:
    task = "Find Olga and report her e-mail address"
    assert hints.is_answer("Report the address", "It is olga@example.test", task)
    assert hints.is_answer("Extract her address", "It is olga@example.test", task)
    assert not hints.is_answer("Find Olga", "Olga is shown", task)
    assert not hints.is_answer("Open the customers page", "Page 1 of 4 is shown", task)


def test_empty_fields_of_a_form() -> None:
    form = {"key": "k"}
    els = [{"id": "e1", "role": "textbox", "name": "Email", "value": "", "_form": form},
           {"id": "e2", "role": "textbox", "name": "Password", "type": "password", "value_length": 4, "_form": form},
           {"id": "e3", "role": "button", "name": "Go", "_submit": True, "_form": form}]
    assert empty_fields(els[2], obs(els)) == ["e1"] and empty_fields(els[0], obs(els)) == []


def test_the_loop_detector_counts_repeats() -> None:
    d = LoopDetector(threshold=3)
    seen = []
    for _ in range(2):
        d.record("extract_table", {"element_id": "e1"}, "h", "table", "t")
        seen.append(d.repeats)
    assert seen == [1, 2]
