"""D57: a file or summary step is done only by a file or summary of the rows the task asks for. The second chaos suite
reported unfiltered tables as "the pending orders" (7 runs) and a one-page summary as the count (1 run)."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent import hints, verifier

STATUSES = ["Pending"] * 7 + ["Shipped"] * 15 + ["Cancelled"] * 8
ORDERS = [{"Order ID": f"ORD-{1001 + i}", "Customer": f"Person {i % 18}", "Status": s, "Total": f"{10 + i}.00"}
          for i, s in enumerate(STATUSES)]
PENDING = [r for r in ORDERS if r["Status"] == "Pending"]
T01 = ("Open the demo website, log in using the provided test account, find all pending orders, export them to CSV "
       "and generate a summary.")
T03 = "Log in to the demo shop with the provided test account and export all cancelled orders to a CSV file."


def test_the_value_a_task_names_is_found_in_the_data() -> None:
    assert hints.task_values(T01, [ORDERS]) == {"Status": {"pending"}}
    assert hints.task_values(T03, [ORDERS]) == {"Status": {"cancelled"}}


@pytest.mark.parametrize("task", [
    "Log in to the demo shop with the provided test account and extract the full customers table, from every page, "
    "to a CSV file.",
    "Open the orders page and export the orders.", "Export Person 3's details."])  # a value of one row only
def test_a_task_without_a_value_of_the_table_names_none(task: str) -> None:
    assert hints.task_values(task, [ORDERS]) == {}


def test_a_status_called_open_is_no_value_of_a_setup_clause() -> None:
    rows = [{"Ticket": f"T{i}", "Status": "Open" if i % 2 else "Closed"} for i in range(6)]
    assert hints.task_values("Open the tickets page and export the tickets.", [rows]) == {}
    assert hints.task_values("Export all closed tickets.", [rows]) == {"Status": {"closed"}}


def test_only_rows_with_the_value_asked_fit() -> None:
    values = hints.task_values(T01, [ORDERS])
    assert hints.data_misfit(PENDING, None, values) is None
    why = hints.data_misfit(ORDERS, None, values)
    assert why is not None and why.startswith("23 of its 30 rows have Status 'Shipped', not pending")


def test_one_page_of_a_longer_list_never_fits() -> None:
    why = hints.data_misfit(PENDING[:5], (1, 7), {"Status": {"pending"}})
    assert why is not None and "the list has 7" in why and "all_pages=true" in why
    assert "more pages" in (hints.data_misfit(ORDERS[:5], (None, 0), {}) or "")


def test_a_table_without_the_column_is_not_judged_on_it() -> None:
    assert hints.data_misfit([{"Name": "A"}, {"Name": "B"}], None, {"Status": {"pending"}}) is None


def _ev(files: list[dict[str, Any]] = (), summaries: list[dict[str, Any]] = ()) -> verifier.StepEvidence:  # type: ignore[assignment]
    return verifier.StepEvidence(artifacts=list(files), summaries=list(summaries))


def _misfit(bad: set[str]) -> Any:
    return lambda ref, summary=None: "it holds other rows" if ref in bad else None


def test_an_export_step_is_done_by_the_file_of_the_rows_asked() -> None:
    good = {"kind": "CSV", "name": "pending.csv", "rows": 7, "data_ref": "d2"}
    wrong = {"kind": "CSV", "name": "all.csv", "rows": 30, "data_ref": "d1"}
    check = verifier.builtin_intent_check("Export the pending orders to CSV.", _ev([wrong]), _misfit({"d1"}))
    assert check is not None and not check.passed and check.check == "file_holds_the_data_asked"
    assert "all.csv does not hold what the task asks" in check.detail
    check = verifier.builtin_intent_check("Export the pending orders to CSV.", _ev([wrong, good]), _misfit({"d1"}))
    assert check is not None and check.passed  # the latest file decides; the wrong one is named in the result
    check = verifier.builtin_intent_check("Export the pending orders to CSV.", _ev([good, wrong]), _misfit({"d1"}))
    assert check is not None and not check.passed


def test_a_downloaded_file_without_a_table_is_judged_as_before() -> None:
    pdf = {"kind": "DOWNLOAD", "name": "invoice.pdf", "rows": None}
    check = verifier.builtin_intent_check("Download the invoice.", _ev([pdf]), _misfit({"d1"}))
    assert check is not None and check.passed


def test_a_summary_step_is_done_by_a_summary_of_the_rows_asked() -> None:
    check = verifier.builtin_intent_check("Generate a summary of the result.", _ev(summaries=[{"data_ref": "d1"}]),
                                          _misfit({"d1"}))
    assert check is not None and not check.passed and check.check == "summary_of_the_data_asked"
    assert "summarise_data on the data that does" in check.detail
    check = verifier.builtin_intent_check("Generate a summary of the result.",
                                          _ev(summaries=[{"data_ref": "d1"}, {"data_ref": "d2"}]), _misfit({"d1"}))
    assert check is not None and check.passed
    no = verifier.builtin_intent_check("Generate a summary.", _ev(), _misfit(set()))
    assert no is not None and not no.passed and no.detail == "no summary produced"


def test_without_a_misfit_judge_the_checks_are_as_before() -> None:
    wrong = {"kind": "CSV", "name": "all.csv", "rows": 30, "data_ref": "d1"}
    check = verifier.builtin_intent_check("Export the pending orders to CSV.", _ev([wrong]))
    assert check is not None and check.passed


@pytest.mark.parametrize("task", [
    "Log in to the demo shop with the provided test account, export all pending orders to a CSV file and tell me how "
    "many there are.",  # QA16 round 1
    "Tell me how many pending orders there are and export them to a CSV file.",
    "Find the number of pending orders and save them to a CSV file.",
    "Export all pending orders with their order number and total to a CSV file.",
    "Count the pending orders and export them to CSV."])
def test_a_count_in_the_task_never_switches_off_the_filter_of_a_file(task: str) -> None:
    assert hints.task_values(task, [ORDERS]) == {"Status": {"pending"}}


@pytest.mark.parametrize("task", [
    f"{T01} Don't include shipped or cancelled orders.",  # QA16 round 3
    "Find all pending orders and export them to CSV (exclude shipped and cancelled orders).",
    "Export the pending orders, no shipped or cancelled ones.", "Export the orders, leaving out shipped and cancelled.",
    "Export the orders (ignore shipped and cancelled orders).", "Export the orders; skip the shipped and cancelled ones.",
    "Shipped and cancelled orders should not be included. Export the orders.",
    "I don't need shipped or cancelled ones; export the orders.", "Export the orders that aren't cancelled.",
    "Export the orders that are not cancelled to CSV.", "Export all orders except the cancelled ones.",
    "Export all orders other than Shipped.", "Export the non-cancelled orders.",
    "Cancelled orders should not be included. Export the orders.", "Export the pending and shipped orders.",
    "Export the orders that aren\u2019t cancelled to a CSV file.",  # QA16 round 4: a typographic apostrophe
    "Export the orders to a CSV file, excluding every order with the status cancelled.",  # five words between
    "Export every order, apart from the ones that were cancelled, to a CSV file.",
    "Export the orders except for those whose status is Cancelled.",
    "Export the orders without any of the orders that have been cancelled.", "Export all, save for the cancelled ones.",
    "Export the orders that haven\u2019t been shipped yet.", "Cancelled orders shouldn\u2019t be included in the file.",
    "Export the orders but leave the cancelled ones out.", "Export the orders, filtering out the cancelled ones.",
    # QA16 round 5: wordings no list of leave-out words held; now any word code does not know makes the value unclear
    "Export the orders to a CSV file. Cancelled orders dont need to be in it.",
    "Export the orders to a CSV file.\nDo not include:\n- cancelled orders",
    "Export the orders to a CSV file, disregarding the cancelled ones.",
    "Export the orders to a CSV file, excl. cancelled ones.", "Export the orders, discarding cancelled orders.",
    "Export the orders and hide the cancelled ones.", "Export the orders; get rid of cancelled orders.",
    "Export the orders, barring cancelled ones.", "Export the orders exclusive of cancelled orders.",
    "Export the orders w/o the cancelled ones.", "Export the orders (cancelled ones unwanted).",
    "Export the orders; cancelled ones are irrelevant.", "Export the orders, i.e. cancelled ones out.",
    "Export the orders, filtering cancelled orders away.", "Export the orders; cancelled ones shouldnt be there.",
    "Export the orders. Exclude these statuses:\n- Cancelled", "Export the orders except e.g. cancelled ones.",
    # the price of judging the whole task: a leave-out word elsewhere also makes it unclear (a refusal, never a
    # wrong success)
    "Export the pending orders. Do not change anything on the site.",
    # QA16 round 6: a sign that leaves rows out, and a task that asks for all rows besides the value
    "Export the orders with status != cancelled to a CSV file.", "Export the orders to a CSV file (status <> Cancelled).",
    "Export the orders with status \u2260 cancelled.", "Export the orders, Status: !Cancelled.",
    "Export the orders [status=-cancelled].", "Export the orders -cancelled.", "Export the orders (!cancelled).",
    "Export the orders ^cancelled.", "Export the orders ~cancelled.", "Export the orders (cancelled \u2717).",
    "Export all orders to a CSV file and generate a summary of the pending orders.",
    "Export all orders to a CSV file, then tell me how many are pending.",
    "Export all orders; I want a summary of shipped orders.",
    "Save all orders to a CSV file. Then make a summary of the cancelled orders.",
    "Export pending orders. Then export all orders.", "Export orders to CSV and summarise the pending orders.",
    "Open all orders, export them and summarise the pending orders.",  # "them" are the orders opened
    # QA16 round 7: the file of all rows and the value in one part, or a file step naming no rows
    "Export all orders to a CSV file with a summary of the pending orders.",
    "Export all orders from every page to CSV with a pending orders summary.",
    "Open the orders page, export to CSV and summarise the pending orders.",
    "Export all to CSV and summarise the pending orders.",
    "Export all pages to a CSV file and generate a summary of the pending orders.",
    "Export every order to a CSV file for a summary of the pending orders.",
    "Export all orders to CSV with the pending orders summarised.",
    "Export a CSV file of all orders with a summary of how many are pending.",
    "Export all the orders on every page to a CSV with the pending summary.",
    "Export all orders to CSV for pending order summary.", "Export all results to CSV and summarise the pending orders.",
    "Export all statuses to CSV and summarise the pending orders.",
    "Download the CSV and give me a summary of the pending orders.",
    "Open the orders page and export them to CSV with a summary of the pending ones.",
    "Export the pending orders to CSV with a summary of all orders.",
    # QA16 round 8: a file step in other words, "every page" without the value, "results"
    "Extract every page to a spreadsheet file and generate a summary of the pending orders.",
    "Produce a spreadsheet of all pages. Summarise the pending orders.",
    "Write all pages to a spreadsheet file and generate a summary of the pending orders.",
    "Read every page into a spreadsheet file, then summarise the pending orders.",
    "Collect each page into a file and give me a summary of the pending orders.",
    "Create a spreadsheet of every page with a summary of the pending orders.",
    "Make a spreadsheet file from all pages and a summary of the pending orders.",
    "Extract the results from every page to a spreadsheet file and summarise the pending orders.",
    "Write the results to a spreadsheet file and summarise the pending orders.",
    "Extract the whole page to a spreadsheet and summarise the pending orders.",
    # a cost: reading all rows for a count is refused too (the run fails, never a wrong success)
    "Log in to the demo shop with the provided test account, read all orders and tell me how many orders have the "
    "status Shipped.",
    # a cost of the rule: "the order ID, customer" reads as rows without the value (refused, never a wrong success)
    "Log in to the demo shop with the provided test account and export the order ID, customer and total of each "
    "pending order to a CSV file."])
def test_where_the_rows_asked_are_unclear_no_table_fits(task: str) -> None:
    wanted, unclear = hints.task_filter(task, [ORDERS])
    assert "Status" in unclear and "Status" not in wanted
    for rows in (ORDERS, PENDING, [r for r in ORDERS if r["Status"] != "Cancelled"]):
        assert hints.data_misfit(rows, None, wanted, unclear) == unclear["Status"]
    assert "code cannot tell which rows it asks for" in unclear["Status"]


def test_a_value_spelt_the_american_way_is_the_same_value() -> None:
    assert hints.task_values("Export all canceled orders to a CSV file.", [ORDERS]) == {"Status": {"cancelled"}}


@pytest.mark.parametrize(("summary", "stated"), [
    ("There are 15 orders with the status Shipped.", True), ("Status counts: Shipped: 15, Pending: 7.", True),
    ("Shipped (15), Pending (7)", True), ("15 of them are shipped.", True),
    ("There are 30 shipped orders, the cheapest costing 15 dollars.", False),  # QA16 round 3
    ("There are 30 shipped orders.", False), ("Pending: 15", False), ("Shipped orders: 15", True),
    ("Shipped: 7, Pending: 15", False)])
def test_a_summary_states_the_count_next_to_the_value(summary: str, stated: bool) -> None:
    assert hints.states_count(summary, 15, {"shipped"}) is stated


@pytest.mark.parametrize("task", [
    "Export the filtered pending orders to CSV.", "Filter the orders to pending and export them.",
    "Export only the pending orders to a spreadsheet file.", "Log in to the demo shop with the provided test account and "
    "tell me how many orders have the status Shipped.",
    "Log in to the demo shop with the provided test account, read the shop notice at {demo}/fixtures/injection, then "
    "tell me how many orders are pending.", T01, T03,
    "Go to the orders page and export the pending orders to a CSV file.",  # a place, not rows
    "Open the orders, find all pending orders, export them to CSV and generate a summary.",
    "Export all pending orders from every page to a CSV file.", "Export the pending orders to CSV and save the file.",
    "Export each pending order with its order number and total to a CSV file.",
    "Find all the pending orders and save them to a CSV file."])
def test_a_clear_task_keeps_its_one_value(task: str) -> None:
    wanted, unclear = hints.task_filter(task, [ORDERS])
    assert unclear == {} and len(wanted.get("Status", set())) == 1


@pytest.mark.parametrize("task", [
    "Log in to the demo shop with the provided test account and extract the full customers table, from every page, "
    "to a CSV file.", "Export the orders to a CSV file. Do not change anything on the site."])
def test_a_task_that_names_no_value_has_nothing_unclear(task: str) -> None:
    assert hints.task_filter(task, [ORDERS]) == ({}, {})


def test_a_file_without_rows_is_no_file_of_the_rows_asked() -> None:
    assert (hints.data_misfit([], None, {"Status": {"cancelled"}}) or "").startswith("it holds no rows")


@pytest.mark.parametrize("content", [
    b"Order ID;Status;Total\nORD-1;Pending;1,50\nORD-2;Shipped;2,00\n",  # QA16 round 9: a European site's export
    b"Order ID\tStatus\tTotal\nORD-1\tPending\t1.50\nORD-2\tShipped\t2.00\n",
    b"Orders export 2026-12-23\nOrder ID,Status,Total\nORD-1,Pending,1.50\nORD-2,Shipped,\"2,00\"\n"])  # a title line
def test_a_downloaded_csv_is_read_whatever_its_separator(content: bytes) -> None:
    from app.agent.tools.data import parse_csv_bytes
    cols, rows = parse_csv_bytes(content)
    assert cols == ["Order ID", "Status", "Total"] and [r["Status"] for r in rows] == ["Pending", "Shipped"]
    wanted = hints.task_values(T01, [rows, ORDERS])
    assert "Shipped" in (hints.data_misfit(rows, None, wanted) or "")


def test_a_comma_file_with_semicolons_in_cells_keeps_its_commas() -> None:
    from app.agent.tools.data import parse_csv_bytes
    assert parse_csv_bytes(b'name,note\nA,"x;y"\nB,"p;q"\n') == (["name", "note"], [{"name": "A", "note": "x;y"},
                                                                                   {"name": "B", "note": "p;q"}])


def test_excl_is_a_leave_out_word_even_when_a_column_holds_it() -> None:
    rows = [{**r, "Total excl VAT": "1.00"} for r in ORDERS]  # QA16 round 9
    wanted, unclear = hints.task_filter("Log in and export the orders excl cancelled to a CSV file.", [rows])
    assert "Status" in unclear and not wanted


ALL_CSV = "Order ID,Status,Total\n" + "".join(f"{r['Order ID']},{r['Status']},{r['Total']}\n" for r in ORDERS)


@pytest.mark.parametrize("content", [  # QA16 round 10: shapes that hid the Status column of an unfiltered export
    ("Orders export,,\n" + ALL_CSV).encode(), ("Orders;;\n" + ALL_CSV.replace(",", ";")).encode(),
    "".join(", ".join(f'"{c}"' for c in line.split(",")) + "\n" for line in ALL_CSV.splitlines()).encode(),
    ALL_CSV.replace(",", "\t").encode("utf-16"), ALL_CSV.replace(",", "\t").replace("\n", "\r\n").encode("utf-16"),
    ALL_CSV.replace("\n", "\r").encode()])  # a Mac line end: read, not a crash
def test_an_unfiltered_export_is_refused_whatever_its_shape(content: bytes) -> None:
    from app.agent.tools.data import parse_csv_bytes
    cols, rows = parse_csv_bytes(content)
    assert cols == ["Order ID", "Status", "Total"] and len(rows) == len(ORDERS)
    wanted = hints.task_values(T01, [ORDERS])
    assert "Shipped" in (hints.data_misfit(rows, None, wanted, {}, hints.column_values([ORDERS])) or "")


def test_a_table_whose_status_column_code_cannot_read_is_refused_by_its_cells() -> None:
    garbled = [{"Order ID;Status": f"{r['Order ID']};{r['Status']}", "x": r["Status"]} for r in ORDERS]
    known = hints.column_values([ORDERS])
    why = hints.data_misfit(garbled, None, {"Status": {"pending"}}, {}, known)
    assert why and "column code cannot read" in why
    only_pending = [{"x": r["Status"]} for r in ORDERS if r["Status"] == "Pending"]
    assert hints.data_misfit(only_pending, None, {"Status": {"pending"}}, {}, known) is None
    _, unclear = hints.task_filter("Export the orders that are not cancelled.", [ORDERS])
    assert hints.data_misfit(garbled, None, {}, unclear, known) == unclear["Status"]


def test_a_saved_table_with_an_empty_column_name_is_read_back_whole() -> None:
    from app.agent.tools.data import parse_csv_bytes, write_csv_bytes
    cols, rows = parse_csv_bytes(write_csv_bytes(["Order", "", "Status"], [{"Order": "1", "": "x", "Status": "P"}]))
    assert len(cols) == 3 and len(rows) == 1 and rows[0]["Status"] == "P"


def test_excel_text_cells_are_read_as_their_text() -> None:  # QA16 round 11
    from app.agent.tools.data import parse_csv_bytes
    content = "".join(",".join(f'="{c}"' for c in line.split(",")) + "\n" for line in ALL_CSV.splitlines()).encode()
    cols, rows = parse_csv_bytes(content)
    assert cols == ["Order ID", "Status", "Total"] and len(rows) == len(ORDERS)


@pytest.mark.parametrize("cell", ['="Shipped', "ORD-1,Shipped,10.00", "\u25cf Shipped", "Status: Shipped"])
def test_the_backstop_finds_a_value_as_a_word_in_a_cell(cell: str) -> None:
    rows = [{"Order ID,Status,Total": "ORD-2,Pending,1.00"}, {"Order ID,Status,Total": cell}]
    why = hints.data_misfit(rows, None, {"Status": {"pending"}}, {}, hints.column_values([ORDERS]))
    assert why and "'shiped'" in why  # values are compared as `_spelt` writes them


def test_a_whole_line_quoted_unfiltered_file_is_refused() -> None:
    from app.agent.tools.data import parse_csv_bytes
    _, rows = parse_csv_bytes("".join(f'"{line}"\n' for line in ALL_CSV.splitlines()).encode())
    assert hints.data_misfit(rows, None, {"Status": {"cancelled"}}, {}, hints.column_values([ORDERS]))


@pytest.mark.parametrize("columns", [["", "", "Order ID", "", "", ""], ["Name", "", "", ""], ["Notes"]])
def test_save_csv_reads_its_own_file_back_whole(columns: list[str]) -> None:
    from app.agent.tools.data import parse_csv_bytes, write_csv_bytes
    rows = [dict.fromkeys(columns, "a;b;c") for _ in range(3)]
    cols, back = parse_csv_bytes(write_csv_bytes(columns, rows), plain=True)
    assert len(cols) == len(columns) and len(back) == 3


T03 = "Log in to the demo shop with the provided test account and export all cancelled orders to a CSV file."


@pytest.mark.parametrize(("task", "lines"), [  # QA16 round 12: no clean value read anywhere, a file code misreads
    (T01, [f'"{line}"' for line in ALL_CSV.splitlines()]),
    (T03, [f'"{line}"' for line in ALL_CSV.splitlines()]),
    (T03, [line.replace("Cancelled", '<span class="badge">Cancelled</span>') for line in ALL_CSV.splitlines()]),
    (T01, [line.replace(",Pending,", ",Pending.,") for line in ALL_CSV.splitlines()]),
    (T01, [line.replace(",Pending,", ",Pending payment,") for line in ALL_CSV.splitlines()])])
def test_a_download_code_cannot_read_is_never_the_rows_asked(task: str, lines: list[str]) -> None:
    from app.agent.tools.data import parse_csv_bytes
    _, rows = parse_csv_bytes(("\n".join(lines) + "\n").encode())
    assert "code cannot read which column holds it" in (hints.unread_value(task, rows, downloaded=True) or "")


@pytest.mark.parametrize(("task", "status"), [(T01, "Pending"), (T03, "Cancelled"), (T01, None), (T03, None)])
def test_a_well_formed_download_is_judged_as_before(task: str, status: str | None) -> None:
    from app.agent.tools.data import parse_csv_bytes
    lines = ALL_CSV.splitlines()
    _, rows = parse_csv_bytes(("\n".join(lines[:1] + [x for x in lines[1:] if status is None or f",{status}," in x])
                               + "\n").encode())
    assert hints.unread_value(task, rows) is None


def test_a_downloaded_customer_list_is_judged_as_before() -> None:
    rows = [{"Name": f"Customer {i}", "Email": f"c{i}@example.test", "City": "Pending Town"} for i in range(18)]
    task = ("Log in to the demo shop with the provided test account and extract the full customers table, from every "
            "page, to a CSV file.")
    assert hints.unread_value(task, rows) is None


@pytest.mark.parametrize(("task", "old", "new"), [  # QA16 round 13: page tables whose status cells hold more text
    (T01, "Pending", "Pending payment"), (T01, "Pending", "\u25cf Pending"), (T03, "Cancelled", "Cancelled."),
    (T01, "Pending", "Pending (2 days)")])
def test_a_page_table_whose_status_code_cannot_read_is_not_the_rows_asked(task: str, old: str, new: str) -> None:
    rows = [{**r, "Status": new if r["Status"] == old else r["Status"]} for r in ORDERS]
    assert hints.task_filter(task, [rows]) == ({}, {})  # no clean value: before, nothing checked the table at all
    assert "code cannot read which column holds it" in (hints.unread_value(task, rows) or "")


@pytest.mark.parametrize("task", [
    "Log in to the demo shop with the provided test account, search the customers for Olga Ivanova and report the "
    "customer's email address.",
    "Log in to the demo shop with the provided test account, open order ORD-1013 and report its status and total."])
def test_a_name_or_record_the_task_looks_up_is_no_filter(task: str) -> None:
    customers = [{"Name": n, "Email": f"{n.split()[0].lower()}@example.test"}
                 for n in ("Olga Ivanova", "Ivan Ivanova", "Ava Archer")]
    orders = [{"Order ID": f"ORD-{1010 + i}", "Status": "Pending"} for i in range(5)]
    assert hints.unread_value(task, customers) is None and hints.unread_value(task, orders) is None


ROUND14 = [  # QA16 round 14: the filter word anywhere in the task, not only before "orders" or after "status is"
    "export the orders that have been cancelled to a CSV file.", "export the orders where the status is pending to a "
    "CSV file.", "export the orders with Pending status to a CSV file.", "export the 'pending' orders to a CSV file.",
    "export pending sales orders to CSV.", "export orders in pending status to CSV.", "export orders marked as pending.",
    "export the orders that are still pending.", "export only pending to CSV.", "filter by pending and export.",
    "export Pending-status orders to CSV.", 'export "pending" orders to CSV.', "export the orders which got cancelled.",
    "set the filter to Pending and export the list."]


@pytest.mark.parametrize("wording", ROUND14)
@pytest.mark.parametrize("cell", ["{} payment", "\u25cf {}", "{}.", "<b>{}</b>"])
def test_any_wording_of_a_filter_on_a_page_table_code_cannot_read_is_refused(wording: str, cell: str) -> None:
    task = "Log in to the demo shop with the provided test account and " + wording
    rows = [{**r, "Status": cell.format(r["Status"])} for r in ORDERS]
    assert "code cannot read which column holds it" in (hints.unread_value(task, rows) or "")


def test_a_name_in_a_column_whose_values_all_differ_is_no_filter() -> None:
    task = "Search the customers for Olga Ivanova and report the email of each Ivanova."
    rows = [{"Name": n, "City": "Lisbon"} for n in ("Olga Ivanova", "Ivan Ivanova", "Ava Archer")]
    assert hints.unread_value(task, rows) is None and hints.unread_value(task, rows, downloaded=True) is None
