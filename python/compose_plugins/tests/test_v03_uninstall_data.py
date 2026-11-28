"""Contract 0.3: the keep-or-delete choice for the plug-in's data folder
([CXC-PC-V03-UNINSTALL-DATA-CHOICE], [CXC-PC-V03-T-UNINSTALL-DATA],
[CXC-PC-V03-RULING-DATA-FOLDER]).
"""
from __future__ import annotations

import os
from html.parser import HTMLParser
from pathlib import Path

import pytest

from v03_helpers import (
    D, consent_lines, do_install, log_lines, make03, pkg, read_jsonl, sha, tree_state, web_app,
    wsgi,
)


def _setup(tmp_path, *, enable=False):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "ud"))
    if enable:
        pm.enable(D, operator="o")
    return host, pm


def _data(host, with_link_to=None):
    d = host.data_dir(D)
    d.mkdir(parents=True)
    (d / "file.txt").write_text("keep me")
    (d / "sub").mkdir()
    (d / "sub" / "deep.txt").write_text("deep")
    if with_link_to is not None:
        os.symlink(with_link_to, d / "link-out")
    return d


def _outside(tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "canary.txt").write_text("CANARY")
    return out


def _tree(d):
    return {p.relative_to(d).as_posix(): (p.read_bytes() if p.is_file() and not p.is_symlink()
                                         else None) for p in sorted(Path(d).rglob("*"))}


def test_CXC_PC_V03_RULING_DATA_FOLDER_default_is_state_root_data_domain(tmp_path):
    host, pm = _setup(tmp_path)
    assert host.data_dir(D) == Path(host.state_root) / "data" / D
    # the library creates nothing in it: it does not exist after install
    assert not host.data_dir(D).exists()


def test_CXC_PC_V03_T_UNINSTALL_DATA_keep_is_the_default(tmp_path):
    host, pm = _setup(tmp_path)
    d = _data(host)
    before = _tree(d)
    pm.uninstall(D, operator="o")
    assert pm.state(D) == "uninstalled" and _tree(d) == before
    assert log_lines(pm)[-1]["data"] == "kept"


def test_CXC_PC_V03_T_UNINSTALL_DATA_delete_removes_exactly_the_folder(tmp_path):
    host, pm = _setup(tmp_path, enable=True)
    out = _outside(tmp_path)
    d = _data(host, with_link_to=out)
    other = host.data_dir("other")
    other.mkdir(parents=True)
    (other / "x").write_text("another plug-in's data")
    pm.uninstall(D, delete_data=True, operator="o")
    assert not d.exists() and pm.state(D) == "uninstalled"
    assert (out / "canary.txt").read_text() == "CANARY"        # a link inside is never followed
    assert (other / "x").exists()                              # only that exact path
    assert (Path(host.state_root) / "data").is_dir()
    assert log_lines(pm)[-1]["data"] == "deleted"
    assert len(consent_lines(pm)) == 1                         # the consent records are kept


def test_CXC_PC_V03_T_UNINSTALL_DATA_no_folder_records_none(tmp_path):
    host, pm = _setup(tmp_path)
    pm.uninstall(D, delete_data=True, operator="o")
    assert log_lines(pm)[-1]["data"] == "none" and pm.state(D) == "uninstalled"
    host2, pm2 = _setup(tmp_path / "k")
    pm2.uninstall(D)
    assert log_lines(pm2)[-1]["data"] == "none"


def _refused_case(tmp_path, make_folder, word):
    from compose_plugins.errors import PluginContractRefusal
    host, pm = _setup(tmp_path, enable=True)
    out = _outside(tmp_path)
    folder = make_folder(host, out)
    before = (tree_state(pm), len(log_lines(pm)), _tree(out), len(consent_lines(pm)))
    with pytest.raises(PluginContractRefusal) as ei:
        pm.uninstall(D, delete_data=True, operator="o")
    text = str(ei.value)
    print(text)
    assert str(folder) in text and word in text         # names the data folder and the reason
    assert (tree_state(pm), len(log_lines(pm)), _tree(out), len(consent_lines(pm))) == before
    assert pm.state(D) == "enabled" and (out / "canary.txt").read_text() == "CANARY"
    return host, pm, out


