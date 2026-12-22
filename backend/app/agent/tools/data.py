"""Data tools: extract_table, save_csv, click_and_download, summarise_data (spec 9.4, 9.9)."""

from __future__ import annotations

import asyncio
import csv
import io
import re
from collections import Counter
from typing import Any

from app.agent.observer import Observation
from app.agent.tools.base import Check, Tool, ToolContext, ToolResult, resolve_element
from app.agent.tools.interaction import _classify_playwright_error, _settle
from app.errors import ToolError
from app.redaction import redact, redact_file_name

MAX_PAGES = 50
MAX_ROWS = 5000
FORMULA_PREFIXES = ("=", "+", "-", "@")

_TABLE_JS = """
(t) => {
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const head = t.querySelector('thead tr') || t.querySelector('tr');
  const columns = head ? Array.from(head.querySelectorAll('th,td')).map(c => clean(c.innerText)) : [];
  let rows = Array.from(t.querySelectorAll('tbody tr'));
  if (!rows.length) rows = Array.from(t.querySelectorAll('tr')).slice(1);
  const data = rows.map(r => Array.from(r.querySelectorAll('td,th')).map(c => clean(c.innerText)))
                   .filter(cells => cells.length === columns.length);
  return {columns, rows: data, name: clean(t.getAttribute('aria-label') || '')};
}
"""

# Finds an enabled "next page" control. Deterministic: rel=next, or a link/button named "next".
_NEXT_JS = """
() => {
  // Only real controls (never containers such as <nav aria-label="Pagination">); rel=next wins.
  const controls = 'a, button, [role="link"], [role="button"]';
  const byRel = Array.from(document.querySelectorAll('[rel~="next"]')).filter(el => el.matches(controls));
  const byName = Array.from(document.querySelectorAll(controls)).filter(el => {
    const name = (el.getAttribute('aria-label') || el.innerText || '').trim().toLowerCase();
    // Exact names only: "Next, place order" must never be clicked by pagination (QA finding, Phase 3).
    return /^(next|next page|next ›|next »|›|»|>)$/.test(name.replace(/\\s+/g, ' '));
  });
  for (const el of [...byRel, ...byName]) {
    const disabled = el.getAttribute('aria-disabled') === 'true' || el.disabled ||
                     (el.tagName === 'A' && !el.getAttribute('href'));
    if (disabled) return null;
    el.setAttribute('data-ap-next', '1');
    return true;
  }
  return null;
}
"""


def _unknown_ref(ctx: ToolContext, ref: str) -> str:
    """Models invent names when nothing is stored: say what there is, and what to do without it."""
    names = ctx.services.data_names()
    if names:
        return f"Unknown data_ref {ref}. Stored datasets: {', '.join(names)}."
    return (f"Unknown data_ref {ref}: no dataset is stored. If the page shows what the step asks for, call "
            "step_done and state it in evidence. Otherwise call extract_table first and use the data_ref it returns.")


