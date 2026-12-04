"""The plain Plugin Manager: server-rendered HTML, no JavaScript, a mountable
WSGI app ([CXC-PC-WEB-UI], [CXC-PC-UI-URL-PREFIX], [CXC-PC-UI-HOST-HOOKS]).

* Every link, form action and redirect is built from ``SCRIPT_NAME``; no path
  starts with ``/`` outside the mount prefix.
* The library does NO authentication: every request goes through the host's
  ``auth_hook`` BEFORE any handler; a denial is 403 (or 401 with the host's
  ``auth_challenge`` as ``WWW-Authenticate``, when the host sets one) and no
  handler runs. A Host
  without an auth hook cannot construct the app.
* CSRF (r18 csrf-defence, both hosts): every form carries a per-session token
  (HMAC of the authenticated identity under a per-app random key). Every POST
  is refused BEFORE any handler, changing nothing and recording nothing, when
  the token is missing or wrong, when ``Origin`` is present and not the host's
  own origin, or when ``Sec-Fetch-Site`` is ``cross-site``.
* Consent is two steps: a POST to ``.../prepare`` renders the consent screen
  (with "runs as" and, on upgrade, every ADDED grant highlighted); a POST to
  ``.../decide`` with accept or refuse goes through the host's consent gate,
  with the authenticated identity as the operator.
* ``Host.extra_panels()`` are served at ``<prefix>/panel/<slug>``, behind the
  same auth.
* (0.2) A declared EULA is shown on the consent screen in full, verbatim, after
  the permission lines and before the buttons; the forms carry its digest
  ([CXC-PC-V02-EULA-DISPLAY]). The index lists install-log findings, and shows
  nothing extra when there is none ([CXC-PC-V02-INSTALL-LOG-DIVERGENCE]).
* (0.3) The pages obey rule (2) of [CXC-PC-V03-MOUNTABLE-WEB-MANAGER] unchanged. A
  decision counts as accepted only when ``decision`` is exactly ONE value and
  that value is ``accept`` or ``upgrade``; an upgrade that needs no consent gate
  shows "Upgrade" and "Cancel" and a cancel is answered with a redirect to the
  plug-in's detail page ([CXC-PC-V03-REFUSE-ALWAYS-STOPS]); each warning of a
  gated screen has its own ``ack`` checkbox ([CXC-PC-V03-WARNING-ACK]); the
  uninstall confirm offers keep (default) or delete for the data folder
  ([CXC-PC-V03-UNINSTALL-DATA-CHOICE]); every state-changing route passes the
  authenticated identity as the ``operator`` ([CXC-PC-V03-LIFECYCLE-RECORD-WRITE]).
* (0.2) Uninstall is two steps ([CXC-PC-V02-UNINSTALL-CONFIRM]): a POST to
  ``.../uninstall/prepare`` (or the 0.1 route ``.../uninstall``, which no longer
  uninstalls) changes nothing and renders the confirm screen; a POST to
  ``.../uninstall/decide`` with ``decision=confirm`` uninstalls the install
  that was shown, and any other decision changes nothing.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
from typing import Any, Callable
from urllib.parse import parse_qs, quote

from .consent import EULA_CHANGED, EULA_HEADING, ConsentContent
from .errors import OperatorDeclined, PluginContractRefusal, WarningAckRefused
from .host import Host
from .lifecycle import ConsentDenied, ConsentPrompt, PluginManager
from .manifest import Manifest
from .version import HOST_CONTRACT

#: THE auto-upgrade switch ([CXC-PC-LIFECYCLE-UPGRADE]; the decision on
#: whether to offer it is still pending). Disabled, no behaviour: nothing auto-upgrades in v0.1.
#: To HIDE it, delete the single line in ``_plugin_row`` that appends it.
AUTO_UPGRADE_SWITCH = ('<label class="auto-upgrade"><input type="checkbox" '
                       'name="auto_upgrade" disabled> auto-upgrade arrives with '
                       'versioned sources (v0.2)</label>')

e = html.escape


class _Response(Exception):
    def __init__(self, status: str, body: str = "", headers: "list | None" = None):
        self.status, self.body, self.headers = status, body, headers or []


class PluginManagerApp:
    def __init__(self, manager: PluginManager):
        host = manager.host
        if not isinstance(host, Host) or not callable(getattr(host, "auth_hook", None)):
            raise PluginContractRefusal("Plugin Manager REFUSES TO START: the Host supplies "
                                        "no auth hook (the manager never defaults to open)")
        self.manager, self.host = manager, host
        #: per-app secret; a session's CSRF token is HMAC(key, identity)
        self._csrf_key = secrets.token_bytes(32)

    # ---- CSRF ([CXC-PC-UI-HOST-HOOKS] csrf-defence, r18) ------------------- #
    def csrf_token(self, identity: str) -> str:
        return hmac.new(self._csrf_key, identity.encode("utf-8"), hashlib.sha256).hexdigest()

    @staticmethod
    def own_origin(environ: dict) -> str:
        scheme = environ.get("wsgi.url_scheme", "http")
        host = environ.get("HTTP_HOST")
        if not host:
            host = environ.get("SERVER_NAME", "")
            port = environ.get("SERVER_PORT", "")
            if port and port not in ("80", "443"):
                host = f"{host}:{port}"
        return f"{scheme}://{host}"

    def _csrf_check(self, environ: dict, form: "dict[str, str]", identity: str) -> None:
        """Refuse a state-changing request BEFORE any handler: a cross-site
        Origin, Sec-Fetch-Site cross-site, or a missing/mismatched token."""
        origin = environ.get("HTTP_ORIGIN")
        if origin is not None and origin != self.own_origin(environ):
            raise _Response("403 Forbidden", self._page(
                environ.get("SCRIPT_NAME", "").rstrip("/"), "Refused",
                "<p>Refused: the request came from another origin.</p>"))
        if environ.get("HTTP_SEC_FETCH_SITE") == "cross-site":
            raise _Response("403 Forbidden", self._page(
                environ.get("SCRIPT_NAME", "").rstrip("/"), "Refused",
                "<p>Refused: a cross-site request.</p>"))
        if not hmac.compare_digest(form.get("csrf", ""), self.csrf_token(identity)):
            raise _Response("403 Forbidden", self._page(
                environ.get("SCRIPT_NAME", "").rstrip("/"), "Refused",
                "<p>Refused: the form's CSRF token is missing or does not match. "
                "Reload the page and try again.</p>"))

    # ---- WSGI ------------------------------------------------------------- #
    def __call__(self, environ: dict, start_response: Callable) -> "list[bytes]":
        prefix = environ.get("SCRIPT_NAME", "").rstrip("/")
        try:
            identity = self.host.auth_hook(environ)
            if not identity:
                challenge = getattr(self.host, "auth_challenge", None)
                if challenge:   # e.g. HTTP Basic: the browser shows its native prompt
                    raise _Response("401 Unauthorized", self._page(
                        prefix, "Unauthorized", "<p>Not authorized.</p>"),
                        [("WWW-Authenticate", challenge)])
                raise _Response("403 Forbidden", self._page(prefix, "Forbidden",
                                                            "<p>Not authorized.</p>"))
            body = self._route(environ, prefix, identity)
            status, headers = "200 OK", []
        except _Response as r:
            status, body, headers = r.status, r.body, r.headers
        except KeyError as exc:
            status, headers = "400 Bad Request", []
            body = self._page(prefix, "Bad request", f"<p>missing form field {e(str(exc))}</p>")
        except PluginContractRefusal as exc:
            status, headers = "409 Conflict", []
            body = self._page(prefix, "Refused", f"<pre class='refusal'>{e(str(exc))}</pre>"
                              f"<p><a href='{e(prefix)}/'>back</a></p>")
        data = body.encode("utf-8")
        start_response(status, [("Content-Type", "text/html; charset=utf-8"),
                                ("Content-Length", str(len(data)))] + headers)
        return [data]

    def _route(self, environ: dict, prefix: str, identity: str) -> str:
        """The route table: which path and method reach which screen or manager
        call. Every branch that is more than one call is a ``_route`` helper below."""
        method, parts, lists, form = self._request_fields(environ)
        self._admit(environ, prefix, method, form, identity)   # nothing below runs if refused
        csrf = self.csrf_token(identity)
        if not parts and method == "GET":
            return self._index(prefix, csrf)
        if parts == ["consent"] and method == "GET":
            return self._consent_records(prefix)
        if len(parts) == 2 and parts[0] == "panel" and method == "GET":
            return self._panel(environ, prefix, identity, parts[1])
        if parts == ["install", "prepare"] and method == "POST":
            return self._consent_screen(prefix, self.manager.prepare_install(form["source"]),
                                        "install/decide", csrf)
        if parts == ["install", "decide"] and method == "POST":
            self._install_decide(prefix, identity, lists, form, csrf)
            self._redirect(prefix, "/")
        if len(parts) >= 3 and parts[0] == "plugin" and method == "POST":
            domain, op = parts[1], "/".join(parts[2:])
            m = self.manager
            if op == "enable":
                m.enable(domain, operator=identity)
            elif op == "disable":
                m.disable(domain, operator=identity)
            elif op in ("uninstall", "uninstall/prepare"):
                # 0.2: one click changes nothing; the 0.1 route renders the screen
                return self._uninstall_confirm_screen(prefix, domain, csrf)
            elif op == "uninstall/decide":
                self._uninstall_decide(prefix, domain, identity, lists, form)
            elif op == "configure":
                self._configure(m, domain, identity, form)
            elif op == "upgrade/prepare":
                return self._consent_screen(prefix, m.prepare_upgrade(form["source"]),
                                            f"plugin/{quote(domain)}/upgrade/decide", csrf)
            elif op == "upgrade/decide":
                self._upgrade_decide(m, prefix, domain, identity, lists, form, csrf)
            else:
                raise _Response("404 Not Found", self._page(prefix, "Not found", ""))
            self._redirect(prefix, f"/plugin/{quote(domain)}")
        if len(parts) == 2 and parts[0] == "plugin" and method == "GET":
            return self._detail(prefix, parts[1], csrf)
        raise _Response("404 Not Found", self._page(prefix, "Not found", ""))

    # ---- the steps of _route ---------------------------------------------- #
    def _request_fields(self, environ: dict) -> tuple:
        """The method, the path segments, and the form of a POST: every value of
        every key (``lists``) and the first value of each (``form``). Only a POST
        has its body read."""
        method = environ.get("REQUEST_METHOD", "GET")
        parts = [p for p in environ.get("PATH_INFO", "/").split("/") if p]
        lists = self._form_lists(environ) if method == "POST" else {}
        form = {k: v[0] for k, v in lists.items()}
        return method, parts, lists, form

    def _admit(self, environ: dict, prefix: str, method: str, form: "dict[str, str]",
               identity: str) -> None:
        """The checks every request passes BEFORE any route is looked at: a POST
        passes the cross-site checks, and any method but GET and POST is refused."""
        if method == "POST":
            self._csrf_check(environ, form, identity)   # nothing below runs if refused
        elif method != "GET":
            raise _Response("405 Method Not Allowed", self._page(prefix, "Not allowed", ""))

    def _panel(self, environ: dict, prefix: str, identity: str, slug: str) -> str:
        """The host's extra panel with this slug (the first, when two share it)."""
        for panel in self.host.extra_panels():
            if panel.slug == slug:
                return self._page(prefix, panel.title, panel.render(environ, identity))
        raise _Response("404 Not Found", self._page(prefix, "Not found", ""))

    def _install_decide(self, prefix: str, identity: str, lists: "dict[str, list[str]]",
                        form: "dict[str, str]", csrf: str) -> None:
        """The answer to the install consent screen: install on an accept, record
        the decline otherwise. Returns only after an install."""
        accepted = self._accepted(lists)
        if not accepted:
            # [R4 clarification] a refuse on the GATED consent screen is a consent
            # decision by a person who saw the page: record_decline writes one
            # `refused` consent line and no lifecycle entry
            self._refuse_gated(self.manager.prepare_install(form["source"]),
                               form["sha256"], identity)       # raises ConsentDenied
        try:
            self.manager.install(form["source"], consented_sha256=form["sha256"],
                                 operator=identity, accepted=accepted,
                                 consented_eula_sha256=form.get("eula_sha256") or None,
                                 acknowledged_warnings=self._acks(lists, form, accepted))
        except WarningAckRefused as exc:
            self._ack_refused(prefix, exc, self.manager.prepare_install, form["source"],
                              "install/decide", csrf)

    def _uninstall_decide(self, prefix: str, domain: str, identity: str,
                          lists: "dict[str, list[str]]", form: "dict[str, str]") -> None:
        """The answer to the uninstall confirm screen; always leaves by a redirect:
        to the index after an uninstall, to the plug-in's page otherwise."""
        if lists.get("decision", []) != ["confirm"]:   # cancel, missing, unknown,
            self._redirect(prefix, f"/plugin/{quote(domain)}")   # or repeated
        self._uninstall_confirmed(domain, form, lists.get("data", []) == ["delete"],
                                  identity)
        self._redirect(prefix, "/")

    @staticmethod
    def _configure(m: PluginManager, domain: str, identity: str,
                   form: "dict[str, str]") -> None:
        """Store the ``config`` field, parsed as JSON (``{}`` when it is missing)."""
        import json
        try:
            cfg = json.loads(form.get("config", "{}"))
        except ValueError as exc:
            raise PluginContractRefusal(f"config is not JSON: {exc}")
        m.configure(domain, cfg, operator=identity)

    def _upgrade_decide(self, m: PluginManager, prefix: str, domain: str, identity: str,
                        lists: "dict[str, list[str]]", form: "dict[str, str]",
                        csrf: str) -> None:
        """The answer to the upgrade consent screen. A refuse of a gated screen
        records the decline; every other answer goes to the manager, which stops
        an upgrade that was not accepted."""
        accepted = self._accepted(lists)
        if not accepted:
            p = m.prepare_upgrade(form["source"])
            if p.gate:               # [R4 clarification] the gated refuse
                self._refuse_gated(p, form["sha256"], identity)   # raises
        try:
            m.upgrade(form["source"], consented_sha256=form["sha256"],
                      operator=identity, accepted=accepted,
                      consented_eula_sha256=form.get("eula_sha256") or None,
                      acknowledged_warnings=self._acks(lists, form, accepted))
        except OperatorDeclined:     # a cancel is not a failure
            pass
        except WarningAckRefused as exc:
            self._ack_refused(prefix, exc, m.prepare_upgrade, form["source"],
                              f"plugin/{quote(domain)}/upgrade/decide", csrf)

    # ---- helpers ---------------------------------------------------------- #
    def _ack_refused(self, prefix: str, exc: WarningAckRefused, prepare, source: str,
                     action: str, csrf: str) -> None:
        """The 409 page for an accept with a warning unticked: the consent screen
        again, with each unticked warning NAMED ([CXC-PC-V03-WARNING-ACK] verify-human;
        [CXC-PC-V03-RULING-REFUSE-BEFORE-GATE]). Never a 2xx; nothing was written."""
        try:
            prompt = prepare(source)
            titles = {w.key: w.title for w in prompt.content.warnings}
            named = "".join(
                f"<li class='unticked'>{e(titles.get(k, k))} ({e(k)})</li>" for k in exc.keys)
            banner = (f"<div class='refusal'><p>Not accepted: "
                      f"{e('every warning needs its own box ticked')}. Unticked:</p>"
                      f"<ul class='unticked'>{named}</ul><pre>{e(str(exc))}</pre></div>")
            body = self._consent_screen(prefix, prompt, action, csrf)
            body = body.replace("</h1>", "</h1>" + banner, 1)
        except PluginContractRefusal:
            body = self._page(prefix, "Refused", f"<pre class='refusal'>{e(str(exc))}</pre>"
                              f"<p><a href='{e(prefix)}/'>back</a></p>")
        raise _Response("409 Conflict", body)

    def _refuse_gated(self, prompt: ConsentPrompt, shown_sha256: str, identity: str) -> None:
        """The refuse of a screen that needed the gate: ``record_decline`` for the
        prompt just prepared, after checking it is the package that was shown."""
        if prompt.manifest_sha256 != shown_sha256:
            raise PluginContractRefusal(
                f"refuse REFUSED: the package changed since the screen was shown "
                f"(shown {shown_sha256}, now {prompt.manifest_sha256})")
        self.manager.record_decline(prompt, decided_by=identity)
        # the response is the one the gated refuse always had (a 409 refusal page)
        raise ConsentDenied(f"{prompt.kind} of {prompt.manifest.domain!r} "
                            f"{prompt.manifest.version} REFUSED by the operator "
                            f"(decided_by {identity!r}); nothing changed")

    @staticmethod
    def _accepted(lists: "dict[str, list[str]]") -> bool:
        """[CXC-PC-V03-REFUSE-ALWAYS-STOPS] rule (5): accepted only when
        ``decision`` is exactly one value and it is ``accept`` or ``upgrade``; a
        missing, repeated, ``cancel``, ``refuse`` or unknown value is not."""
        d = lists.get("decision", [])
        return len(d) == 1 and d[0] in ("accept", "upgrade")

    @staticmethod
    def _acks(lists: "dict[str, list[str]]", form: "dict[str, str]",
              accepted: bool) -> "dict[str, str] | None":
        """The ``acknowledged_warnings`` mapping of an accept: each ticked ``ack``
        box (value ``<source>:<id>``) with the digest the page carried for it. A
        refuse or cancel passes none ([CXC-PC-V03-WARNING-ACK] rule (2))."""
        if not accepted:
            return None
        return {k: form.get(f"wsha:{k}", "") for k in lists.get("ack", [])}

    @staticmethod
    def _form(environ: dict) -> "dict[str, str]":
        return {k: v[0] for k, v in PluginManagerApp._form_lists(environ).items()}

    @staticmethod
    def _form_lists(environ: dict) -> "dict[str, list[str]]":
        """Every value of every form key (a repeated key keeps all its values)."""
        try:
            n = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            n = 0
        raw = environ["wsgi.input"].read(n).decode("utf-8") if n else ""
        return parse_qs(raw, keep_blank_values=True)

    @staticmethod
    def _redirect(prefix: str, path: str) -> None:
        raise _Response("303 See Other", "", [("Location", f"{prefix}{path}")])

    def _page(self, prefix: str, title: str, body: str) -> str:
        nav = (f"<nav><a href='{e(prefix)}/'>plug-ins</a> | "
               f"<a href='{e(prefix)}/consent'>consent records</a>")
        for panel in self.host.extra_panels():
            nav += f" | <a href='{e(prefix)}/panel/{e(quote(panel.slug))}'>{e(panel.title)}</a>"
        nav += "</nav>"
        return (f"<!doctype html><html><head><meta charset='utf-8'><title>{e(title)}</title>"
                f"</head><body><h1 style='white-space:pre-wrap'>{e(title)}</h1>{nav}{body}"
                f"<footer>host {e(self.host.name)}, contract {e(HOST_CONTRACT)}</footer>"
                f"</body></html>")

    def _plugin_row(self, prefix: str, domain: str) -> str:
        rec = self.manager.record(domain) or {}
        cells = [f"<a href='{e(prefix)}/plugin/{e(quote(domain))}'>{e(domain)}</a>",
                 e(str(rec.get("version", rec.get("last_version", "")))),
                 e(self.manager.state(domain)), e(self.manager.status(domain))]
        cells.append(AUTO_UPGRADE_SWITCH)   # the auto-upgrade switch is pending a decision: delete this line to hide it
        return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"

    @staticmethod
    def _csrf_input(csrf: str) -> str:
        return f"<input type='hidden' name='csrf' value='{e(csrf)}'>"

    def _index(self, prefix: str, csrf: str) -> str:
        rows = "".join(self._plugin_row(prefix, d) for d in self.manager.installs.domains())
        # 0.2: from install_log_findings() and no other source; nothing when none
        findings = self.manager.install_log_findings()
        found = ("<h2>Install log findings</h2><ul class='install-log-findings'>"
                 + "".join(f"<li>{e(f.message)}</li>" for f in findings) + "</ul>"
                 if findings else "")
        # (0.5) [CXC-PC-V05-EXPOSURE-WIDENING] rule (2): shown as the install-log findings are,
        # nothing when none (always none on a loopback host); report only
        ux = self.manager.ui_exposure_findings()
        found += ("<h2>UI exposure findings</h2><ul class='ui-exposure-findings'>"
                  + "".join(f"<li>{e(f.message)}</li>" for f in ux) + "</ul>" if ux else "")
        body = (f"{found}<table><tr><th>plug-in</th><th>version</th><th>state</th><th>status</th>"
                f"<th>upgrades</th></tr>{rows}</table>"
                f"<form method='post' action='{e(prefix)}/install/prepare'>"
                f"{self._csrf_input(csrf)}<label>package (directory or wheel) <input name='source'></label> "
                f"<button>review install</button></form>")
        return self._page(prefix, "Plugin Manager", body)

    def _detail(self, prefix: str, domain: str, csrf: str) -> str:
        m = self.manager
        rec = m.record(domain)
        if rec is None:
            raise _Response("404 Not Found", self._page(prefix, "Not found", ""))
        base = f"{e(prefix)}/plugin/{e(quote(domain))}"
        import json
        cfg = e(json.dumps(m.configs.get(domain)))
        may_not_embed = "true" if (rec.get("manifest") or {}).get("may_not_embed") is True else "false"
        ui = (rec.get("manifest") or {}).get("ui")
        if isinstance(ui, dict):
            ui_text = "; ".join(
                f"{k}: {json.dumps(ui[k])}" if k in ui else f"{k}: none declared"
                for k in ("port_arg", "ui_path", "health_path"))
        else:
            ui_text = "none declared"

        def button(op: str, label: str) -> str:
            return (f"<form method='post' action='{base}/{op}'>{self._csrf_input(csrf)}"
                    f"<button>{label}</button></form>")
        body = (f"<p>state: {e(m.state(domain))}; status: {e(m.status(domain))}; "
                f"runs as: {e(str(rec.get('runs_as', '')))}</p>"
                # (0.4) [CXC-PC-V04-MAY-NOT-EMBED] rule (7): shown, never verified
                f"<p class='may-not-embed'>may not embed: {e(may_not_embed)}</p>"
                # (0.5) [CXC-PC-V05-UI] rule (11): the declared ui, shown, never verified
                f"<p class='ui'>ui: {e(ui_text)}</p>"
                + button("enable", "enable") + button("disable", "disable")
                + button("uninstall/prepare", "uninstall")
                + f"<form method='post' action='{base}/configure'>{self._csrf_input(csrf)}"
                  f"<textarea name='config'>"
                  f"{cfg}</textarea><button>save config</button></form>"
                + f"<form method='post' action='{base}/upgrade/prepare'>{self._csrf_input(csrf)}"
                  f"<label>new package "
                  f"<input name='source'></label><button>review upgrade</button></form>")
        return self._page(prefix, f"Plug-in {domain}", body)

    def _consent_screen(self, prefix: str, prompt: ConsentPrompt, action: str,
                        csrf: str) -> str:
        c: ConsentContent = prompt.content
        def item(ln) -> str:
            if ln.kind == "heading":        # the permissions heading, shown once
                return f"<li class='permissions-heading'><strong>{e(ln.value)}</strong></li>"
            if ln.kind == "advisory":       # (0.3) a grant-bearing config advisory
                return f"<li class='advisory'>{e(ln.value)}</li>"
            body = e(ln.value) if ln.kind == "permission" else f"{e(ln.label)}: {e(ln.value)}"
            return (f"<li class='{'added' if ln.added else ''}'>"
                    + ("<strong>ADDED</strong> " if ln.added else "") + f"{body}</li>")
        items = "".join(item(ln) for ln in c.lines)
        hidden = (self._csrf_input(csrf)
                  + f"<input type='hidden' name='source' value='{e(prompt.source)}'>"
                  f"<input type='hidden' name='sha256' value='{e(prompt.manifest_sha256)}'>"
                  + (f"<input type='hidden' name='eula_sha256' value='{e(c.eula.sha256)}'>"
                     if c.eula is not None else ""))
        # (0.3) the screen the operator answers: an upgrade that needs no gate says
        # "Upgrade" and "Cancel"; a gated one keeps accept and refuse
        buttons = ((("accept", "Accept"), ("refuse", "Refuse")) if prompt.gate
                   else (("upgrade", "Upgrade"), ("cancel", "Cancel")))
        # (0.3) each warning has its own box in the ACCEPT form, with its digest
        acks, digests = "", ""
        if prompt.gate and c.warnings:
            digests = "".join(
                f"<input type='hidden' name='{e('wsha:' + w.key)}' value='{w.sha256}'>"
                for w in c.warnings)
            acks = "".join(
                f"<label class='ack'><input type='checkbox' name='ack' value='{e(w.key)}'> "
                f"I acknowledge: {e(w.title)} ({e(w.label)})</label> " for w in c.warnings)
        decide = "".join(
            f"<form method='post' action='{e(prefix)}/{action}'>{hidden}"
            + (digests + acks if v in ("accept",) else "")
            + f"<input type='hidden' name='decision' value='{v}'><button>{label}</button></form>"
            for v, label in buttons)
        note = ("<p class='widens'>This upgrade WIDENS what the plug-in may do; the ADDED "
                "items need your consent.</p>" if c.widens else "")
        # [CXC-PC-CONSENT-CONTENT] dialog-title (r21): the shared renderer's title
        return self._page(prefix, c.title, f"<p>{e(prompt.kind)} {e(c.domain)} "
                          f"{e(c.version)}</p>{note}<ul>{items}</ul>{self._eula_block(c)}"
                          f"{self._warnings_block(c)}"
                          f"<p>manifest_sha256 {e(prompt.manifest_sha256)}</p>{decide}")

    @staticmethod
    def _warnings_block(c: ConsentContent) -> str:
        """[CXC-PC-V03-WARNINGS] rule (6): each warning with its title and its
        text verbatim (escaped, nothing else done to it), after the EULA block,
        the plug-in's in declared order and then the host's, each labelled."""
        if not c.warnings:
            return ""
        return "".join(
            f"<section class='warning {w.source}'><h2>{e(w.title)}</h2>"
            f"<p class='label'>{e(w.label)}</p><pre>{e(w.text)}</pre></section>"
            for w in c.warnings)

    @staticmethod
    def _eula_block(c: ConsentContent) -> str:
        """[CXC-PC-V02-EULA-DISPLAY] (3): the declared EULA, in full, inside a
        <pre> with HTML escaping and nothing else done to it, then its hash
        line; on a re-consent with a changed EULA, marked ADDED with "EULA
        changed" ([CXC-PC-V02-EULA-RECONSENT] screen). Empty when none."""
        if c.eula is None:
            return ""
        changed = (f"<p class='added'><strong>ADDED</strong> {e(EULA_CHANGED)}</p>"
                   if c.eula_changed else "")
        return (f"<section class='eula{' added' if c.eula_changed else ''}'>"
                f"<h2>{e(EULA_HEADING)}</h2>{changed}<pre>{e(c.eula.text)}</pre>"
                f"<p>EULA sha256: {e(c.eula.sha256)}</p></section>")

    # ---- 0.2: the uninstall confirm ([CXC-PC-V02-UNINSTALL-CONFIRM]) ------- #
    def _uninstall_confirm_screen(self, prefix: str, domain: str, csrf: str) -> str:
        """What will be removed; changes nothing. A state in which uninstall is
        refused raises the existing transition refusal."""
        m = self.manager
        m._check("uninstall", domain)
        rec = m.record(domain)
        topics = [ns for ns, typ in Manifest(rec["manifest"]).publishes if typ == "STATE"]
        lines = ([f"removes the installed code of {domain}",
                  f"removes the stored config of {domain}"]
                 + ([f"clears retained topic {ns} (tombstone)" for ns in topics]
                    or ["no retained topics to clear"])
                 + ["keeps the consent records and the install history"])
        items = "".join(f"<li>{e(t)}</li>" for t in lines)
        form = (f"<form method='post' action='{e(prefix)}/plugin/{e(quote(domain))}"
                f"/uninstall/decide'>{self._csrf_input(csrf)}"
                f"<input type='hidden' name='sha256' value='{e(rec['manifest_sha256'])}'>"
                f"<input type='hidden' name='version' value='{e(rec['version'])}'>"
                + self._data_choice(domain) +
                "<button name='decision' value='cancel'>cancel</button>"
                "<button name='decision' value='confirm'>confirm uninstall</button></form>")
        title = f"Uninstall {rec['manifest']['name']} {rec['version']}?"
        return self._page(prefix, title, f"<ul class='uninstall-effects'>{items}</ul>{form}")

    def _data_choice(self, domain: str) -> str:
        """[CXC-PC-V03-UNINSTALL-DATA-CHOICE] rule (3): the choice ``data``, keep
        first and set by default, and a line naming the folder relative to the
        state root. Never a list item, so the 0.2 effect lines are unchanged."""
        folder = os.path.abspath(self.manager._data_folder(domain))
        root = os.path.abspath(self.host.state_root)
        rel = os.path.relpath(folder, root) if folder.startswith(root + os.sep) else None
        where = (f"the data folder <code>{e(rel)}</code> (relative to the state root)"
                 if rel is not None else "the data folder (outside the state root: delete "
                 "would be refused)")
        exists = os.path.lexists(folder)
        return (f"<p class='data-folder'>Plug-in data: {where}"
                f"{'' if exists else ' does not exist'}.</p>"
                "<fieldset class='data-choice'><legend>Its data</legend>"
                "<label><input type='radio' name='data' value='keep' checked> "
                "keep the data folder</label> "
                "<label><input type='radio' name='data' value='delete'> "
                "delete the data folder</label></fieldset>")

    def _uninstall_confirmed(self, domain: str, form: "dict[str, str]",
                             delete_data: bool = False, operator: "str | None" = None) -> None:
        """[CXC-PC-V02-UNINSTALL-CONFIRM-BINDING]: uninstall only the install
        that was shown (same version and manifest_sha256); a state change that
        still allows uninstall is not stale."""
        m = self.manager
        with m._lock(domain):
            for key in ("sha256", "version"):
                if key not in form:
                    raise PluginContractRefusal(
                        f"uninstall confirm is stale: {domain}: the confirm form is "
                        f"missing the field {key}")
            m._check("uninstall", domain)
            rec = m.record(domain)
            if (rec["version"], rec["manifest_sha256"]) != (form["version"], form["sha256"]):
                raise PluginContractRefusal(
                    f"uninstall confirm is stale: {domain} changed since the screen was "
                    f"shown (shown {form['version']} {form['sha256']}, now {rec['version']} "
                    f"{rec['manifest_sha256']})")
            m.uninstall(domain, delete_data=delete_data, operator=operator)

    def _consent_records(self, prefix: str) -> str:
        # (0.2) [CXC-PC-V02-EULA-HASH-RECORD] verify-human: the EULA digest beside
        # a record made with a EULA, nothing for a record made without
        rows = "".join(
            "<tr>" + "".join(f"<td>{e(str(v))}</td>" for v in (
                r.domain, r.version, r.decision, r.decided_by, r.decided_at, r.host,
                ", ".join(r.granted), r.eula_sha256 or "")) + "</tr>"
            for r in self.manager.consent.records())
        return self._page(prefix, "Consent records",
                          "<table><tr><th>plug-in</th><th>version</th><th>decision</th>"
                          "<th>decided by</th><th>decided at</th><th>host</th>"
                          f"<th>granted</th><th>EULA sha256</th></tr>{rows}</table>")


def make_app(manager: PluginManager) -> PluginManagerApp:
    return PluginManagerApp(manager)
