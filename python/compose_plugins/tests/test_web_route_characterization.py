"""Characterization of the Plugin Manager's request router: for every route and
method, the status, the headers in order, the body, and the ORDERED calls to the
manager and the host, with and without a valid session, token or confirm step.

The manager and the screens are recording stand-ins, so each test pins what the
router itself does: which call it makes, with which arguments, in which order,
and what it answers. Nothing here starts a plug-in or touches a bus.
"""
from __future__ import annotations

import html
import io
import types
from urllib.parse import urlencode

import pytest

from compose_plugins.errors import (ConsentDenied, OperatorDeclined, PluginContractRefusal,
                                    WarningAckRefused)
from compose_plugins.host import Host, Panel
from compose_plugins.web import PluginManagerApp

IDENT = "op"
SHA = "a" * 64
D = "hello_world"
CT = ("Content-Type", "text/html; charset=utf-8")
SCREENS = ("_index", "_consent_records", "_detail", "_consent_screen",
           "_uninstall_confirm_screen")


class SpyHost(Host):
    def __init__(self, root, log, panels=(), challenge=None):
        super().__init__("testhost", state_root=root)
        self.log, self._panels = log, list(panels)
        if challenge is not None:
            self.auth_challenge = challenge

    def auth_hook(self, environ):
        self.log.append(("auth",))
        return environ.get("_ident")

    def extra_panels(self):
        self.log.append(("panels",))
        return self._panels


class SpyLock:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        self.log.append(("lock.enter",))

    def __exit__(self, *exc):
        self.log.append(("lock.exit",))
        return False


class SpyManager:
    """Records each call as ``(name, args, kwargs)``; ``raises[name]`` is raised
    by that call, after it is recorded."""

    def __init__(self, host, log):
        self.host, self.log, self.raises = host, log, {}
        self.prompt = types.SimpleNamespace(
            kind="install", gate=True, manifest_sha256=SHA,
            manifest=types.SimpleNamespace(domain=D, version="1.0.0"),
            content=types.SimpleNamespace(warnings=(
                types.SimpleNamespace(key="plugin:w1", title="First <warning>"),)))
        self.rec = {"version": "1.0.0", "manifest_sha256": SHA}

    def _call(self, name, *a, **k):
        self.log.append(("m." + name, a, k))
        if name in self.raises:
            raise self.raises[name]

    def prepare_install(self, source):
        self._call("prepare_install", source)
        return self.prompt

    def prepare_upgrade(self, source):
        self._call("prepare_upgrade", source)
        return self.prompt

    def install(self, source, **k):
        self._call("install", source, **k)

    def upgrade(self, source, **k):
        self._call("upgrade", source, **k)

    def enable(self, domain, **k):
        self._call("enable", domain, **k)

    def disable(self, domain, **k):
        self._call("disable", domain, **k)

    def configure(self, domain, config, **k):
        self._call("configure", domain, config, **k)

    def uninstall(self, domain, **k):
        self._call("uninstall", domain, **k)

    def record_decline(self, prompt, **k):
        self._call("record_decline", prompt, **k)

    def record(self, domain):
        self._call("record", domain)
        return self.rec

    def _check(self, op, domain):
        self._call("_check", op, domain)

    def _lock(self, domain):
        self._call("_lock", domain)
        return SpyLock(self.log)


class Body(io.BytesIO):
    """The request body; records each read and its size argument."""

    def __init__(self, data, log):
        super().__init__(data)
        self.log = log

    def read(self, n=-1):
        self.log.append(("read", n))
        return super().read(n)


def make(tmp_path, panels=(), challenge=None):
    log = []
    host = SpyHost(tmp_path / "state", log, panels, challenge)
    m = SpyManager(host, log)
    app = PluginManagerApp(m)

    def screen(name):
        def render(*a):
            log.append(("screen." + name, a))
            return f"<h1>{name}</h1>{a!r}"
        return render
    for name in SCREENS:
        setattr(app, name, screen(name))
    return app, m, log


def request(app, log, path="/", method="GET", pairs=(), ident=IDENT, csrf=True,
            prefix="/mount", headers=None, raw=None, drop=()):
    pairs = list(pairs)
    if method == "POST" and csrf:
        pairs.append(("csrf", app.csrf_token(ident or "nobody")))
    body = raw if raw is not None else urlencode(pairs).encode()
    environ = {"REQUEST_METHOD": method, "SCRIPT_NAME": prefix, "PATH_INFO": path,
               "CONTENT_LENGTH": str(len(body)), "wsgi.input": Body(body, log),
               "_ident": ident, "wsgi.url_scheme": "http", "HTTP_HOST": "127.0.0.1:8080",
               **(headers or {})}
    for k in drop:
        del environ[k]
    out = {}

    def start_response(status, hdrs):
        assert "status" not in out          # called exactly once
        out["status"], out["headers"] = status, hdrs
    chunks = app(environ, start_response)
    assert isinstance(chunks, list) and len(chunks) == 1
    data = chunks[0]
    assert out["headers"][:2] == [CT, ("Content-Length", str(len(data)))]
    return out["status"], out["headers"][2:], data.decode("utf-8"), environ


def calls(log):
    """The manager and screen calls only, in order."""
    return [x for x in log if x[0].startswith(("m.", "screen."))]