class ExtractTable(Tool):
    name = "extract_table"
    max_seconds = None  # it may read many pages
    description = ("Extract the rows of a table on the page into a stored dataset. Set all_pages=true to "
                   "follow the table's 'next page' control automatically and collect every page.")
    parameters = {
        "type": "object", "additionalProperties": False, "required": ["element_id"],
        "properties": {"element_id": {"type": "string", "pattern": "^e[0-9]+$"},
                       "all_pages": {"type": "boolean", "default": False}},
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        loc = await resolve_element(ctx, args["element_id"])
        table_name = (ctx.before.element(args["element_id"]) or {}).get("name", "")
        try:
            first = await loc.evaluate(_TABLE_JS)
        except Exception as exc:
            raise _classify_playwright_error(exc) from exc
        columns: list[str] = first["columns"]
        rows: list[list[str]] = list(first["rows"])
        per_page = [len(first["rows"])]
        truncated = False
        if args.get("all_pages"):
            page = ctx.session.page
            for _ in range(MAX_PAGES - 1):
                if len(rows) >= MAX_ROWS:
                    truncated = True
                    break
                has_next = await page.evaluate(_NEXT_JS)
                if not has_next:
                    break
                await page.locator("[data-ap-next='1']").first.click()
                await _settle(ctx)
                tbl = page.locator(f'table[aria-label="{table_name}"]') if table_name else page.locator("table")
                if await tbl.count() == 0:
                    raise ToolError("ELEMENT_NOT_FOUND", "Table disappeared while paging.")
                data = await tbl.first.evaluate(_TABLE_JS)
                if data["columns"] != columns:
                    raise ToolError("VERIFICATION_FAILED", "Table columns changed between pages.")
                rows.extend(data["rows"])
                per_page.append(len(data["rows"]))
            else:
                truncated = True
        more = False
        if not args.get("all_pages"):  # so that the model knows it has one page only (D47)
            more = bool(await ctx.session.page.evaluate(_NEXT_JS))
            await ctx.session.page.evaluate(
                "() => document.querySelectorAll('[data-ap-next]').forEach(e => e.removeAttribute('data-ap-next'))")
        rows = rows[:MAX_ROWS]
        records = [dict(zip(columns, r, strict=True)) for r in rows]
        # Rows like "No orders match this filter." (single cell spanning) were filtered in JS.
        ref = ctx.services.store_data(records, columns, source=ctx.session.page.url)
        return ToolResult(
            data={"data_ref": ref, "columns": columns, "row_count": len(records), "pages": len(per_page),
                  "first_rows": records[:5], "truncated": truncated, **({"more_pages": True} if more else {})},
            url_changed=ctx.session.page.url != ctx.before.url,
            internal={"row_count": len(records), "page_row_counts": per_page,
                      "first_page_table_rows": (ctx.before.element(args["element_id"]) or {}).get("rows")},
        )

    def default_checks(self, before: Observation, after: Observation, args: dict[str, Any],
                       result: ToolResult) -> list[Check]:
        n = int(result.internal.get("row_count", 0))
        pages = result.internal.get("page_row_counts", [])
        expected_first = result.internal.get("first_page_table_rows")
        consistent = sum(pages) == n and (expected_first is None or not pages or pages[0] == expected_first)
        return [Check("rows_extracted", n > 0, f"{n} rows"),
                Check("row_count_matches_table", consistent, f"pages={pages}")]


def sanitise_filename(name: str, default: str = "data.csv") -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "_", (name or "").strip()).strip("._") or default
    base = base.rsplit("/", 1)[-1][:80]
    if not base.lower().endswith(".csv"):
        base = base.rsplit(".", 1)[0] + ".csv" if "." in base else base + ".csv"
    return base


def _safe_cell(value: str) -> str:
    return "'" + value if value.startswith(FORMULA_PREFIXES) else value


def write_csv_bytes(columns: list[str], rows: list[dict[str, str]]) -> bytes:
    """UTF-8 with BOM, RFC 4180 quoting, formula-injection protection (spec 9.9)."""
    buf = io.StringIO(newline="")
    w = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    w.writerow([_safe_cell(c) for c in columns])
    for r in rows:
        w.writerow([_safe_cell(str(r.get(c, ""))) for c in columns])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def parse_csv_bytes(content: bytes, plain: bool = False) -> tuple[list[str], list[dict[str, str]]]:
    """Rows of a CSV file. The separator is the one of , ; tab | that gives the most rows of one width above one
    (a European site exports "Order ID;Status;Total", QA16 round 9: read with commas it was one column, and no check
    could see its Status); lines before the first row of that width (a title) are not the header. `plain`: a file this
    code wrote (comma, first row the header), read back as it was written."""
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):  # a UTF-16 report export (QA16 round 10)
        text = content.decode("utf-16", errors="replace")
    elif b"\x00" in content[:400]:
        text = content.decode("utf-16-le" if content[1:2] == b"\x00" else "utf-16-be", errors="replace")
    else:
        text = content.decode("utf-8-sig", errors="replace")
    best: tuple[int, int, list[list[str]]] | None = None
    for sep in (",",) if plain else (",", ";", "\t", "|"):
        try:  # newline="": a Mac "\r" line end is a line end, not an error that ends the run
            parsed = [[r_cell if plain else _cell(r_cell) for r_cell in r]
                      for r in csv.reader(io.StringIO(text, newline=""), delimiter=sep, skipinitialspace=True)
                      if any(cell.strip() for cell in r)]
        except csv.Error:
            continue
        widths = Counter(len(r) for r in parsed if len(r) > 1)
        width, n = widths.most_common(1)[0] if widths else (1, 0)  # one column never beats a table
        if best is None or n > best[0]:
            best = (n, width, parsed)
    if best is None or not best[2]:
        return [], []
    _, width, rows = best
    # The header is the first row of that width that is not a title: a title padded to the table's width ("Orders
    # export,,", QA16 round 10) has fewer than half its cells filled in; a header with an empty name stays the header.
    start = 0 if plain else next(
        (i for i, r in enumerate(rows) if len(r) == width and 2 * sum(1 for c in r if c) >= width), 0)
    cols: list[str] = []
    for i, name in enumerate(rows[start]):  # an empty or repeated name must not swallow a column's cells
        cols.append(name if name and name not in cols else f"{name or 'column'} {i + 1}")
    return cols, [dict(zip(cols, r, strict=False)) for r in rows[start + 1:]]