def test_CXC_PC_V03_T_UNINSTALL_DATA_symlink_folder_refuses_the_whole_uninstall(tmp_path):
    def make(host, out):
        d = host.data_dir(D)
        d.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(out, d)
        return d
    _refused_case(tmp_path, make, "symlink")


def test_CXC_PC_V03_T_UNINSTALL_DATA_symlink_in_an_inner_component_refuses(tmp_path):
    from compose_plugins.host import Host
    host, pm = make03(tmp_path)
    out = _outside(tmp_path)
    (out / D).mkdir()
    os.symlink(out, Path(host.state_root) / "data")           # <state>/data -> outside
    host2, pm2 = host, pm
    do_install(pm, pkg(tmp_path, "ud2"))
    from compose_plugins.errors import PluginContractRefusal
    n = len(log_lines(pm))
    with pytest.raises(PluginContractRefusal) as ei:
        pm.uninstall(D, delete_data=True, operator="o")
    assert "symlink" in str(ei.value) and str(host.data_dir(D)) in str(ei.value)
    assert len(log_lines(pm)) == n and pm.state(D) == "installed"


def test_CXC_PC_V03_T_UNINSTALL_DATA_not_a_directory_and_outside_and_protected(tmp_path):
    from compose_plugins.errors import PluginContractRefusal
    # a plain file where the folder should be
    host, pm = _setup(tmp_path / "a")
    f = host.data_dir(D)
    f.parent.mkdir(parents=True)
    f.write_text("i am a file")
    with pytest.raises(PluginContractRefusal) as ei:
        pm.uninstall(D, delete_data=True)
    assert "not a directory" in str(ei.value) and f.read_text() == "i am a file"
    # a host whose data_dir points outside the state root
    outside = _outside(tmp_path)
    host, pm = _setup(tmp_path / "b")
    host.data_dir = lambda domain: outside
    with pytest.raises(PluginContractRefusal) as ei:
        pm.uninstall(D, delete_data=True)
    assert "not inside" in str(ei.value) and (outside / "canary.txt").exists()
    # the state root itself, the install root, the config store, each store file
    for name, picker in (
            ("state root", lambda h: Path(h.state_root)),
            ("install root", lambda h: h.install_root),
            ("config store", lambda h: Path(h.state_root) / "config"),
            ("installs.json", lambda h: Path(h.state_root) / "installs.json"),
            ("installs.jsonl", lambda h: Path(h.state_root) / "installs.jsonl"),
            ("consent.jsonl", lambda h: Path(h.state_root) / "consent.jsonl"),
            ("the installed code", lambda h: h.install_root / D)):
        host, pm = _setup(tmp_path / name.replace(" ", "_"))
        host.data_dir = lambda domain, h=host, pick=picker: pick(h)
        n = len(log_lines(pm))
        with pytest.raises(PluginContractRefusal):
            pm.uninstall(D, delete_data=True)
        assert len(log_lines(pm)) == n and pm.state(D) == "installed", name
        assert (Path(host.state_root) / "installs.json").exists(), name
        assert (host.install_root / D).exists(), name


def test_CXC_PC_V03_T_UNINSTALL_DATA_a_folder_that_contains_the_install_root(tmp_path):
    from compose_plugins.errors import PluginContractRefusal
    host, pm = _setup(tmp_path)
    host.data_dir = lambda domain: Path(host.state_root) / "installed" / ".."  # the state root
    with pytest.raises(PluginContractRefusal):
        pm.uninstall(D, delete_data=True)
    assert (host.install_root / D).exists()


def test_CXC_PC_V03_T_UNINSTALL_DATA_failed_staging_leaves_an_abort(tmp_path, monkeypatch):
    """(0.3 r27) the data folder is renamed to a staging name BEFORE anything else
    changes ([CXC-PC-V03-RULING-DATA-DELETE-ORDER]); when that step fails the uninstall
    aborts and the data stays."""
    host, pm = _setup(tmp_path)
    d = _data(host)
    real = os.rename

    def selective(a, b, *x, **k):
        if Path(a) == d:
            raise OSError("cannot rename")
        return real(a, b, *x, **k)
    monkeypatch.setattr(os, "rename", selective)
    n = len(log_lines(pm))
    with pytest.raises(OSError):
        pm.uninstall(D, delete_data=True, operator="o")
    new = log_lines(pm)[n:]
    assert [e["event"] for e in new] == ["uninstall", "abort"]
    assert new[0]["data"] == "deleted" and new[1]["reason"] == "OSError"
    assert d.exists()                                    # the data was not lost on a failure
    assert pm.state(D) == "installed"                    # the snapshot was never written