def page(app, title, body, prefix="/mount"):
    """The page the app builds, without leaving a trace in the log."""
    log = app.host.log
    n = len(log)
    out = app._page(prefix, title, body)
    del log[n:]
    return out


def refusal(app, text, prefix="/mount"):
    return page(app, "Refused", f"<pre class='refusal'>{html.escape(text)}</pre>"
                f"<p><a href='{prefix}/'>back</a></p>", prefix)


def see_other(where):
    return ("303 See Other", [("Location", where)], "")


def csrf_of(app):
    return app.csrf_token(IDENT)


POSTS = ["/install/prepare", "/install/decide", f"/plugin/{D}/enable", f"/plugin/{D}/disable",
         f"/plugin/{D}/uninstall", f"/plugin/{D}/uninstall/prepare",
         f"/plugin/{D}/uninstall/decide", f"/plugin/{D}/configure",
         f"/plugin/{D}/upgrade/prepare", f"/plugin/{D}/upgrade/decide", "/", "/nope"]
FULL = [("source", "/pkg"), ("sha256", SHA), ("decision", "accept"), ("version", "1.0.0"),
        ("config", "{}")]


# --------------------------------------------------------------------------- #
# the order of the checks: authentication, then the cross-site checks, then the rest
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("method", ["GET", "POST", "PUT"])
@pytest.mark.parametrize("ident", [None, ""])
@pytest.mark.parametrize("path", POSTS + ["/consent", "/panel/agents", f"/plugin/{D}"])
def test_an_unauthenticated_request_reads_nothing_and_calls_nothing(tmp_path, method, ident,
                                                                    path):
    rendered = []
    app, m, log = make(tmp_path, [Panel("agents", "Agents",
                                        lambda env, who: rendered.append(1) or "x")])
    st, hd, body, _ = request(app, log, path, method, FULL, ident=ident)
    assert (st, hd) == ("403 Forbidden", [])
    assert body == page(app, "Forbidden", "<p>Not authorized.</p>")
    assert log == [("auth",), ("panels",)] and rendered == []


def test_a_host_challenge_turns_the_denial_into_401_with_the_header_last(tmp_path):
    app, m, log = make(tmp_path, challenge='Basic realm="x"')
    st, hd, body, _ = request(app, log, "/install/decide", "POST", FULL, ident=None)
    assert (st, hd) == ("401 Unauthorized", [("WWW-Authenticate", 'Basic realm="x"')])
    assert body == page(app, "Unauthorized", "<p>Not authorized.</p>")
    assert log == [("auth",), ("panels",)]


@pytest.mark.parametrize("path", POSTS)
@pytest.mark.parametrize("why,kw,text", [
    ("no token", {"csrf": False},
     "<p>Refused: the form's CSRF token is missing or does not match. "
     "Reload the page and try again.</p>"),
    ("wrong token", {"csrf": False, "extra": [("csrf", "0" * 64)]},
     "<p>Refused: the form's CSRF token is missing or does not match. "
     "Reload the page and try again.</p>"),
    ("another identity's token", {"csrf": False, "other": True},
     "<p>Refused: the form's CSRF token is missing or does not match. "
     "Reload the page and try again.</p>"),
    ("wrong token first, right one second", {"csrf": True, "first": [("csrf", "0" * 64)]},
     "<p>Refused: the form's CSRF token is missing or does not match. "
     "Reload the page and try again.</p>"),
    ("other origin", {"headers": {"HTTP_ORIGIN": "http://elsewhere.invalid"}},
     "<p>Refused: the request came from another origin.</p>"),
    ("cross-site", {"headers": {"HTTP_SEC_FETCH_SITE": "cross-site"}},
     "<p>Refused: a cross-site request.</p>"),
])
def test_a_post_that_fails_a_cross_site_check_is_refused_before_any_handler(tmp_path, path,
                                                                            why, kw, text):
    app, m, log = make(tmp_path)
    pairs = list(kw.get("first", [])) + FULL + list(kw.get("extra", []))
    if kw.get("other"):
        pairs.append(("csrf", app.csrf_token("someone-else")))
    st, hd, body, env = request(app, log, path, "POST", pairs, csrf=kw.get("csrf", True),
                                headers=kw.get("headers"))
    assert (st, hd) == ("403 Forbidden", [])
    assert body == page(app, "Refused", text)
    # the body is read once (to find the token), and nothing else happened
    assert log == [("auth",), ("read", int(env["CONTENT_LENGTH"])), ("panels",)]


def test_the_origin_check_comes_before_the_fetch_site_check_and_the_token_check(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/install/prepare", "POST", FULL, csrf=False,
                              headers={"HTTP_ORIGIN": "http://elsewhere.invalid",
                                       "HTTP_SEC_FETCH_SITE": "cross-site"})
    assert "another origin" in body
    st, hd, body, _ = request(app, log, "/install/prepare", "POST", FULL, csrf=False,
                              headers={"HTTP_SEC_FETCH_SITE": "cross-site"})
    assert "a cross-site request" in body and calls(log) == []


def test_the_first_token_is_the_one_that_counts(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/enable", "POST",
                              [("csrf", csrf_of(app)), ("csrf", "0" * 64)], csrf=False)
    assert (st, hd, body) == see_other(f"/mount/plugin/{D}")


