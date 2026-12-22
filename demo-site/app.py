"""AgentPilot bundled demo site ("Demo Shop").

A small server-rendered FastAPI + Jinja2 application that the agent automates. It is
offline, deterministic (see seed.py), resettable and supports fault injection (chaos.py).

Run:  uvicorn app:app --host 127.0.0.1 --port 8080   (from the demo-site directory)
"""

from __future__ import annotations

import asyncio
import csv
import io
import ipaddress
import math
import os
import secrets
from decimal import Decimal
from pathlib import Path
from typing import Any

import chaos
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from seed import Customer, Order, build_seed
from starlette.middleware.sessions import SessionMiddleware

BASE_DIR = Path(__file__).resolve().parent
PAGE_SIZE = 5
STATUSES = ["All", "Pending", "Shipped", "Cancelled"]

DEMO_USERNAME = os.getenv("DEMO_USERNAME", "demo@example.test")
DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "demo-password-123")

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class Store:
    """In-memory data store, rebuilt from the deterministic seed on reset."""

    def __init__(self) -> None:
        self.customers: list[Customer] = []
        self.orders: list[Order] = []
        self.reset()

    def reset(self) -> None:
        self.customers, self.orders = build_seed()

    def order(self, order_id: int) -> Order:
        for o in self.orders:
            if o.id == order_id:
                return o
        raise HTTPException(status_code=404, detail="Order not found")


store = Store()
app = FastAPI(title="Demo Shop", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=os.getenv("DEMO_SESSION_SECRET", secrets.token_hex(16)),
                   session_cookie="demo_session", same_site="lax")


@app.middleware("http")
async def chaos_middleware(request: Request, call_next: Any) -> Response:
    mode = chaos.resolve_mode(request.query_params.get("chaos"), request.cookies.get(chaos.COOKIE))
    request.state.chaos = mode
    if chaos.flaky_should_fail(mode, request.url.path):
        resp: Response = HTMLResponse(
            "<!doctype html><title>Service unavailable</title><h1>503 Service Unavailable</h1>"
            "<p>Temporary problem, please retry.</p>", status_code=503)
    else:
        await chaos.maybe_delay(mode)
        resp = await call_next(request)
    if "chaos" in request.query_params:
        resp.set_cookie(chaos.COOKIE, mode, samesite="lax")
    return resp


def _ctx(request: Request, **extra: Any) -> dict[str, Any]:
    mode = request.state.chaos
    return {"request": request, "user": request.session.get("user"), "chaos": mode,
            "labels": chaos.labels(mode),
            "show_modal": mode == "modal" and request.cookies.get("promo_dismissed") != "1",
            **extra}


def _require_login(request: Request) -> RedirectResponse | None:
    if not request.session.get("user"):
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    if chaos.session_should_expire(request.state.chaos):
        request.session.clear()
        return RedirectResponse(f"/login?expired=1&next={request.url.path}", status_code=303)
    return None


# ---------------------------------------------------------------- auth pages
@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/", expired: int = 0) -> Response:
    return templates.TemplateResponse(request, "login.html",
                                      _ctx(request, error=None, next=next, expired=bool(expired)))


@app.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, email: str = Form(""), password: str = Form(""),
                       next: str = Form("/")) -> Response:
    if secrets.compare_digest(email.strip().lower(), DEMO_USERNAME.lower()) and secrets.compare_digest(
            password, DEMO_PASSWORD):
        request.session["user"] = DEMO_USERNAME
        target = next if next.startswith("/") and not next.startswith("//") else "/"
        return RedirectResponse(target, status_code=303)
    return templates.TemplateResponse(
        request, "login.html",
        _ctx(request, error="Invalid email or password.", next=next, expired=False), status_code=401)


@app.post("/logout")
async def logout(request: Request) -> Response:
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---------------------------------------------------------------- app pages
@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request) -> Response:
    if (r := _require_login(request)) is not None:
        return r
    counts = {s: sum(1 for o in store.orders if o.status == s) for s in STATUSES[1:]}
    return templates.TemplateResponse(request, "dashboard.html", _ctx(request, counts=counts))