def _cell(text: str) -> str:
    """A cell without the spaces and quotes around it, nor Excel's text wrapper ('="ORD-1001"', QA16 round 11)."""
    text = text.strip()
    if text.startswith('="') and text.endswith('"'):
        text = text[2:-1]
    return text.strip('"').strip()


class SaveCsv(Tool):
    name = "save_csv"
    description = "Save a stored dataset (data_ref from extract_table) as a CSV file artifact."
    touches_page = False
    parameters = {
        "type": "object", "additionalProperties": False, "required": ["data_ref", "filename"],
        "properties": {"data_ref": {"type": "string", "pattern": "^d[0-9]+$"},
                       "filename": {"type": "string", "minLength": 1, "maxLength": 100}},
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        try:
            columns, rows = ctx.services.load_data(args["data_ref"])
        except KeyError as exc:
            raise ToolError("INVALID_TOOL_CALL", _unknown_ref(ctx, args["data_ref"])) from exc
        filename = sanitise_filename(args["filename"])
        content = write_csv_bytes(columns, rows)
        artifact_id = ctx.services.save_artifact(kind="CSV", name=filename, content=content, mime_type="text/csv",
                                                 meta={"rows": len(rows), "columns": columns,
                                                       "data_ref": args["data_ref"]})
        reread_cols, reread_rows = parse_csv_bytes(content, plain=True)
        return ToolResult(data={"artifact_id": artifact_id, "filename": filename, "rows": len(rows)},
                          artifact_ids=[artifact_id],
                          internal={"rows": len(rows), "reread_rows": len(reread_rows),
                                    "reread_ok": len(reread_cols) == len(columns)})

    def default_checks(self, before: Observation, after: Observation, args: dict[str, Any],
                       result: ToolResult) -> list[Check]:
        return [
            Check("file_exists", bool(result.artifact_ids)),
            Check("row_count_matches_data", result.internal.get("rows") == result.internal.get("reread_rows"),
                  f"{result.internal.get('reread_rows')} rows re-read"),
            Check("valid_csv_reread", bool(result.internal.get("reread_ok"))),
        ]


_HTML_START = re.compile(rb"^\s*(<!doctype html|<html)", re.IGNORECASE)
_TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _html_page_title(content: bytes) -> str | None:
    """If a 'download' is really an HTML page (login redirect, error page), return its title."""
    head = content[:4096].lstrip(b"\xef\xbb\xbf")
    if not _HTML_START.match(head):
        return None
    m = _TITLE.search(head)
    title = m.group(1).decode("utf-8", "replace") if m else "untitled"
    return " ".join(title.split())[:80] or "untitled"


class ClickAndDownload(Tool):
    name = "click_and_download"
    max_seconds = None  # a large file may take long; the wait for its start has its own limit
    description = ("Click a link/button that downloads a file (e.g. 'Export CSV') and store the file. "
                   "CSV downloads are also parsed into a dataset (data_ref).")
    parameters = {
        "type": "object", "additionalProperties": False, "required": ["element_id"],
        "properties": {"element_id": {"type": "string", "pattern": "^e[0-9]+$"}},
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        loc = await resolve_element(ctx, args["element_id"])
        page = ctx.session.page
        timeout = int(ctx.services.setting("action_timeout_ms"))
        try:
            async with page.expect_download(timeout=timeout) as dl_info:
                await loc.click()
            download = await dl_info.value
        except Exception as exc:
            if "Timeout" in type(exc).__name__ or "Timeout" in str(exc):
                raise ToolError("TIMEOUT", "No download started (or it did not finish) in time.") from exc
            raise _classify_playwright_error(exc) from exc
        failure = await download.failure()
        if failure:
            raise ToolError("DOWNLOAD_FAILED", f"Download failed: {failure}")
        raw_name = redact(download.suggested_filename or "download.bin", passwords_only=True)
        raw_name = redact_file_name(raw_name)  # Chromium has already replaced characters such as * and :
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name)[:100] or "download.bin"
        target = ctx.session.downloads_dir / safe
        await asyncio.wait_for(download.save_as(str(target)), timeout=timeout / 1000)
        content = target.read_bytes()
        page_title = _html_page_title(content)
        if page_title is not None:
            target.unlink(missing_ok=True)
            raise ToolError("DOWNLOAD_FAILED", "The download is a web page, not a file. "
                                               "The site may have signed you out or shown an error: reload the "
                                               "page to see what it shows.")
        is_csv = safe.lower().endswith(".csv")
        meta: dict[str, Any] = {"suggested_filename": raw_name}
        data: dict[str, Any] = {"filename": safe, "size_bytes": len(content)}
        # A table sent as .txt or .tsv ("Export CSV" served as orders.txt, QA16 round 13) is judged like a CSV file.
        cols, rows = parse_csv_bytes(content) if is_csv or safe.lower().endswith((".txt", ".tsv")) else ([], [])
        if not is_csv and len(cols) < 2:
            cols, rows = [], []
        if is_csv:
            meta.update({"rows": len(rows), "columns": cols})
        if cols:
            meta.update({"rows": len(rows), "columns": cols})
            if cols:
                ref = ctx.services.store_data(rows, cols, source=f"download:{safe}")
                data.update({"data_ref": ref, "rows": len(rows), "columns": cols, "first_rows": rows[:5]})
                meta["data_ref"] = ref
        artifact_id = ctx.services.save_artifact(kind="CSV" if is_csv else "DOWNLOAD", name=safe, path=target,
                                                 mime_type="text/csv" if is_csv else "application/octet-stream",
                                                 meta=meta)
        data["artifact_id"] = artifact_id
        return ToolResult(data=data, artifact_ids=[artifact_id], download=True,
                          internal={"size": len(content), "in_run_dir": target.is_relative_to(ctx.session.run_dir)})

    def default_checks(self, before: Observation, after: Observation, args: dict[str, Any],
                       result: ToolResult) -> list[Check]:
        size = int(result.internal.get("size", 0))
        return [Check("download_completed", result.download),
                Check("size_positive", size > 0, f"{size} bytes"),
                Check("stored_in_run_folder", bool(result.internal.get("in_run_dir")))]


class SummariseData(Tool):
    name = "summarise_data"
    description = ("Write a short summary of a stored dataset. Counts and totals are computed by code; "
                   "use this instead of calculating numbers yourself.")
    touches_page = False
    parameters = {
        "type": "object", "additionalProperties": False, "required": ["data_ref"],
        "properties": {"data_ref": {"type": "string", "pattern": "^d[0-9]+$"},
                       "focus": {"type": "string", "maxLength": 200}},
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
        try:
            out = await ctx.services.summarise(args["data_ref"], args.get("focus"))
        except KeyError as exc:
            raise ToolError("INVALID_TOOL_CALL", _unknown_ref(ctx, args["data_ref"])) from exc
        return ToolResult(data={"summary": out["summary"], "computed_facts": out["facts_brief"]},
                          internal={"numbers_ok": out["numbers_ok"], "method": out["method"]})

    def default_checks(self, before: Observation, after: Observation, args: dict[str, Any],
                       result: ToolResult) -> list[Check]:
        return [Check("numbers_match_computed_facts", bool(result.internal.get("numbers_ok")),
                      f"summary method: {result.internal.get('method')}")]