def test_the_own_origin_and_a_same_site_fetch_pass(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/enable", "POST",
                              headers={"HTTP_ORIGIN": "http://127.0.0.1:8080",
                                       "HTTP_SEC_FETCH_SITE": "same-origin"})
    assert (st, hd, body) == see_other(f"/mount/plugin/{D}")
    assert log[:2] == [("auth",), ("read", 69)] and len(log) == 3


@pytest.mark.parametrize("method", ["PUT", "DELETE", "HEAD", "PATCH", "OPTIONS", "post", "get",
                                    ""])
@pytest.mark.parametrize("path", ["/", "/consent", "/panel/agents", "/install/decide",
                                  f"/plugin/{D}/enable", f"/plugin/{D}", "/nope"])
def test_any_other_method_is_405_and_reads_no_body(tmp_path, method, path):
    rendered = []
    app, m, log = make(tmp_path, [Panel("agents", "Agents",
                                        lambda env, who: rendered.append(1) or "x")])
    st, hd, body, _ = request(app, log, path, method, FULL)
    assert (st, hd) == ("405 Method Not Allowed", [])
    assert body == page(app, "Not allowed", "")
    assert log == [("auth",), ("panels",)] and rendered == []


def test_a_request_without_a_method_is_a_get(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/consent", drop=["REQUEST_METHOD"])
    assert st == "200 OK" and calls(log) == [("screen._consent_records", ("/mount",))]
    assert log[0] == ("auth",) and ("read", 0) not in log


# --------------------------------------------------------------------------- #
# the read-only pages
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("path", ["/", "", "//", None])
def test_the_index(tmp_path, path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, path or "/", drop=["PATH_INFO"] if path is None else [])
    assert (st, hd) == ("200 OK", [])
    assert log == [("auth",), ("screen._index", ("/mount", csrf_of(app)))]
    assert body == f"<h1>_index</h1>{('/mount', csrf_of(app))!r}"


@pytest.mark.parametrize("path", ["/consent", "/consent/", "//consent//"])
def test_the_consent_records(tmp_path, path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, path, prefix="/mount/")
    assert (st, hd) == ("200 OK", [])
    assert log == [("auth",), ("screen._consent_records", ("/mount",))]


@pytest.mark.parametrize("path", [f"/plugin/{D}", f"/plugin/{D}/", "/plugin/a%20b",
                                  "/plugin/<x>"])
def test_the_detail_page_gets_the_domain_as_it_came(tmp_path, path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, path, prefix="")
    domain = [p for p in path.split("/") if p][1]
    assert (st, hd) == ("200 OK", [])
    assert log == [("auth",), ("screen._detail", ("", domain, csrf_of(app)))]


def test_a_panel_is_rendered_with_the_environ_and_the_identity(tmp_path):
    seen = []

    def render(env, who):
        seen.append((env, who))
        return "<p>panel body</p>"
    panels = [Panel("first", "First", lambda env, who: "<p>not this one</p>"),
              Panel("agents", "Agents & more", render),
              Panel("agents", "Shadowed", lambda env, who: "<p>never</p>")]
    app, m, log = make(tmp_path, panels)
    st, hd, body, env = request(app, log, "/panel/agents")
    assert (st, hd) == ("200 OK", [])
    assert seen == [(env, IDENT)] and seen[0][0] is env
    assert body == page(app, "Agents & more", "<p>panel body</p>")
    assert log == [("auth",), ("panels",), ("panels",)]     # the lookup, then the page's nav


@pytest.mark.parametrize("path", ["/panel/nope", "/panel", "/panel/agents/more", "/consent/x",
                                  "/plugin", f"/plugin/{D}/enable", "/install/prepare",
                                  "/install/decide", "/nope", "/index", "/Consent"])
def test_an_unknown_get_is_404(tmp_path, path):
    rendered = []
    app, m, log = make(tmp_path, [Panel("agents", "Agents",
                                        lambda env, who: rendered.append(1) or "x")])
    st, hd, body, _ = request(app, log, path)
    assert (st, hd) == ("404 Not Found", [])
    assert body == page(app, "Not found", "")
    assert calls(log) == [] and rendered == []


@pytest.mark.parametrize("path", ["/", "/consent", "/panel/agents", "/plugin", f"/plugin/{D}",
                                  "/install", "/install/prepare/x", "/install/decide/x",
                                  f"/plugin/{D}/upgrade", f"/plugin/{D}/enable/x",
                                  f"/plugin/{D}/uninstall/decide/x", f"/plugin/{D}/Enable",
                                  f"/plugin/{D}/nope", f"/plugins/{D}/enable", "/nope"])
def test_an_unknown_post_is_404_after_the_token_check(tmp_path, path):
    rendered = []
    app, m, log = make(tmp_path, [Panel("agents", "Agents",
                                        lambda env, who: rendered.append(1) or "x")])
    st, hd, body, _ = request(app, log, path, "POST", FULL)
    assert (st, hd) == ("404 Not Found", [])
    assert body == page(app, "Not found", "")
    assert calls(log) == [] and rendered == [] and log[0] == ("auth",) and log[1][0] == "read"


# --------------------------------------------------------------------------- #
# the body
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("length", [None, "", "abc", "0", "1.5"])
def test_a_body_without_a_usable_length_is_not_read_and_has_no_token(tmp_path, length):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/enable", "POST",
                              headers={} if length is None else {"CONTENT_LENGTH": length},
                              drop=["CONTENT_LENGTH"] if length is None else [])
    assert st == "403 Forbidden" and "CSRF token is missing" in body
    assert log == [("auth",), ("panels",)]