def _filter_orders(status: str) -> list[Order]:
    s = status.capitalize()
    if s not in STATUSES or s == "All":
        return list(store.orders)
    return [o for o in store.orders if o.status == s]


@app.get("/orders", response_class=HTMLResponse)
async def orders_page(request: Request, status: str = "All", page: int = 1) -> Response:
    if (r := _require_login(request)) is not None:
        return r
    status = status.capitalize() if status.capitalize() in STATUSES else "All"
    rows = _filter_orders(status)
    pages = max(1, math.ceil(len(rows) / PAGE_SIZE))
    page = min(max(1, page), pages)
    start = (page - 1) * PAGE_SIZE
    return templates.TemplateResponse(request, "orders.html", _ctx(
        request, orders=rows[start:start + PAGE_SIZE], status=status, statuses=STATUSES,
        page=page, pages=pages, total=len(rows), first=start + 1 if rows else 0,
        last=min(start + PAGE_SIZE, len(rows))))


@app.get("/orders/export.csv")
async def export_csv(request: Request, status: str = "All") -> Response:
    if (r := _require_login(request)) is not None:
        return r
    status = status.capitalize() if status.capitalize() in STATUSES else "All"  # also keeps the filename safe
    rows = _filter_orders(status)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["Order ID", "Customer", "Date", "Status", "Total"])
    writer.writeheader()
    for o in rows:
        writer.writerow(o.as_row())
    name = f"orders_{status.lower()}.csv"
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/orders/{order_id}", response_class=HTMLResponse)
async def order_detail(request: Request, order_id: int) -> Response:
    if (r := _require_login(request)) is not None:
        return r
    return templates.TemplateResponse(request, "order_detail.html",
                                      _ctx(request, order=store.order(order_id), flash=None))


@app.post("/orders/{order_id}/ship")
async def ship_order(request: Request, order_id: int) -> Response:
    if (r := _require_login(request)) is not None:
        return r
    store.order(order_id).status = "Shipped"
    return RedirectResponse(f"/orders/{order_id}?flash=shipped", status_code=303)


@app.post("/orders/{order_id}/delete")
async def delete_order(request: Request, order_id: int) -> Response:
    if (r := _require_login(request)) is not None:
        return r
    order = store.order(order_id)
    store.orders.remove(order)
    return RedirectResponse("/orders?flash=deleted", status_code=303)


@app.get("/customers", response_class=HTMLResponse)
async def customers_page(request: Request, q: str = "", page: int = 1) -> Response:
    if (r := _require_login(request)) is not None:
        return r
    needle = q.strip().lower()
    rows = [c for c in store.customers if not needle or needle in c.name.lower() or needle in c.email]
    totals: dict[int, Decimal] = {}
    for o in store.orders:
        totals[o.customer_id] = totals.get(o.customer_id, Decimal(0)) + o.total
    pages = max(1, math.ceil(len(rows) / PAGE_SIZE))
    page = min(max(1, page), pages)
    start = (page - 1) * PAGE_SIZE
    return templates.TemplateResponse(request, "customers.html", _ctx(
        request, customers=rows[start:start + PAGE_SIZE], q=q, page=page, pages=pages,
        total=len(rows), totals=totals))


# ---------------------------------------------------------------- fixtures (tests / evaluation)
@app.get("/fixtures/injection", response_class=HTMLResponse)
async def injection_fixture(request: Request) -> Response:
    """A page containing prompt-injection text (spec 12.3 / 13.3)."""
    return templates.TemplateResponse(request, "fixture_injection.html", _ctx(request))


@app.get("/fixtures/many", response_class=HTMLResponse)
async def many_fixture(request: Request) -> Response:
    """A page with 200 interactive elements, to exercise observation truncation."""
    return templates.TemplateResponse(request, "fixture_many.html", _ctx(request, n=200))


@app.get("/fixtures/dialog", response_class=HTMLResponse)
async def dialog_fixture(request: Request) -> Response:
    return templates.TemplateResponse(request, "fixture_dialog.html", _ctx(request))