# ---- the web confirm screen ---------------------------------------------------- #
class _Screen(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.radios, self.items, self._li, self.text = [], [], None, ""
        self.buttons, self.hidden = [], {}
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("type") == "radio":
            self.radios.append((a["name"], a["value"], "checked" in a))
        if tag == "input" and a.get("type") == "hidden":
            self.hidden[a["name"]] = a.get("value", "")
        if tag == "button":
            self.buttons.append((a.get("name"), a.get("value")))
        if tag == "li":
            self._li = ""

    def handle_data(self, d):
        self.text += d
        if self._li is not None:
            self._li += d

    def handle_endtag(self, tag):
        if tag == "li" and self._li is not None:
            self.items.append(self._li)
            self._li = None


def test_CXC_PC_V03_T_UNINSTALL_DATA_web_screen_and_confirm(tmp_path):
    host, pm, app = web_app(tmp_path)
    do_install(pm, pkg(tmp_path, "wd"))
    d = _data(host)
    st, hd, page = wsgi(app, "/pm", f"/plugin/{D}/uninstall/prepare", "POST")
    assert st == "200 OK", page
    s = _Screen(page)
    assert s.radios == [("data", "keep", True), ("data", "delete", False)]   # keep first, default
    assert f"data/{D}" in s.text and "relative to the state root" in s.text
    assert not any("data" in i for i in s.items)           # the 0.2 effect lines are unchanged
    assert s.buttons == [("decision", "cancel"), ("decision", "confirm")]
    form = {k: v for k, v in s.hidden.items()}
    # a confirm with no data field keeps; so does a repeated or unknown value
    st, hd, _ = wsgi(app, "/pm", f"/plugin/{D}/uninstall/decide", "POST", form,
                     pairs=[("decision", "confirm"), ("data", "delete"), ("data", "delete")])
    assert st == "303 See Other" and d.exists() and log_lines(pm)[-1]["data"] == "kept"
    # a second plug-in install: delete only when the single value is exactly delete
    for pairs, keeps in (([("data", "DELETE")], True), ([("data", "keep"), ("data", "delete")],
                                                         True), ([], True), ([("data", "delete")],
                                                                           False)):
        do_install(pm, pkg(tmp_path, f"wd-{len(pairs)}-{keeps}"))
        d.mkdir(exist_ok=True)
        (d / "again.txt").write_text("x")
        st, hd, page = wsgi(app, "/pm", f"/plugin/{D}/uninstall/prepare", "POST")
        form = _Screen(page).hidden
        wsgi(app, "/pm", f"/plugin/{D}/uninstall/decide", "POST", form,
             pairs=[("decision", "confirm"), *pairs])
        assert d.exists() == keeps, pairs
        assert log_lines(pm)[-1]["data"] == ("kept" if keeps else "deleted")
    # the operator is the authenticated identity
    assert log_lines(pm)[-1]["operator"] == "op"


def test_CXC_PC_V03_T_UNINSTALL_DATA_a_stale_confirm_is_refused_before_the_choice_is_read(
        tmp_path):
    host, pm, app = web_app(tmp_path)
    do_install(pm, pkg(tmp_path, "st"))
    d = _data(host)
    st, hd, page = wsgi(app, "", f"/plugin/{D}/uninstall/prepare", "POST")
    form = _Screen(page).hidden
    form["sha256"] = "0" * 64                                # not the install that was shown
    st, hd, page = wsgi(app, "", f"/plugin/{D}/uninstall/decide", "POST", form,
                        pairs=[("decision", "confirm"), ("data", "delete")])
    assert st == "409 Conflict" and "stale" in page
    assert d.exists() and pm.state(D) == "installed"