def test_only_content_length_bytes_are_read(tmp_path):
    app, m, log = make(tmp_path)
    token = f"csrf={csrf_of(app)}".encode()
    st, hd, body, _ = request(app, log, f"/plugin/{D}/configure", "POST",
                              raw=token + b"&config=[1]",
                              headers={"CONTENT_LENGTH": str(len(token))})
    assert (st, hd, body) == see_other(f"/mount/plugin/{D}")
    assert calls(log) == [("m.configure", (D, {}), {"operator": IDENT})]


def test_a_body_that_is_not_utf8_leaves_the_app_as_a_decode_error(tmp_path):
    app, m, log = make(tmp_path)
    with pytest.raises(UnicodeDecodeError):
        request(app, log, f"/plugin/{D}/enable", "POST", raw=b"csrf=\xff\xfe")
    assert log == [("auth",), ("read", 7)]


def test_a_get_never_reads_the_body(tmp_path):
    app, m, log = make(tmp_path)
    request(app, log, "/", raw=b"csrf=x&source=/pkg")
    assert log == [("auth",), ("screen._index", ("/mount", csrf_of(app)))]


# --------------------------------------------------------------------------- #
# install
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("source", ["/pkg", "", "a b&<c>"])
def test_install_prepare_shows_the_consent_screen(tmp_path, source):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/install/prepare", "POST",
                              [("source", source), ("source", "/second")])
    assert (st, hd) == ("200 OK", [])
    assert calls(log) == [
        ("m.prepare_install", (source,), {}),
        ("screen._consent_screen", ("/mount", m.prompt, "install/decide", csrf_of(app)))]
    assert body.startswith("<h1>_consent_screen</h1>")


def test_install_prepare_without_a_source_is_400_and_calls_nothing(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/install/prepare", "POST", [("sha256", SHA)])
    assert (st, hd) == ("400 Bad Request", [])
    assert body == page(app, "Bad request", "<p>missing form field &#x27;source&#x27;</p>")
    assert calls(log) == []


@pytest.mark.parametrize("decision", ["accept", "upgrade"])
@pytest.mark.parametrize("extra,eula,acks", [
    ([], None, {}),
    ([("eula_sha256", "")], None, {}),
    ([("eula_sha256", "e" * 64)], "e" * 64, {}),
    ([("eula_sha256", "e" * 64), ("eula_sha256", "f" * 64)], "e" * 64, {}),
    ([("ack", "plugin:w1"), ("wsha:plugin:w1", "1" * 64), ("ack", "host:w2")], None,
     {"plugin:w1": "1" * 64, "host:w2": ""}),
    ([("ack", "plugin:w1"), ("wsha:plugin:w1", ""), ("wsha:host:w2", "2" * 64)], None,
     {"plugin:w1": ""}),
    ([("ack", "k"), ("ack", "k"), ("wsha:k", "1" * 64), ("wsha:k", "2" * 64)], None,
     {"k": "1" * 64}),
])
def test_install_decide_accepted_installs_and_redirects_to_the_index(tmp_path, decision, extra,
                                                                     eula, acks):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/install/decide", "POST",
                              [("source", "/pkg"), ("sha256", SHA), ("decision", decision)]
                              + extra)
    assert (st, hd, body) == see_other("/mount/")
    assert calls(log) == [("m.install", ("/pkg",), {
        "consented_sha256": SHA, "operator": IDENT, "accepted": True,
        "consented_eula_sha256": eula, "acknowledged_warnings": acks})]
    assert list(calls(log)[0][2]["acknowledged_warnings"]) == list(acks)


@pytest.mark.parametrize("pairs", [
    [("decision", "refuse")], [("decision", "cancel")], [], [("decision", "")],
    [("decision", "Accept")], [("decision", "accept"), ("decision", "accept")],
    [("decision", "accept"), ("decision", "refuse")], [("decision", "confirm")],
    [("decision", "refuse"), ("ack", "plugin:w1"), ("eula_sha256", "e" * 64)],
])
def test_install_decide_not_accepted_records_the_decline_and_never_installs(tmp_path, pairs):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/install/decide", "POST",
                              [("source", "/pkg"), ("sha256", SHA)] + pairs)
    assert (st, hd) == ("409 Conflict", [])
    assert body == refusal(app, f"install of '{D}' 1.0.0 REFUSED by the operator "
                           f"(decided_by 'op'); nothing changed")
    assert calls(log) == [("m.prepare_install", ("/pkg",), {}),
                          ("m.record_decline", (m.prompt,), {"decided_by": IDENT})]


def test_install_decide_refuse_of_a_changed_package_records_nothing(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/install/decide", "POST",
                              [("source", "/pkg"), ("sha256", "b" * 64), ("decision", "refuse")])
    assert st == "409 Conflict"
    assert body == refusal(app, f"refuse REFUSED: the package changed since the screen was "
                           f"shown (shown {'b' * 64}, now {SHA})")
    assert calls(log) == [("m.prepare_install", ("/pkg",), {})]