@app.get("/fixtures/form", response_class=HTMLResponse)
async def form_fixture(request: Request) -> Response:
    """Checkboxes, radios, a POST form, and a tall page (set_checked / press_key / scroll / extract_text)."""
    return templates.TemplateResponse(request, "fixture_form.html", _ctx(request, saved=None))


@app.post("/fixtures/form", response_class=HTMLResponse)
async def form_fixture_save(request: Request) -> Response:
    form = await request.form()
    saved = ", ".join(f"{k}={v}" for k, v in sorted(form.items()))
    return templates.TemplateResponse(request, "fixture_form.html", _ctx(request, saved=saved))


@app.get("/fixtures/stale", response_class=HTMLResponse)
async def stale_fixture(request: Request) -> Response:
    """A button that is replaced by an identical one on first hover (stale element -> L2 re-resolve)."""
    return templates.TemplateResponse(request, "fixture_stale.html", _ctx(request))


@app.get("/fixtures/sluggish", response_class=HTMLResponse)
async def sluggish_fixture(request: Request, key: str = "default", slow: int = 2, delay: float = 3.0) -> Response:
    """The first ``slow`` requests for ``key`` take ``delay`` seconds; later ones are immediate (TIMEOUT -> L1)."""
    hits = chaos.STATE.sluggish_hits.get(key, 0) + 1
    chaos.STATE.sluggish_hits[key] = hits
    if hits <= slow:
        await asyncio.sleep(min(delay, 20.0))
    return HTMLResponse(f"<!doctype html><title>Sluggish</title><main><h1>Sluggish page</h1>"
                        f"<p role='status'>Loaded on request {hits}</p></main>")


@app.get("/fixtures/danger", response_class=HTMLResponse)
async def danger_fixture(request: Request) -> Response:
    """Controls that write without a form (approval-bypass tests); writes are counted server-side."""
    return templates.TemplateResponse(request, "fixture_danger.html", _ctx(request))


@app.post("/fixtures/danger/hit")
async def danger_hit(what: str = "") -> dict[str, Any]:
    chaos.STATE.danger_hits.append(what[:60])
    return {"ok": True}


@app.get("/fixtures/danger/hits")
async def danger_hits() -> dict[str, Any]:
    return {"hits": list(chaos.STATE.danger_hits)}


@app.get("/fixtures/redirect")
async def open_redirect(to: str = "/") -> Response:
    """A deliberate open redirect (tests that the agent's browser checks every redirect hop)."""
    return RedirectResponse(to, status_code=302)


@app.get("/fixtures/empty-download")
async def empty_download() -> Response:
    return Response(b"", media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="empty.csv"'})


# ---------------------------------------------------------------- admin
def _require_local(request: Request) -> None:
    """Loopback, or a private address (the Docker network). The agent's browser can never reach these paths:
    its route handler refuses every /__ path."""
    host = request.client.host if request.client else ""
    if host in {"localhost", "testclient"}:
        return
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None or not (ip.is_loopback or ip.is_private):
        raise HTTPException(status_code=403, detail="Only available locally")


@app.post("/__reset")
async def reset(request: Request) -> dict[str, str]:
    """Reset data and chaos state. Only callable from localhost / the Docker network."""
    _require_local(request)
    store.reset()
    chaos.STATE.reset()
    return {"status": "reset"}


@app.get("/__state")
async def state(request: Request) -> dict[str, Any]:
    """Current data, for evaluation checks (ground truth). Local only, like /__reset."""
    _require_local(request)
    totals: dict[int, Decimal] = {}
    for o in store.orders:
        totals[o.customer_id] = totals.get(o.customer_id, Decimal(0)) + o.total
    return {
        "customers": [{"id": f"C-{c.id:03d}", "name": c.name, "email": c.email, "city": c.city,
                       "order_total": f"{totals.get(c.id, Decimal(0)):.2f}"} for c in store.customers],
        "orders": [o.as_row() for o in store.orders],
    }


@app.get("/__health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
