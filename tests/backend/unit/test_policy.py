"""Policy gate: every rule positive and negative, allow-list matching, limits (spec 9.6, 13.1)."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent import policy
from app.agent.observer import Observation
from app.agent.validator import NormalisedCall
from app.services.settings import DEFAULTS

DEMO = "localhost:8080"


def obs(elements: list[dict[str, Any]] | None = None, url: str = "http://localhost:8080/login",
        dialog: dict[str, Any] | None = None, focused: str | None = None) -> Observation:
    return Observation(url=url, title="t", load_state="idle", elements=elements or [], dialog=dialog,
                       focused=focused)


def ctx(**kw: Any) -> policy.PolicyContext:
    base: dict[str, Any] = {"allowed_patterns": [DEMO, "*.example.test"], "start_host": DEMO, "visited_hosts": set(),
                                "demo_host": DEMO, "credential_hosts": {"demo": DEMO},
                                "keywords": list(DEFAULTS["sensitive_keywords"]),
                                "rules": dict(DEFAULTS["sensitive_rules"])}
    base.update(kw)
    return policy.PolicyContext(**base)


def call(tool: str, flagged: bool = False, **args: Any) -> NormalisedCall:
    return NormalisedCall(tool, args, None, flagged)


LOGIN_FORM = {"method": "post", "search": False, "has_password": True, "login": True, "data_fields": 2,
              "key": "login-form"}
DATA_FORM = {"method": "post", "search": False, "has_password": False, "data_fields": 1}
SEARCH_FORM = {"method": "get", "search": True, "has_password": False, "data_fields": 0}


# ------------------------------------------------------------------ allow-list
@pytest.mark.parametrize(("netloc", "pattern", "ok"), [
    ("localhost:8080", "localhost:8080", True),
    ("localhost:8081", "localhost:8080", False),
    ("a.example.test", "*.example.test", True),
    ("example.test", "*.example.test", False),
    ("evil-example.test", "*.example.test", False),
    ("example.com", "example.com", True),
    ("example.com:443", "example.com", True),
    ("example.com:8443", "example.com", False),
    ("EXAMPLE.com", "example.com", True),
])
def test_host_matches(netloc: str, pattern: str, ok: bool) -> None:
    assert policy.host_matches(netloc, pattern) is ok


def test_wildcard_never_reaches_private_addresses() -> None:
    assert policy.is_host_allowed("127.0.0.1", ["*.0.0.1"]) is False
    assert policy.is_host_allowed("127.0.0.1:8080", ["127.0.0.1:8080"]) is True


@pytest.mark.parametrize("bad", ["*", "", "http://x.com", "a b", "*.*.com", "x.com/path"])
def test_invalid_patterns_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        policy.validate_host_pattern(bad)


def test_valid_patterns_normalised() -> None:
    assert policy.validate_host_pattern(" Example.COM:8080 ") == "example.com:8080"
    assert policy.validate_host_pattern("*.example.test") == "*.example.test"


@pytest.mark.parametrize(("url", "code"), [
    ("http://localhost:8080/orders", None),
    ("https://evil.com/", "DOMAIN_NOT_ALLOWED"),
    ("javascript:alert(1)", "URL_SCHEME_BLOCKED"),
    ("file:///etc/passwd", "URL_SCHEME_BLOCKED"),
    ("data:text/html,hi", "URL_SCHEME_BLOCKED"),
    ("chrome://settings", "URL_SCHEME_BLOCKED"),
    ("/relative", "INVALID_URL"),
    ("ftp://localhost:8080/", "INVALID_URL"),
])
def test_check_url(url: str, code: str | None) -> None:
    res = policy.check_url(url, [DEMO])
    assert (res[0] if res else None) == code


# ------------------------------------------------------------------ navigation rules
def test_navigate_off_list_blocked_and_not_approvable() -> None:
    d = policy.evaluate(call("navigate", url="https://evil.com"), obs(), ctx())
    assert d.blocked and d.code == "DOMAIN_NOT_ALLOWED" and not d.sensitive


def test_first_visit_new_host_is_sensitive_then_not() -> None:
    d = policy.evaluate(call("navigate", url="https://shop.example.test/"), obs(), ctx())
    assert not d.blocked and d.reasons == ["FIRST_VISIT_NEW_HOST"]
    d2 = policy.evaluate(call("navigate", url="https://shop.example.test/"), obs(),
                         ctx(visited_hosts={"shop.example.test"}))
    assert not d2.sensitive


def test_navigate_on_start_host_not_sensitive() -> None:
    assert not policy.evaluate(call("navigate", url="http://localhost:8080/orders"), obs(), ctx()).sensitive


# ------------------------------------------------------------------ credentials
def test_credential_placeholder_requires_approval() -> None:
    o = obs([{"id": "e1", "role": "textbox", "name": "Email", "type": "email"}])
    d = policy.evaluate(call("type_text", element_id="e1", text="{{cred:demo.username}}"), o, ctx())
    assert d.reasons == ["CREDENTIAL_ENTRY"] and d.credential_names == ["demo"]


def test_credential_approved_once_per_run() -> None:
    o = obs([{"id": "e2", "role": "textbox", "name": "Password", "type": "password"}])
    c = call("type_text", element_id="e2", text="{{cred:demo.password}}")
    assert not policy.evaluate(c, o, ctx(approved_credentials={"demo"})).sensitive
    assert policy.evaluate(c, o, ctx(approved_credentials={"demo"}, approve_credentials_once=False)).sensitive


def test_literal_text_into_password_field_is_sensitive() -> None:
    o = obs([{"id": "e2", "role": "textbox", "name": "Password", "type": "password"}])
    d = policy.evaluate(call("type_text", element_id="e2", text="guess123"), o, ctx())
    assert d.reasons == ["CREDENTIAL_ENTRY"]


def test_plain_text_not_sensitive() -> None:
    o = obs([{"id": "e3", "role": "searchbox", "name": "Search", "type": "search", "_form": SEARCH_FORM}])
    assert not policy.evaluate(call("type_text", element_id="e3", text="Ava"), o, ctx()).sensitive


def test_credential_on_other_host_blocked() -> None:
    o = obs([{"id": "e1", "role": "textbox", "name": "Email"}], url="https://shop.example.test/login")
    d = policy.evaluate(call("type_text", element_id="e1", text="{{cred:demo.username}}"), o, ctx())
    assert d.blocked and d.code == "CREDENTIAL_HOST_MISMATCH"


def test_unknown_credential_blocked() -> None:
    o = obs([{"id": "e1", "role": "textbox", "name": "Email"}])
    d = policy.evaluate(call("type_text", element_id="e1", text="{{cred:other.password}}"), o, ctx())
    assert d.blocked and d.code == "UNKNOWN_CREDENTIAL"


# ------------------------------------------------------------------ clicks
@pytest.mark.parametrize(("name", "sensitive"), [
    ("Delete order", True), ("Place order", True), ("Pay now", True), ("Unsubscribe", True),
    ("Sign document", True), ("Export CSV", False), ("Orders", False), ("Sign in", False),
    ("Sign out", False),
    # Phase 3 QA: keywords of 5+ letters now match word forms ("Deleting"), so this fails closed.
    ("Deleted items", True), ("Next page", False),
])
def test_destructive_keyword(name: str, sensitive: bool) -> None:
    o = obs([{"id": "e1", "role": "button", "name": name}])
    d = policy.evaluate(call("click", element_id="e1"), o, ctx())
    assert ("DESTRUCTIVE_KEYWORD" in d.reasons) is sensitive


def test_form_submit_rules() -> None:
    data = obs([{"id": "e1", "role": "button", "name": "Mark as shipped", "_submit": True, "_form": DATA_FORM}])
    assert policy.evaluate(call("click", element_id="e1"), data, ctx()).reasons == ["FORM_SUBMIT"]
    login = obs([{"id": "e1", "role": "button", "name": "Continue", "_submit": True, "_form": LOGIN_FORM}])
    # a sign-in submit is exempt only for the form a person approved credential entry into (D36)
    assert policy.evaluate(call("click", element_id="e1"), login, ctx()).reasons == ["FORM_SUBMIT"]
    assert policy.evaluate(call("click", element_id="e1"), login, ctx(approved_login_form="other")).sensitive
    assert not policy.evaluate(call("click", element_id="e1"), login, ctx(approved_login_form="login-form")).sensitive
    search = obs([{"id": "e1", "role": "button", "name": "Apply filter", "_submit": True, "_form": SEARCH_FORM}])
    assert not policy.evaluate(call("click", element_id="e1"), search, ctx()).sensitive


def test_enter_in_data_form_is_form_submit() -> None:
    o = obs([{"id": "e1", "role": "textbox", "name": "Note", "_form": DATA_FORM}], focused="e1")
    assert policy.evaluate(call("press_key", key="Enter"), o, ctx()).reasons == ["FORM_SUBMIT"]
    d = policy.evaluate(call("type_text", element_id="e1", text="x", press_enter=True), o, ctx())
    assert d.reasons == ["FORM_SUBMIT"]
    o2 = obs([{"id": "e1", "role": "searchbox", "name": "Search", "_form": SEARCH_FORM}], focused="e1")
    assert not policy.evaluate(call("press_key", key="Enter"), o2, ctx()).sensitive


def test_dialog_accept() -> None:
    o = obs(dialog={"type": "confirm", "message": "Delete?"})
    assert policy.evaluate(call("handle_dialog", accept=True), o, ctx()).reasons == ["DIALOG_ACCEPT"]
    assert not policy.evaluate(call("handle_dialog", accept=False), o, ctx()).sensitive
    alert = obs(dialog={"type": "alert", "message": "Hi"})
    assert not policy.evaluate(call("handle_dialog", accept=True), alert, ctx()).sensitive


def test_download_rule_off_for_demo_on_elsewhere() -> None:
    el = [{"id": "e1", "role": "link", "name": "Export CSV"}]
    assert not policy.evaluate(call("click_and_download", element_id="e1"), obs(el), ctx()).sensitive
    other = obs(el, url="https://shop.example.test/orders")
    assert policy.evaluate(call("click_and_download", element_id="e1"), other, ctx()).reasons == ["DOWNLOAD"]
    assert policy.evaluate(call("click_and_download", element_id="e1"), obs(el),
                           ctx(download_sensitive_on_demo_host=True)).reasons == ["DOWNLOAD"]


def test_model_flag_only_adds() -> None:
    o = obs([{"id": "e1", "role": "link", "name": "Orders"}])
    assert policy.evaluate(call("click", flagged=True, element_id="e1"), o, ctx()).reasons == ["MODEL_FLAGGED"]
    # The model cannot remove a requirement: flag False on a destructive click is still sensitive.
    o2 = obs([{"id": "e1", "role": "button", "name": "Delete order"}])
    assert policy.evaluate(call("click", flagged=False, element_id="e1"), o2, ctx()).sensitive


def test_rule_switch_disables_rule() -> None:
    o = obs([{"id": "e1", "role": "button", "name": "Delete order"}])
    rules = {**DEFAULTS["sensitive_rules"], "DESTRUCTIVE_KEYWORD": False}
    assert not policy.evaluate(call("click", element_id="e1"), o, ctx(rules=rules)).sensitive


def test_file_upload_blocked() -> None:
    o = obs([{"id": "e1", "role": "file", "name": "Upload", "type": "file"}])
    d = policy.evaluate(call("click", element_id="e1"), o, ctx())
    assert d.blocked and d.code == "FILE_UPLOAD_BLOCKED"


# ------------------------------------------------------------------ limits
LIMITS = {"max_actions_per_run": 40, "max_llm_calls_per_run": 100, "max_run_seconds": 900}


@pytest.mark.parametrize(("usage", "code"), [
    (policy.Usage(actions=40), "MAX_ACTIONS"),
    (policy.Usage(llm_calls=100), "MAX_LLM_CALLS"),
    (policy.Usage(elapsed_s=900.0), "MAX_DURATION"),
    (policy.Usage(actions=39, llm_calls=99, elapsed_s=899.0), None),
])
def test_limits(usage: policy.Usage, code: str | None) -> None:
    hit = policy.check_limits(usage, LIMITS)
    assert (hit[0] if hit else None) == code


def test_enter_with_unknown_focus_fails_closed() -> None:
    note = {"id": "e3", "role": "textbox", "name": "Note", "_form": DATA_FORM}
    # focus not identified, but the page has a data form: Enter may submit it -> needs approval
    assert policy.evaluate(call("press_key", key="Enter"), obs([note]), ctx()).reasons == ["FORM_SUBMIT"]
    assert policy.evaluate(call("press_key", key="Enter"), obs([note], focused="e99"), ctx()).reasons == \
        ["FORM_SUBMIT"]
    # only a search or login form on the page: not sensitive
    search = {"id": "e4", "role": "searchbox", "name": "Search", "_form": SEARCH_FORM}
    assert not policy.evaluate(call("press_key", key="Enter"), obs([search]), ctx()).sensitive
    # other keys never submit
    assert not policy.evaluate(call("press_key", key="Tab"), obs([note]), ctx()).sensitive


def test_set_checked_destructive_label_needs_approval() -> None:
    purge = {"id": "e1", "role": "checkbox", "name": "Delete my saved searches"}
    news = {"id": "e2", "role": "checkbox", "name": "Subscribe to the newsletter"}
    o = obs([purge, news])
    assert policy.evaluate(call("set_checked", element_id="e1", checked=True), o, ctx()).reasons == \
        ["DESTRUCTIVE_KEYWORD"]
    assert not policy.evaluate(call("set_checked", element_id="e2", checked=True), o, ctx()).sensitive


# ---------------------------------------------------------------- session-3 QA findings (Phases 1 and 3)
def test_enter_on_a_focused_destructive_button_needs_approval() -> None:
    btn = {"id": "e1", "role": "button", "name": "Delete account"}
    d = policy.evaluate(call("press_key", key="Enter"), obs([btn], focused="e1"), ctx())
    assert d.reasons == ["DESTRUCTIVE_KEYWORD"]
    # focus unknown: any destructive control on the page counts (fail closed)
    assert policy.evaluate(call("press_key", key="Enter"), obs([btn]), ctx()).reasons == ["DESTRUCTIVE_KEYWORD"]
    harmless = {"id": "e2", "role": "button", "name": "Search"}
    assert not policy.evaluate(call("press_key", key="Enter"), obs([harmless], focused="e2"), ctx()).sensitive


def test_select_option_with_a_destructive_choice_needs_approval() -> None:
    sel = {"id": "e1", "role": "combobox", "name": "Action", "options": ["Archive", "Delete account"]}
    assert policy.evaluate(call("select_option", element_id="e1", option="Delete account"), obs([sel]),
                           ctx()).reasons == ["DESTRUCTIVE_KEYWORD"]
    assert not policy.evaluate(call("select_option", element_id="e1", option="Archive"), obs([sel]), ctx()).sensitive


@pytest.mark.parametrize("name", [
    "Dеlete",          # Cyrillic e
    "D​elete",         # zero-width space
    "Del­ete",         # soft hyphen
    "Deleting your data",   # another form of the word
    "Ｄｅｌｅｔｅ",          # full-width letters (NFKC)
])
def test_keyword_evasions_are_caught(name: str) -> None:
    assert policy.keyword_match(name, list(DEFAULTS["sensitive_keywords"])) is not None


def test_short_keywords_stay_whole_words() -> None:
    kws = list(DEFAULTS["sensitive_keywords"])
    assert policy.keyword_match("Payload viewer", kws) is None  # "pay" only as a word
    assert policy.keyword_match("Design notes", kws) is None   # "sign" only as a word
    assert policy.keyword_match("Sign in", kws) is None        # benign phrase (D1)


def test_hidden_visible_text_is_checked_not_only_the_aria_label() -> None:
    btn = {"id": "e1", "role": "button", "name": "Continue", "_policy_text": "Continue | Delete everything"}
    assert policy.evaluate(call("click", element_id="e1"), obs([btn]), ctx()).reasons == ["DESTRUCTIVE_KEYWORD"]


def test_a_password_only_form_is_not_a_sign_in_form() -> None:
    confirm_form = {"method": "post", "search": False, "has_password": True, "login": False, "data_fields": 1}
    btn = {"id": "e1", "role": "button", "name": "Continue", "_submit": True, "_form": confirm_form}
    assert policy.evaluate(call("click", element_id="e1"), obs([btn]), ctx()).reasons == ["FORM_SUBMIT"]


@pytest.mark.parametrize("url", ["http://evil.com\\@localhost:8080/", "http://evil.com:80\\@localhost:8080/",
                                 "http://localhost:8080/a b", "http://localhost:8080/\x00"])
def test_urls_that_browsers_parse_differently_are_refused(url: str) -> None:
    blocked = policy.check_url(url, [DEMO])
    assert blocked is not None and blocked[0] == "INVALID_URL"


@pytest.mark.parametrize("pattern", ["*.com", "*.localhost", "*.a.localhost", "localhost:0", "localhost:99999"])
def test_unsafe_allow_list_patterns_are_rejected(pattern: str) -> None:
    with pytest.raises(ValueError):
        policy.validate_host_pattern(pattern)


def test_localhost_subdomains_count_as_loopback() -> None:
    assert not policy.is_host_allowed("a.localhost", ["*.example.test"])
    assert policy._is_private_literal("app.localhost")


def test_enter_after_typing_a_credential_needs_one_approval_not_two() -> None:
    """D36: the credential approval covers the Enter of that same action; once granted for the run, a sign-in form
    nobody approved still asks."""
    o = obs([{"id": "e1", "role": "textbox", "name": "Password", "type": "password", "_form": LOGIN_FORM}])
    c = call("type_text", element_id="e1", text="{{cred:demo.password}}", press_enter=True)
    assert policy.evaluate(c, o, ctx()).reasons == ["CREDENTIAL_ENTRY"]
    assert policy.evaluate(c, o, ctx(approved_credentials={"demo"})).reasons == ["FORM_SUBMIT"]
    assert not policy.evaluate(c, o, ctx(approved_credentials={"demo"}, approved_login_form="login-form")).sensitive


# ---------------------------------------------------------------- Phase 4: every form that sends data (D39)
def test_post_form_without_fields_needs_approval() -> None:
    logout = {"method": "post", "search": False, "has_password": False, "data_fields": 0}
    btn = {"id": "e1", "role": "button", "name": "Log out", "_submit": True, "_form": logout}
    assert policy.evaluate(call("click", element_id="e1"), obs([btn]), ctx()).reasons == ["FORM_SUBMIT"]
    assert policy.evaluate(call("press_key", key="Enter"), obs([btn], focused="e1"), ctx()).reasons == ["FORM_SUBMIT"]
    # nothing focused: Enter does nothing to a button, and the write guard is still there
    assert not policy.evaluate(call("press_key", key="Enter"), obs([btn]), ctx()).sensitive
    for method in ("get", "dialog"):
        b = {**btn, "_form": {**logout, "method": method}}
        assert not policy.evaluate(call("click", element_id="e1"), obs([b]), ctx()).sensitive


@pytest.mark.parametrize(("name", "yes"), [("Log out", True), ("Sign out", True), ("Logout", True), ("Sign-off", True),
                                           ("Log out and delete my data", False), ("Log out demo@example.test", True),
                                           ("Sign out of all devices", True), ("⏻ Log out", True),
                                           ("Log out all users", False), ("Orders", False), ("Log in", False)])
def test_sign_out_label(name: str, yes: bool) -> None:
    assert policy.is_sign_out_label(name) is yes


@pytest.mark.parametrize(("submit_method", "form", "asks"), [
    ("post", {"method": "get", "search": True}, True),  # <button formmethod=post>
    ("post", {"method": "dialog"}, True),
    (None, {"method": "post", "search": True}, True),  # role=search does not make a POST harmless
    ("get", {"method": "post"}, False),
    (None, {"method": "get", "search": True}, False),
])
def test_the_method_that_is_really_used_decides(submit_method: str | None, form: dict, asks: bool) -> None:
    form = {"search": False, "has_password": False, "data_fields": 0, "enter_method": submit_method or form["method"],
            **form}
    btn = {"id": "e1", "role": "button", "name": "Archive", "_submit": True, "_form": form,
           **({"_submit_method": submit_method} if submit_method else {})}
    box = {"id": "e2", "role": "searchbox", "name": "Find", "_form": form}
    o = obs([btn, box], focused="e2")
    assert policy.evaluate(call("click", element_id="e1"), o, ctx()).sensitive is asks
    assert policy.evaluate(call("press_key", key="Enter"), o, ctx()).sensitive is asks
    assert policy.evaluate(call("type_text", element_id="e2", text="x", press_enter=True), o, ctx()).sensitive is asks