@pytest.mark.parametrize("pairs,field,made", [
    ([("sha256", SHA), ("decision", "accept")], "source", []),
    ([("source", "/pkg"), ("decision", "accept")], "sha256", []),
    ([("decision", "accept")], "source", []),
    ([("sha256", SHA), ("decision", "refuse")], "source", []),
    # a refuse looks the package up BEFORE it finds that the digest is missing
    ([("source", "/pkg"), ("decision", "refuse")], "sha256",
     [("m.prepare_install", ("/pkg",), {})]),
    ([("source", "/pkg")], "sha256", [("m.prepare_install", ("/pkg",), {})]),
])
def test_install_decide_with_a_missing_field_is_400(tmp_path, pairs, field, made):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/install/decide", "POST", pairs)
    assert (st, hd) == ("400 Bad Request", [])
    assert body == page(app, "Bad request", f"<p>missing form field &#x27;{field}&#x27;</p>")
    assert calls(log) == made


def test_install_decide_with_a_warning_unticked_shows_the_screen_again_as_409(tmp_path):
    app, m, log = make(tmp_path)
    m.raises["install"] = WarningAckRefused("not every box", key="plugin:w1",
                                            keys=("plugin:w1", "host:w9"))
    st, hd, body, _ = request(app, log, "/install/decide", "POST",
                              [("source", "/pkg"), ("sha256", SHA), ("decision", "accept")])
    assert (st, hd) == ("409 Conflict", [])
    names = [c[0] for c in calls(log)]
    assert names == ["m.install", "m.prepare_install", "screen._consent_screen"]
    assert calls(log)[1] == ("m.prepare_install", ("/pkg",), {})
    assert calls(log)[2] == ("screen._consent_screen",
                             ("/mount", m.prompt, "install/decide", csrf_of(app)))
    assert body.startswith(
        "<h1>_consent_screen</h1><div class='refusal'><p>Not accepted: every warning needs "
        "its own box ticked. Unticked:</p><ul class='unticked'>"
        "<li class='unticked'>First &lt;warning&gt; (plugin:w1)</li>"
        "<li class='unticked'>host:w9 (host:w9)</li></ul><pre>not every box</pre></div>")


def test_install_decide_unticked_and_the_package_now_refused_is_the_plain_409(tmp_path):
    app, m, log = make(tmp_path)
    m.raises["install"] = WarningAckRefused("not every box", key="plugin:w1")
    m.raises["prepare_install"] = PluginContractRefusal("gone")
    st, hd, body, _ = request(app, log, "/install/decide", "POST",
                              [("source", "/pkg"), ("sha256", SHA), ("decision", "accept")])
    assert (st, hd) == ("409 Conflict", [])
    assert body == refusal(app, "not every box")
    assert [c[0] for c in calls(log)] == ["m.install", "m.prepare_install"]


@pytest.mark.parametrize("exc,status,text", [
    (PluginContractRefusal("install <refused>"), "409 Conflict", None),
    (ConsentDenied("the gate said no"), "409 Conflict", None),
    # unlike an upgrade, an install does not turn an operator's decline into a redirect
    (OperatorDeclined("declined"), "409 Conflict", None),
    (KeyError("odd"), "400 Bad Request", "<p>missing form field &#x27;odd&#x27;</p>"),
])
def test_install_decide_answers_what_the_manager_raises(tmp_path, exc, status, text):
    app, m, log = make(tmp_path)
    m.raises["install"] = exc
    st, hd, body, _ = request(app, log, "/install/decide", "POST",
                              [("source", "/pkg"), ("sha256", SHA), ("decision", "accept")])
    assert (st, hd) == (status, [])
    assert body == (refusal(app, str(exc)) if text is None else page(app, "Bad request", text))
    assert [c[0] for c in calls(log)] == ["m.install"]


def test_an_exception_that_is_no_refusal_leaves_the_app(tmp_path):
    app, m, log = make(tmp_path)
    m.raises["install"] = RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        request(app, log, "/install/decide", "POST",
                [("source", "/pkg"), ("sha256", SHA), ("decision", "accept")])
    m.raises["enable"] = ValueError("not json")       # only configure's own parse is caught
    with pytest.raises(ValueError, match="not json"):
        request(app, log, f"/plugin/{D}/enable", "POST")


# --------------------------------------------------------------------------- #
# one plug-in: enable, disable, configure
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("op", ["enable", "disable"])
@pytest.mark.parametrize("domain,quoted", [(D, D), ("a%20b", "a%2520b"), ("<x>&y", "%3Cx%3E%26y"),
                                           ("déjà", "d%C3%A9j%C3%A0")])
def test_enable_and_disable_call_the_manager_and_redirect_to_the_detail(tmp_path, op, domain,
                                                                        quoted):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{domain}/{op}/", "POST", FULL, prefix="/p/")
    assert (st, hd, body) == see_other(f"/p/plugin/{quoted}")
    assert calls(log) == [("m." + op, (domain,), {"operator": IDENT})]


@pytest.mark.parametrize("op", ["enable", "disable", "configure"])
@pytest.mark.parametrize("exc,status", [(PluginContractRefusal("no <way>"), "409 Conflict"),
                                        (KeyError("odd"), "400 Bad Request")])
def test_a_refusal_of_the_manager_is_409_and_a_key_error_is_400(tmp_path, op, exc, status):
    app, m, log = make(tmp_path)
    m.raises[op] = exc
    st, hd, body, _ = request(app, log, f"/plugin/{D}/{op}", "POST")
    assert (st, hd) == (status, [])
    assert body == (refusal(app, "no <way>") if status.startswith("409") else
                    page(app, "Bad request", "<p>missing form field &#x27;odd&#x27;</p>"))
    assert [c[0] for c in calls(log)] == ["m." + op]


@pytest.mark.parametrize("pairs,config", [
    ([], {}), ([("config", "{}")], {}), ([("config", '{"greeting": "web", "n": [1, 2.5]}')],
                                         {"greeting": "web", "n": [1, 2.5]}),
    ([("config", "[1]")], [1]), ([("config", "null")], None), ([("config", '"text"')], "text"),
    ([("config", "0")], 0), ([("config", '{"a": 1}'), ("config", "not json")], {"a": 1}),
])
def test_configure_parses_the_first_config_field_as_json(tmp_path, pairs, config):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/configure", "POST", pairs)
    assert (st, hd, body) == see_other(f"/mount/plugin/{D}")
    assert calls(log) == [("m.configure", (D, config), {"operator": IDENT})]
    assert type(calls(log)[0][1][1]) is type(config)


@pytest.mark.parametrize("text,why", [
    ("", "Expecting value: line 1 column 1 (char 0)"),
    ("{", "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"),
    ("not json", "Expecting value: line 1 column 1 (char 0)"),
    ("{} x", "Extra data: line 1 column 4 (char 3)"),
])
def test_configure_with_a_config_that_is_not_json_is_409_and_configures_nothing(tmp_path, text,
                                                                               why):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/configure", "POST", [("config", text)])
    assert (st, hd) == ("409 Conflict", [])
    assert body == refusal(app, f"config is not JSON: {why}")
    assert calls(log) == []


# --------------------------------------------------------------------------- #
# uninstall: two steps
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("op", ["uninstall", "uninstall/prepare"])
def test_uninstall_and_its_prepare_show_the_confirm_screen_and_change_nothing(tmp_path, op):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/{op}", "POST",
                              [("decision", "confirm"), ("sha256", SHA), ("version", "1.0.0")])
    assert (st, hd) == ("200 OK", [])
    assert calls(log) == [("screen._uninstall_confirm_screen", ("/mount", D, csrf_of(app)))]
    assert body.startswith("<h1>_uninstall_confirm_screen</h1>")


@pytest.mark.parametrize("pairs", [
    [], [("decision", "cancel")], [("decision", "")], [("decision", "Confirm")],
    [("decision", "confirm"), ("decision", "confirm")],
    [("decision", "confirm"), ("decision", "cancel")], [("decision", "accept")],
])
def test_uninstall_decide_without_exactly_one_confirm_only_redirects(tmp_path, pairs):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/plugin/a b/uninstall/decide", "POST",
                              [("sha256", SHA), ("version", "1.0.0"), ("data", "delete")] + pairs)
    assert (st, hd, body) == see_other("/mount/plugin/a%20b")
    assert calls(log) == []


@pytest.mark.parametrize("pairs,delete", [
    ([], False), ([("data", "keep")], False), ([("data", "delete")], True),
    ([("data", "delete"), ("data", "delete")], False),
    ([("data", "delete"), ("data", "keep")], False), ([("data", "Delete")], False),
    ([("data", "")], False),
])
def test_uninstall_decide_confirmed_uninstalls_what_was_shown(tmp_path, pairs, delete):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/uninstall/decide", "POST",
                              [("decision", "confirm"), ("sha256", SHA), ("version", "1.0.0")]
                              + pairs)
    assert (st, hd, body) == see_other("/mount/")          # the index, not the detail page
    assert log[2:] == [
        ("m._lock", (D,), {}), ("lock.enter",), ("m._check", ("uninstall", D), {}),
        ("m.record", (D,), {}),
        ("m.uninstall", (D,), {"delete_data": delete, "operator": IDENT}), ("lock.exit",)]
    assert calls(log)[-1][2]["delete_data"] is delete


@pytest.mark.parametrize("pairs,text,made", [
    ([("version", "1.0.0")], f"uninstall confirm is stale: {D}: the confirm form is missing "
     f"the field sha256", ["m._lock"]),
    ([("sha256", SHA)], f"uninstall confirm is stale: {D}: the confirm form is missing the "
     f"field version", ["m._lock"]),
    ([("sha256", "b" * 64), ("version", "1.0.0")],
     f"uninstall confirm is stale: {D} changed since the screen was shown (shown 1.0.0 "
     f"{'b' * 64}, now 1.0.0 {SHA})", ["m._lock", "m._check", "m.record"]),
    ([("sha256", SHA), ("version", "2.0.0")],
     f"uninstall confirm is stale: {D} changed since the screen was shown (shown 2.0.0 "
     f"{SHA}, now 1.0.0 {SHA})", ["m._lock", "m._check", "m.record"]),
])
def test_uninstall_decide_confirmed_but_stale_is_409_and_uninstalls_nothing(tmp_path, pairs,
                                                                           text, made):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/uninstall/decide", "POST",
                              [("decision", "confirm")] + pairs)
    assert (st, hd) == ("409 Conflict", [])
    assert body == refusal(app, text)
    assert [c[0] for c in calls(log)] == made


# --------------------------------------------------------------------------- #
# upgrade
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("domain,quoted", [(D, D), ("a b", "a%20b")])
def test_upgrade_prepare_shows_the_consent_screen_for_this_plugin(tmp_path, domain, quoted):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{domain}/upgrade/prepare", "POST",
                              [("source", "/pkg2")])
    assert (st, hd) == ("200 OK", [])
    assert calls(log) == [
        ("m.prepare_upgrade", ("/pkg2",), {}),
        ("screen._consent_screen",
         ("/mount", m.prompt, f"plugin/{quoted}/upgrade/decide", csrf_of(app)))]


def test_upgrade_prepare_without_a_source_is_400_and_calls_nothing(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/upgrade/prepare", "POST")
    assert st == "400 Bad Request" and "missing form field &#x27;source&#x27;" in body
    assert calls(log) == []


@pytest.mark.parametrize("decision", ["accept", "upgrade"])
@pytest.mark.parametrize("extra,eula,acks", [
    ([], None, {}),
    ([("eula_sha256", "")], None, {}),
    ([("eula_sha256", "e" * 64)], "e" * 64, {}),
    ([("ack", "plugin:w1"), ("wsha:plugin:w1", "1" * 64), ("ack", "host:w2")], None,
     {"plugin:w1": "1" * 64, "host:w2": ""}),
])
def test_upgrade_decide_accepted_upgrades_without_preparing_again(tmp_path, decision, extra,
                                                                  eula, acks):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, "/plugin/a b/upgrade/decide", "POST",
                              [("source", "/pkg2"), ("sha256", SHA), ("decision", decision)]
                              + extra)
    assert (st, hd, body) == see_other("/mount/plugin/a%20b")
    assert calls(log) == [("m.upgrade", ("/pkg2",), {
        "consented_sha256": SHA, "operator": IDENT, "accepted": True,
        "consented_eula_sha256": eula, "acknowledged_warnings": acks})]


@pytest.mark.parametrize("pairs", [[("decision", "refuse")], [("decision", "cancel")], [],
                                   [("decision", "upgrade"), ("decision", "upgrade")]])
def test_upgrade_decide_refused_on_a_gated_screen_records_the_decline(tmp_path, pairs):
    app, m, log = make(tmp_path)
    m.prompt.kind = "upgrade"
    st, hd, body, _ = request(app, log, f"/plugin/{D}/upgrade/decide", "POST",
                              [("source", "/pkg2"), ("sha256", SHA)] + pairs)
    assert (st, hd) == ("409 Conflict", [])
    assert body == refusal(app, f"upgrade of '{D}' 1.0.0 REFUSED by the operator "
                           f"(decided_by 'op'); nothing changed")
    assert calls(log) == [("m.prepare_upgrade", ("/pkg2",), {}),
                          ("m.record_decline", (m.prompt,), {"decided_by": IDENT})]


@pytest.mark.parametrize("gate", [False, None, 0, ""])
@pytest.mark.parametrize("declines", [True, False])
def test_upgrade_decide_cancel_without_a_gate_goes_to_the_manager_and_redirects(tmp_path, gate,
                                                                                declines):
    app, m, log = make(tmp_path)
    m.prompt.gate = gate
    if declines:
        m.raises["upgrade"] = OperatorDeclined("cancelled")     # a cancel is not a failure
    st, hd, body, _ = request(app, log, f"/plugin/{D}/upgrade/decide", "POST",
                              [("source", "/pkg2"), ("sha256", SHA), ("decision", "cancel"),
                               ("ack", "plugin:w1"), ("eula_sha256", "e" * 64)])
    assert (st, hd, body) == see_other(f"/mount/plugin/{D}")
    assert calls(log) == [
        ("m.prepare_upgrade", ("/pkg2",), {}),
        ("m.upgrade", ("/pkg2",), {
            "consented_sha256": SHA, "operator": IDENT, "accepted": False,
            "consented_eula_sha256": "e" * 64, "acknowledged_warnings": None})]


@pytest.mark.parametrize("gate,pairs,field,made", [
    (True, [("sha256", SHA), ("decision", "accept")], "source", []),
    (True, [("source", "/pkg2"), ("decision", "accept")], "sha256", []),
    (True, [("sha256", SHA)], "source", []),
    (True, [("source", "/pkg2")], "sha256", ["m.prepare_upgrade"]),
    (False, [("source", "/pkg2")], "sha256", ["m.prepare_upgrade"]),
])
def test_upgrade_decide_with_a_missing_field_is_400(tmp_path, gate, pairs, field, made):
    app, m, log = make(tmp_path)
    m.prompt.gate = gate
    st, hd, body, _ = request(app, log, f"/plugin/{D}/upgrade/decide", "POST", pairs)
    assert (st, hd) == ("400 Bad Request", [])
    assert body == page(app, "Bad request", f"<p>missing form field &#x27;{field}&#x27;</p>")
    assert [c[0] for c in calls(log)] == made


def test_upgrade_decide_refuse_of_a_changed_gated_package_records_nothing(tmp_path):
    app, m, log = make(tmp_path)
    st, hd, body, _ = request(app, log, f"/plugin/{D}/upgrade/decide", "POST",
                              [("source", "/pkg2"), ("sha256", "b" * 64)])
    assert st == "409 Conflict" and "refuse REFUSED: the package changed" in body
    assert [c[0] for c in calls(log)] == ["m.prepare_upgrade"]


def test_upgrade_decide_with_a_warning_unticked_shows_the_screen_again_as_409(tmp_path):
    app, m, log = make(tmp_path)
    m.raises["upgrade"] = WarningAckRefused("not every box", key="plugin:w1")
    st, hd, body, _ = request(app, log, "/plugin/a b/upgrade/decide", "POST",
                              [("source", "/pkg2"), ("sha256", SHA), ("decision", "accept")])
    assert (st, hd) == ("409 Conflict", [])
    assert calls(log)[1:] == [
        ("m.prepare_upgrade", ("/pkg2",), {}),
        ("screen._consent_screen",
         ("/mount", m.prompt, "plugin/a%20b/upgrade/decide", csrf_of(app)))]
    assert "<li class='unticked'>First &lt;warning&gt; (plugin:w1)</li>" in body


@pytest.mark.parametrize("exc,status", [
    (PluginContractRefusal("upgrade refused"), "409 Conflict"),
    (ConsentDenied("the gate said no"), "409 Conflict"),     # only the operator's own decline
    (KeyError("odd"), "400 Bad Request"),                    # is answered with a redirect
])
def test_upgrade_decide_answers_what_the_manager_raises(tmp_path, exc, status):
    app, m, log = make(tmp_path)
    m.raises["upgrade"] = exc
    st, hd, body, _ = request(app, log, f"/plugin/{D}/upgrade/decide", "POST",
                              [("source", "/pkg2"), ("sha256", SHA), ("decision", "accept")])
    assert (st, hd) == (status, [])
    assert [c[0] for c in calls(log)] == ["m.upgrade"]


# --------------------------------------------------------------------------- #
# every state-changing call comes after the body was read and the token checked
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("path", POSTS[:10])
def test_a_valid_post_authenticates_then_reads_the_body_then_calls_the_manager(tmp_path, path):
    app, m, log = make(tmp_path)
    checked = []
    real = app._csrf_check

    def spy(environ, form, identity):
        checked.append(len(log))
        log.append(("csrf", form.get("csrf"), identity))
        return real(environ, form, identity)
    app._csrf_check = spy
    confirm = path.endswith("uninstall/decide")
    request(app, log, path, "POST",
            [(k, "confirm" if confirm and k == "decision" else v) for k, v in FULL])
    assert log[0] == ("auth",) and log[1][0] == "read"
    assert log[2] == ("csrf", csrf_of(app), IDENT) and checked == [2]
    assert len(log) > 3 and all(x[0].startswith(("m.", "screen.", "lock.")) for x in log[3:])


# --------------------------------------------------------------------------- #
# finer points of the order inside one answer
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("gate", [True, 1, "yes", [0]])
def test_upgrade_decide_refuse_counts_any_truthy_gate_as_gated(tmp_path, gate):
    app, m, log = make(tmp_path)
    m.prompt.gate = gate
    st, hd, body, _ = request(app, log, f"/plugin/{D}/upgrade/decide", "POST",
                              [("source", "/pkg2"), ("sha256", SHA), ("decision", "cancel")])
    assert st == "409 Conflict"
    assert [c[0] for c in calls(log)] == ["m.prepare_upgrade", "m.record_decline"]


class _Missing:
    """A manager attribute that cannot be read: looking it up raises."""

    def __init__(self, name):
        self.name = name

    def __get__(self, obj, owner=None):
        obj.log.append(("lookup." + self.name,))
        raise AttributeError(f"no {self.name} here")


@pytest.mark.parametrize("path,name,pairs", [
    # the manager's method is looked up BEFORE the form fields its call needs are read
    ("/install/prepare", "prepare_install", []),
    ("/install/decide", "install", [("decision", "accept")]),
    ("/install/decide", "prepare_install", [("decision", "refuse")]),
    (f"/plugin/{D}/upgrade/prepare", "prepare_upgrade", []),
    (f"/plugin/{D}/upgrade/decide", "upgrade", [("decision", "accept")]),
    (f"/plugin/{D}/upgrade/decide", "prepare_upgrade", [("decision", "refuse")]),
])
def test_the_manager_method_is_looked_up_before_a_missing_field_is_noticed(tmp_path, path, name,
                                                                           pairs):
    app, m, log = make(tmp_path)
    m.__class__ = type("Partial", (SpyManager,), {name: _Missing(name)})
    with pytest.raises(AttributeError, match=f"no {name} here"):
        request(app, log, path, "POST", pairs)              # no source, no sha256
    assert log[2:] == [("lookup." + name,)]


def test_a_token_with_a_non_ascii_character_leaves_the_app_as_a_type_error(tmp_path):
    """As it is today: the token comparison cannot take such a string, so the
    request gets no answer at all (and, as for every refused POST, no handler ran)."""
    app, m, log = make(tmp_path)
    with pytest.raises(TypeError, match="non-ASCII"):
        request(app, log, f"/plugin/{D}/enable", "POST", [("csrf", "é")], csrf=False)
    assert log == [("auth",), ("read", 11)]
