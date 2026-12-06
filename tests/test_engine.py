"""Engine tests against a fake Hyprland. Run: python3 -m unittest discover tests

Nothing here touches the real Hyprland, browsers or config: hyprctl calls,
the config path, the runtime directory and the browser list are all replaced.
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import stat
import struct
import sys
import tempfile
import time
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout

_REAL_TIME = time.time
_REAL_SLEEP = time.sleep
_REAL_MONOTONIC = time.monotonic

ENGINE = os.path.join(os.path.dirname(__file__), "..", "bin", "spacekeeper")


def load_engine():
    loader = importlib.machinery.SourceFileLoader("spacekeeper_engine", ENGINE)
    spec = importlib.util.spec_from_loader("spacekeeper_engine", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FakeHyprland:
    """Workspaces by id, each with a list of windows (class names).
    refuse: (src, dst) renumbers that change_id silently doesn't do."""

    def __init__(self, workspaces):
        self.ws = {wid: list(wins) for wid, wins in workspaces.items()}
        self.refuse = set()
        self.addr = {}

    def hypr(self, *args):
        if args[:1] == ("workspaces",):
            return json.dumps([{"id": wid, "windows": len(w)} for wid, w in self.ws.items()])
        if args[:1] == ("clients",):
            out = []
            for wid, wins in self.ws.items():
                for i, cls in enumerate(wins):
                    addr = self.addr.setdefault((cls, id(wins), i), f"0x{len(self.addr) + 1:04x}")
                    out.append({"address": addr, "class": cls, "title": cls, "pid": os.getpid(),
                                "workspace": {"id": wid, "name": str(wid)}, "grouped": [], "at": [i * 10, 0]})
            return json.dumps(out)
        return ""

    def dispatch(self, expr):
        m = re.search(r'change_id\(\{ workspace = "(\d+)", id = (\d+) \}\)', expr)
        if m:
            src, dst = int(m.group(1)), int(m.group(2))
            if (src, dst) in self.refuse or src not in self.ws or dst in self.ws:
                return
            self.ws[dst] = self.ws.pop(src)

    def where(self, cls):
        return sorted(wid for wid, wins in self.ws.items() if cls in wins)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name
        self.sk = load_engine()
        self.sk.CONFIG = os.path.join(self.tmp.name, "spacekeeper.toml")
        self.sk.BROWSERS = {}
        self.sk.browser_policy_dirs = lambda bname: []
        self.sk.blocks = lambda: [(0, "eDP-1", "Laptop")]
        self.sk.time.sleep = lambda s: None

    def tearDown(self):
        time.time = _REAL_TIME
        time.sleep = _REAL_SLEEP
        self.tmp.cleanup()

    def use(self, fake):
        self.sk.hypr = fake.hypr
        self.sk.dispatch = fake.dispatch
        return fake

    def write(self, text):
        with open(self.sk.CONFIG, "w") as f:
            f.write(text)

    def config(self):
        with open(self.sk.CONFIG, "rb") as f:
            return tomllib.load(f)

    def run_cli(self, *argv):
        old = sys.argv
        sys.argv = ["spacekeeper", *argv]
        out, err = io.StringIO(), io.StringIO()
        code = 0
        try:
            with redirect_stdout(out), redirect_stderr(err):
                self.sk.main()
        except SystemExit as e:
            code = e.code or 0
        finally:
            sys.argv = old
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def space(name, ws, cls, new=False):
        return (f"[[space]]\nname = '{name}'\nworkspace = {ws}\n\n  [[space.group]]\n  name = '{name}'\n\n"
                f"    [[space.group.window]]\n    app = '{cls}'\n    class = '^{cls}$'\n"
                + ("    new = true\n" if new else "") + "\n")

    # ------------------------------------------------------------- config

    def test_round_trip_keeps_unknown_keys_and_odd_strings(self):
        self.write(
            "[settings]\nopen_at_login = true\ncustom = 'x'\n\n"
            "[[space]]\nname = \"It's \\\"quoted\\\"\"\nworkspace = 2\nnote = 'work laptop only'\n"
            "tags = ['a', 'b']\n\n  [[space.group]]\n  name = 'G'\n  colour = 'blue'\n\n"
            "    [[space.group.window]]\n    app = 'foot'\n    class = '^foot\\\\d$'\n    \"odd key\" = 1\n")
        before = self.config()
        self.sk.save(self.sk.load())
        after = self.config()
        after["settings"].pop("follow_pinned")  # a default the writer adds
        self.assertEqual(before, after)

    def test_save_never_removes_config_and_backups_are_unique(self):
        self.write(self.space("A", 1, "foot"))
        cfg = self.sk.load()
        for i in range(3):
            cfg["spaces"][0]["name"] = f"A{i}"
            self.sk.save(cfg)
        baks = [f for f in os.listdir(self.tmp.name) if ".bak." in f]
        self.assertEqual(len(baks), 3, "two saves in one second must not share a backup")
        self.assertTrue(os.path.exists(self.sk.CONFIG))
        for i in range(15):
            cfg["spaces"][0]["name"] = f"B{i}"
            self.sk.save(cfg)
        self.assertLessEqual(len([f for f in os.listdir(self.tmp.name) if ".bak." in f]), self.sk.KEEP_BACKUPS)

    # ------------------------------------------------------------- rename

    def test_rename_refuses_numbers_and_duplicates(self):
        self.write(self.space("Work", 1, "foot") + self.space("Mail", 2, "kitty"))
        self.use(FakeHyprland({1: ["foot"], 2: ["kitty"]}))
        for bad in ("#2", "3", "work", "  "):
            code, _, err = self.run_cli("rename", "Mail", bad)
            self.assertNotEqual(code, 0, bad)
        self.assertEqual([s["name"] for s in self.config()["space"]], ["Work", "Mail"])
        code, _, _ = self.run_cli("rename", "Mail", "Inbox")
        self.assertEqual(code, 0)
        self.assertEqual([s["name"] for s in self.config()["space"]], ["Work", "Inbox"])

    def test_renaming_unsaved_workspace_to_taken_name_saves_nothing(self):
        self.write(self.space("Work", 1, "foot"))
        before = open(self.sk.CONFIG).read()
        self.use(FakeHyprland({1: ["foot"], 3: ["kitty"]}))
        code, _, _ = self.run_cli("rename", "#3", "work")
        self.assertNotEqual(code, 0)
        self.assertEqual(open(self.sk.CONFIG).read(), before)

    # ----------------------------------------------------------- snapshot

    def test_snapshot_of_one_space_does_not_add_other_workspaces(self):
        self.write(self.space("Only", 10, "foot"))
        self.use(FakeHyprland({10: ["foot"], 2: ["kitty"], 5: ["gimp"]}))
        code, _, _ = self.run_cli("snapshot", "Only")
        self.assertEqual(code, 0)
        self.assertEqual([s["name"] for s in self.config()["space"]], ["Only"])
        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(sorted(s["name"] for s in self.config()["space"]), ["Only", "Workspace 2", "Workspace 5"])

    def test_space_follows_an_app_that_runs_once(self):
        self.write(self.space("Chat", 2, "slack"))
        self.use(FakeHyprland({6: ["slack"]}))
        code, out, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertIn("moving it there", out)
        self.assertEqual({s["name"]: s["workspace"] for s in self.config()["space"]}, {"Chat": 6})

    def test_terminal_space_does_not_follow_another_terminal(self):
        # Workspace 5 held only a terminal; a different terminal is open on 10.
        self.write(self.space("Workspace 5", 5, "foot", new=True) + self.space("Chat", 2, "slack"))
        self.use(FakeHyprland({2: ["slack"], 10: ["foot"]}))
        code, out, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertNotIn("moving it there", out)
        spaces = {s["name"]: s["workspace"] for s in self.config()["space"]}
        self.assertEqual(spaces, {"Chat": 2, "Workspace 5": 5, "Workspace 10": 10})

    def test_space_follows_its_browser_window_only_with_its_tabs(self):
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": os.path.join(self.tmp.name, "none"),
                                      "class": "brave-browser", "webapp": "brave"}}
        tabs = {"brave-browser": ["https://mail.example/", "https://cal.example/"]}
        self.sk.match_browser_windows = lambda wins, cands: {
            c["address"]: ("brave", "Work", {"tabs": tabs[c["class"]], "active": c["title"]}) for c in wins}
        self.write("[[space]]\nname = 'Work'\nworkspace = 3\n\n  [[space.group]]\n  name = 'Work'\n\n"
                   "    [[space.group.window]]\n    browser = 'brave'\n    profile = 'Work'\n"
                   "    tabs = ['https://mail.example/', 'https://cal.example/']\n\n")
        self.use(FakeHyprland({7: ["brave-browser"]}))
        tabs["brave-browser"] = ["https://news.example/"]  # another window of the same profile
        code, out, _ = self.run_cli("snapshot", "Work")
        self.assertNotIn("moving it there", out)
        self.assertEqual(self.config()["space"][0]["workspace"], 3)
        tabs["brave-browser"] = ["https://mail.example/", "https://cal.example/", "https://docs.example/"]
        code, out, _ = self.run_cli("snapshot", "Work")
        self.assertIn("moving it there", out)
        self.assertEqual(self.config()["space"][0]["workspace"], 7)

    def test_space_follows_browser_with_profile_dir_or_omitted_profile(self):
        bdir = os.path.join(self.tmp.name, "brave")
        os.makedirs(bdir)
        with open(os.path.join(bdir, "Local State"), "w") as f:
            json.dump({"profile": {"info_cache": {
                "Default": {"name": "Person 1"},
                "Profile 1": {"name": "Work"},
            }}}, f)
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": bdir, "class": "brave-browser", "webapp": "brave"}}
        by_ws = {
            6: ("brave", "Person 1", {"tabs": ["https://a.example/"], "active": "A"}),
            7: ("brave", "Work", {"tabs": ["https://b.example/"], "active": "B"}),
        }
        self.sk.match_browser_windows = lambda wins, cands: {c["address"]: by_ws[c["workspace"]["id"]] for c in wins}
        self.write(
            "[[space]]\nname = 'Home'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Home'\n\n"
            "    [[space.group.window]]\n    browser = 'brave'\n"
            "    tabs = ['https://a.example/']\n\n"
            "[[space]]\nname = 'Work'\nworkspace = 2\n\n  [[space.group]]\n  name = 'Work'\n\n"
            "    [[space.group.window]]\n    browser = 'brave'\n    profile = 'Profile 1'\n"
            "    tabs = ['https://b.example/']\n\n")
        self.use(FakeHyprland({6: ["brave-browser"], 7: ["brave-browser"]}))
        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertEqual({s["name"]: s["workspace"] for s in self.config()["space"]}, {"Home": 6, "Work": 7})

    def test_one_open_window_does_not_count_twice_when_following(self):
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": os.path.join(self.tmp.name, "none"),
                                      "class": "brave-browser", "webapp": "brave"}}
        self.sk.match_browser_windows = lambda wins, cands: {
            c["address"]: ("brave", "Work", {"tabs": ["https://a.example/", "https://b.example/", "https://c.example/"],
                                             "active": c["title"]}) for c in wins}
        self.write(
            "[[space]]\nname = 'Work'\nworkspace = 3\n\n  [[space.group]]\n  name = 'Work'\n\n"
            "    [[space.group.window]]\n    browser = 'brave'\n    profile = 'Work'\n"
            "    tabs = ['https://a.example/', 'https://b.example/']\n\n"
            "    [[space.group.window]]\n    browser = 'brave'\n    profile = 'Work'\n"
            "    tabs = ['https://b.example/', 'https://c.example/']\n\n"
            "    [[space.group.window]]\n    app = 'slack'\n    class = '^slack$'\n\n")
        self.use(FakeHyprland({7: ["brave-browser"]}))
        code, out, _ = self.run_cli("snapshot", "Work")
        self.assertEqual(code, 0)
        self.assertNotIn("moving it there", out)
        self.assertEqual(self.config()["space"][0]["workspace"], 3)

    def test_following_space_does_not_collide_with_closed_space(self):
        self.write(self.space("A", 1, "slack") + self.space("B", 2, "discord"))
        # B is closed; A's window moved onto B's workspace 2.
        self.use(FakeHyprland({2: ["slack"]}))
        code, out, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertNotIn("moving it there", out)
        self.assertEqual({s["name"]: s["workspace"] for s in self.config()["space"]}, {"A": 1, "B": 2})
        # When both spaces moved and swapped workspaces, both follow cleanly.
        self.use(FakeHyprland({1: ["discord"], 2: ["slack"]}))
        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertEqual({s["name"]: s["workspace"] for s in self.config()["space"]}, {"A": 2, "B": 1})

    def test_browser_match_does_not_steal_when_title_drifts_or_new_tab(self):
        bdir = os.path.join(self.tmp.name, "brave")
        os.makedirs(bdir)
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": bdir, "class": "brave-browser", "webapp": "brave"}}
        self.sk.profiles = lambda b: {"default": "Default", "personal": "Default"}
        self.sk.profile_names = lambda b: {"Default": "Personal"}
        sw1 = {
            "tabs": ["https://mail.example/", "https://news.example/"],
            "titles": ["Inbox (283) - personal@example.com - Mail", "News"],
            "active": "Inbox (283) - personal@example.com - Mail",
        }
        self.sk.session_windows = lambda b, d: [sw1]

        # Step 1: save Workspace 1 with Brave
        cl1 = [{"address": "0x1", "class": "brave-browser",
                "title": "Inbox (283) - personal@example.com - Mail - Brave",
                "pid": 100, "workspace": {"id": 1, "name": "1"}, "grouped": [], "at": [0, 0]}]
        self.sk.hypr = lambda *a: json.dumps(cl1) if a[:1] == ("clients",) else "[]"
        code, _, _ = self.run_cli("snapshot", "#1")
        self.assertEqual(code, 0)

        # Step 2: Workspace 1's unread count drifts; Workspace 2 has an unflushed Brave window
        # listed BEFORE Workspace 1 in hyprctl clients (both New Tab and another account's Mail).
        for ws2_title in ("New Tab - Brave", "Inbox (5) - work@example.com - Mail - Brave"):
            cl2 = [
                {"address": "0x2", "class": "brave-browser", "title": ws2_title,
                 "pid": 100, "workspace": {"id": 2, "name": "2"}, "grouped": [], "at": [0, 0]},
                {"address": "0x1", "class": "brave-browser",
                 "title": "Inbox (291) - personal@example.com - Mail - Brave",
                 "pid": 100, "workspace": {"id": 1, "name": "1"}, "grouped": [], "at": [0, 0]},
            ]
            self.sk.hypr = lambda *a, cl=cl2: json.dumps(cl) if a[:1] == ("clients",) else "[]"
            code, _, _ = self.run_cli("snapshot")
            self.assertEqual(code, 0)
            spaces = self.config()["space"]
            self.assertEqual([s["workspace"] for s in spaces], [1], f"ws 2 stole ws 1's tabs for {ws2_title!r}")
            self.assertEqual(spaces[0]["group"][0]["window"][0]["tabs"], sw1["tabs"])

    def test_browser_match_url_pass_requires_url_like_title(self):
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": "", "class": "brave-browser", "webapp": "brave"}}
        sw1 = {
            "tabs": ["https://mail.example.com/inbox", "https://social.example.com/home"],
            "titles": ["Inbox", "Social"],
            "active": "Inbox",
        }
        cands = [("brave", "Personal", sw1)]
        # Generic word 'Home' must not match a URL containing '/home'.
        wins_bad = [{"address": "0x2", "class": "brave-browser", "title": "Home - Brave"}]
        self.assertEqual(self.sk.match_browser_windows(wins_bad, cands), {})
        # A real loading URL/hostname does match.
        wins_ok = [{"address": "0x1", "class": "brave-browser", "title": "mail.example.com/inbox - Brave"}]
        self.assertIn("0x1", self.sk.match_browser_windows(wins_ok, cands))

    def test_browser_match_ambiguous_new_tab_does_not_steal(self):
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": "", "class": "brave-browser", "webapp": "brave"}}
        sw1 = {"tabs": ["https://mail.example/"], "titles": ["Mail"], "active": "New Tab"}
        sw2 = {"tabs": ["https://docs.example/"], "titles": ["Docs"], "active": "New Tab"}
        cands = [("brave", "Personal", sw1)]
        # Two New Tab windows competing for one New Tab candidate: ambiguous, must not guess.
        wins = [
            {"address": "0x2", "class": "brave-browser", "title": "New Tab - Brave"},
            {"address": "0x1", "class": "brave-browser", "title": "New Tab - Brave"},
        ]
        self.assertEqual(self.sk.match_browser_windows(wins, cands), {})
        # Two New Tab windows competing for two New Tab candidates with differing tabs: ambiguous.
        self.assertEqual(self.sk.match_browser_windows(wins, [("brave", "Personal", sw1), ("brave", "Work", sw2)]), {})
        # Single New Tab window with one New Tab candidate matches normally.
        self.assertIn("0x1", self.sk.match_browser_windows([wins[1]], cands))
        # Two windows with the same non-generic title competing for one candidate must not fall through to fuzzy.
        gh = {"tabs": ["https://github.com/"], "titles": ["GitHub"], "active": "GitHub"}
        gh_wins = [
            {"address": "0x2", "class": "brave-browser", "title": "GitHub - Brave"},
            {"address": "0x1", "class": "brave-browser", "title": "GitHub - Brave"},
        ]
        self.assertEqual(self.sk.match_browser_windows(gh_wins, [("brave", "Personal", gh)]), {})

    def test_browser_restores_on_startup_check(self):
        bdir = os.path.join(self.tmp.name, "brave")
        pdir = os.path.join(bdir, "Default")
        os.makedirs(pdir)
        self.sk.session_windows = lambda b, d: [{"tabs": ["https://mail.example/"], "titles": ["Mail"], "active": "Mail"}]
        b = {"dir": bdir}
        def write_pref(obj):
            with open(os.path.join(pdir, "Preferences"), "w") as f:
                json.dump(obj, f)
        # Brave default (unset restore_on_startup) + SessionEnded -> restores.
        write_pref({"profile": {"exit_type": "SessionEnded"}})
        self.assertTrue(self.sk.browser_restores_on_startup("brave", b, "Default"))
        # Crashed -> does not auto-restore.
        write_pref({"profile": {"exit_type": "Crashed"}})
        self.assertFalse(self.sk.browser_restores_on_startup("brave", b, "Default"))
        # Explicitly set to Open New Tab page (5) -> does not restore.
        write_pref({"profile": {"exit_type": "SessionEnded"}, "session": {"restore_on_startup": 5}})
        self.assertFalse(self.sk.browser_restores_on_startup("brave", b, "Default"))
        # Chromium default (unset restore_on_startup) -> does not restore.
        write_pref({"profile": {"exit_type": "SessionEnded"}})
        self.assertFalse(self.sk.browser_restores_on_startup("chromium", b, "Default"))

    def test_session_windows_ignores_popups_and_excludes_newtab_titles(self):
        def cmd(cid, body):
            return struct.pack("<HB", 1 + len(body), cid) + body

        def pstr8(s):
            b = s.encode("utf-8")
            pad = (-len(b)) & 3
            return struct.pack("<i", len(b)) + b + b"\x00" * pad

        def pstr16(s):
            b = s.encode("utf-16-le")
            pad = (-len(b)) & 3
            return struct.pack("<i", len(s)) + b + b"\x00" * pad

        def nav(tid, idx, url, title):
            inner = struct.pack("<ii", tid, idx) + pstr8(url) + pstr16(title)
            return cmd(6, struct.pack("<i", len(inner)) + inner)

        data = b"SNSS" + struct.pack("<i", 3)
        # Normal window 1: tab 10 (real page) + tab 11 (new tab)
        data += cmd(9, struct.pack("<ii", 1, 0))
        data += cmd(0, struct.pack("<ii", 1, 10)) + cmd(2, struct.pack("<ii", 10, 0))
        data += nav(10, 0, "https://mail.example/", "Mail")
        data += cmd(0, struct.pack("<ii", 1, 11)) + cmd(2, struct.pack("<ii", 11, 1))
        data += nav(11, 0, "chrome://newtab/", "New Tab")
        data += cmd(8, struct.pack("<ii", 1, 0))
        # Popup window 2 (type=1): must be ignored
        data += cmd(9, struct.pack("<ii", 2, 1))
        data += cmd(0, struct.pack("<ii", 2, 20)) + cmd(2, struct.pack("<ii", 20, 0))
        data += nav(20, 0, "https://auth.example/", "Sign in")

        bdir = os.path.join(self.tmp.name, "brave")
        sdir = os.path.join(bdir, "Default", "Sessions")
        os.makedirs(sdir)
        with open(os.path.join(sdir, "Session_1"), "wb") as f:
            f.write(data)
        sws = self.sk.session_windows({"dir": bdir}, "Default")
        self.assertEqual(len(sws), 1)
        self.assertEqual(sws[0]["tabs"], ["https://mail.example/"])
        self.assertEqual(sws[0]["titles"], ["Mail"])
        self.assertEqual(sws[0]["active"], "Mail")

    def test_snapshot_warns_on_repeated_tabs(self):
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": os.path.join(self.tmp.name, "none"),
                                      "class": "brave-browser", "webapp": "brave"}}
        doubled = ["https://mail.example/", "https://cal.example/",
                   "https://mail.example/", "https://cal.example/"]
        self.sk.match_browser_windows = lambda wins, cands: {
            c["address"]: ("brave", "Personal", {"tabs": doubled, "active": "Mail"}) for c in wins}
        self.use(FakeHyprland({1: ["brave-browser"]}))
        code, out, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertIn("repeated tabs", out)
        # Normal non-repeated tabs produce no warning.
        self.sk.match_browser_windows = lambda wins, cands: {
            c["address"]: ("brave", "Personal", {"tabs": doubled[:2], "active": "Mail"}) for c in wins}
        code, out, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertNotIn("repeated tabs", out)

    # ------------------------------------------------------------- delete

    def test_delete_forgets_a_space_and_history_brings_it_back(self):
        self.write(self.space("A", 1, "foot")
                   + "[[space]]\nname = 'B'\nworkspace = 2\npin = ['^kitty$']\n\n"
                   + "  [[space.group]]\n  name = 'B'\n\n"
                   + "    [[space.group.window]]\n    app = 'kitty'\n    class = '^kitty$'\n\n")
        fake = self.use(FakeHyprland({1: ["foot"], 2: ["kitty"]}))
        # Adjacent mergeable edits before and after delete must not merge with it.
        self.run_cli("rename", "A", "Alpha")
        code, out, _ = self.run_cli("delete", "b")
        self.assertEqual(code, 0, out)
        self.assertEqual([s["name"] for s in self.config()["space"]], ["Alpha"])
        self.assertEqual(fake.where("kitty"), [2], "its windows stay open")
        code, pins_out, _ = self.run_cli("pins")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(pins_out)["pins"], [], "deleted space's pins must be gone")
        code, out, _ = self.run_cli("status")
        self.assertIn({"saved": False, "id": 2}, [{"saved": r["saved"], "id": r["id"]} for r in json.loads(out)["spaces"]])
        h = self.history()
        self.assertEqual(h[0]["event"], {"kind": "delete", "name": "B"})
        self.assertEqual(h[1]["event"], {"kind": "rename", "from": "A", "to": "Alpha"})
        self.assertIn({"kind": "added", "name": "B", "workspace": 2}, h[1]["changes"])
        self.run_cli("rename", "Alpha", "A")
        h2 = self.history()
        self.assertEqual(h2[0]["event"], {"kind": "rename", "from": "Alpha", "to": "A"})
        self.assertEqual(h2[1]["event"], {"kind": "delete", "name": "B"})
        self.run_cli("restore", "2", "--keep-windows")
        self.assertEqual([s["name"] for s in self.config()["space"]], ["Alpha", "B"])
        code, pins_out, _ = self.run_cli("pins")
        self.assertEqual([p["pattern"] for p in json.loads(pins_out)["pins"]], ["^kitty$"])

    def test_delete_unknown_space_and_extra_flags_change_nothing(self):
        self.write(self.space("A", 1, "foot"))
        with open(self.sk.CONFIG) as f:
            before = f.read()
        self.use(FakeHyprland({1: ["foot"], 3: ["kitty"]}))
        for args in (("Nope",), ("3",), ("A", "--print")):
            code, _, _ = self.run_cli("delete", *args)
            self.assertNotEqual(code, 0, args)
        with open(self.sk.CONFIG) as f:
            self.assertEqual(f.read(), before)
        # The `remove` alias works, including deleting the last remaining space.
        code, _, _ = self.run_cli("remove", "A")
        self.assertEqual(code, 0)
        self.assertEqual(self.config().get("space", []), [])

    # ------------------------------------------------------- swap and move

    def test_swap_trades_windows_and_numbers(self):
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty"))
        fake = self.use(FakeHyprland({1: ["foot"], 2: ["kitty"]}))
        code, _, _ = self.run_cli("swap", "A", "B")
        self.assertEqual(code, 0)
        self.assertEqual((fake.where("foot"), fake.where("kitty")), ([2], [1]))
        self.assertEqual({s["name"]: s["workspace"] for s in self.config()["space"]}, {"A": 2, "B": 1})

    def test_move_shifts_the_ones_in_between(self):
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty") + self.space("C", 3, "gimp"))
        fake = self.use(FakeHyprland({1: ["foot"], 2: ["kitty"], 3: ["gimp"]}))
        code, _, _ = self.run_cli("move", "A", "C")
        self.assertEqual(code, 0)
        self.assertEqual((fake.where("kitty"), fake.where("gimp"), fake.where("foot")), ([1], [2], [3]))
        self.assertEqual({s["name"]: s["workspace"] for s in self.config()["space"]}, {"B": 1, "C": 2, "A": 3})

    def test_failed_renumber_rolls_back_and_saves_nothing(self):
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty") + self.space("C", 3, "gimp"))
        before = open(self.sk.CONFIG).read()
        fake = self.use(FakeHyprland({1: ["foot"], 2: ["kitty"], 3: ["gimp"]}))
        fake.refuse = {(2, 3)}  # the second step of the chain fails
        code, _, err = self.run_cli("move", "A", "C")
        self.assertNotEqual(code, 0)
        self.assertIn("nothing was changed", err)
        self.assertEqual((fake.where("foot"), fake.where("kitty"), fake.where("gimp")), ([1], [2], [3]))
        self.assertEqual(open(self.sk.CONFIG).read(), before)

    def test_failed_undo_is_reported_and_saves_nothing(self):
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty"))
        before = open(self.sk.CONFIG).read()
        fake = self.use(FakeHyprland({1: ["foot"], 2: ["kitty"]}))
        fake.refuse = {(1, 2), (99999, 2)}  # the swap fails and so does putting B back
        code, _, err = self.run_cli("swap", "A", "B")
        self.assertNotEqual(code, 0)
        self.assertIn("putting it back failed", err)
        self.assertNotIn("nothing was changed", err)
        self.assertEqual(open(self.sk.CONFIG).read(), before)

    def test_swap_with_unsaved_workspace_by_id(self):
        self.write(self.space("A", 1, "foot"))
        fake = self.use(FakeHyprland({1: ["foot"], 4: ["kitty"]}))
        code, _, _ = self.run_cli("swap", "A", "#4")
        self.assertEqual(code, 0)
        self.assertEqual((fake.where("foot"), fake.where("kitty")), ([4], [1]))
        self.assertEqual(self.config()["space"][0]["workspace"], 4)

    # ------------------------------------------------------------ history

    def history(self):
        code, out, _ = self.run_cli("history", "--json")
        self.assertEqual(code, 0)
        return json.loads(out)

    def test_history_describes_each_version(self):
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty"))
        self.use(FakeHyprland({1: ["foot"], 2: ["kitty"]}))
        self.sk.MERGE_SECONDS = -1
        self.run_cli("rename", "A", "Alpha")
        self.run_cli("swap", "Alpha", "B")
        h = self.history()
        self.assertEqual([v["action"] for v in h], ["Swapped Alpha and B", "Renamed A → Alpha", "Earlier version"])
        self.assertEqual(h[1]["event"], {"kind": "rename", "from": "A", "to": "Alpha"})
        self.assertEqual([x["name"] for x in h[2]["spaces"]], ["A", "B"])

    def test_restore_brings_back_a_version_and_can_be_undone(self):
        self.sk.MERGE_SECONDS = -1
        self.write(self.space("A", 1, "foot"))
        original = self.config()
        self.use(FakeHyprland({1: ["foot"]}))
        self.run_cli("rename", "A", "Alpha")
        code, _, _ = self.run_cli("restore", "1", "--keep-windows")
        self.assertEqual(code, 0)
        self.assertEqual(self.config()["space"], original["space"])
        h = self.history()
        self.assertTrue(h[0]["action"].startswith("Restored: Earlier version ("), h[0]["action"])
        self.assertEqual(h[1]["action"], "Renamed A → Alpha")  # the state just before the restore
        code, _, _ = self.run_cli("restore", "1", "--keep-windows")  # undo the restore
        self.assertEqual(self.config()["space"][0]["name"], "Alpha")

    def test_restore_puts_windows_back(self):
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty") + self.space("C", 3, "gimp"))
        fake = self.use(FakeHyprland({1: ["foot"], 2: ["kitty"], 3: ["gimp"]}))
        self.run_cli("move", "A", "C")
        self.assertEqual(fake.where("foot"), [3])
        code, _, _ = self.run_cli("restore", "1")
        self.assertEqual(code, 0)
        self.assertEqual((fake.where("foot"), fake.where("kitty"), fake.where("gimp")), ([1], [2], [3]))
        self.assertEqual({s["name"]: s["workspace"] for s in self.config()["space"]}, {"A": 1, "B": 2, "C": 3})

    def test_history_keeps_ten_versions(self):
        self.write(self.space("A", 1, "foot"))
        self.use(FakeHyprland({1: ["foot"]}))
        self.sk.MERGE_SECONDS = -1  # every rename its own version
        for i in range(self.sk.KEEP_BACKUPS + 4):
            self.run_cli("rename", "A" if i % 2 == 0 else "Alpha", "Alpha" if i % 2 == 0 else "A")
        h = self.history()
        self.assertEqual(len(h), 1 + self.sk.KEEP_BACKUPS)
        with open(self.sk.CONFIG + ".history.json") as f:
            self.assertEqual(len(json.load(f)["versions"]), self.sk.KEEP_BACKUPS)

    def test_quick_edits_share_one_version(self):
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty") + self.space("C", 3, "gimp"))
        self.use(FakeHyprland({1: ["foot"], 2: ["kitty"], 3: ["gimp"]}))
        self.run_cli("move", "A", "C")
        self.run_cli("swap", "B", "C")
        self.run_cli("rename", "B", "Bee")
        h = self.history()
        self.assertEqual(len(h), 2, [v["action"] for v in h])  # now + the version before the burst
        self.assertTrue(h[0]["action"].startswith("3 changes: Moved A to 3"), h[0]["action"])
        self.assertEqual(h[0]["event"]["kind"], "merged")
        self.assertEqual(h[0]["event"]["count"], 3)
        self.assertEqual(h[0]["event"]["first"], {"kind": "move", "name": "A", "to": 3})

    def test_unchanged_snapshot_adds_no_version(self):
        self.write(self.space("A", 1, "foot"))
        self.use(FakeHyprland({1: ["foot"]}))
        self.run_cli("snapshot")          # first snapshot writes the canonical form
        before = len(self.history())
        code, out, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        self.assertIn("Nothing changed", out)
        self.assertEqual(len(self.history()), before)

    def test_history_says_what_restoring_changes(self):
        self.sk.MERGE_SECONDS = -1
        self.write(self.space("A", 1, "foot") + self.space("B", 2, "kitty"))
        self.use(FakeHyprland({1: ["foot"], 2: ["kitty"]}))
        self.run_cli("swap", "A", "B")
        self.run_cli("rename", "A", "Alpha")
        h = self.history()
        kinds = {(c["kind"], c.get("name") or c.get("to")) for c in h[2]["changes"]}  # the original version
        self.assertIn(("renamed", "A"), kinds)
        self.assertIn(("moved", "A"), kinds)
        self.assertIn(("moved", "B"), kinds)

    def test_actions_signal_the_panel(self):
        self.write(self.space("A", 1, "foot"))
        self.use(FakeHyprland({1: ["foot"]}))
        code, out, _ = self.run_cli("status")
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "spacekeeper-changed")))
        with open(os.path.join(self.tmp.name, "spacekeeper-busy")) as f:
            self.assertEqual(json.load(f), {})
        row = json.loads(out)["spaces"][0]
        self.assertEqual((row["block"], row["monitorLabel"]), (0, "Built-in display"))

    def test_blocks_read_new_state_file_then_old(self):
        new = os.path.join(self.tmp.name, "monitors", "workspaces")
        old = os.path.join(self.tmp.name, "monitor-workspaces")
        sk = load_engine()
        sk.STATE_FILES = [new, old]
        self.assertEqual(sk.blocks(), [])
        with open(old, "w") as f:
            f.write("0\tDP-1\tOld Monitor\n")
        self.assertEqual(sk.blocks(), [(0, "DP-1", "Old Monitor")])
        os.makedirs(os.path.dirname(new))
        with open(new, "w") as f:
            f.write("0\tDP-2\tLeft\n1\tDP-3\tRight\n2\tDP-1\tLG HDR WQHD 123\n")
        self.assertEqual(sk.block_of("LG HDR WQHD", sk.blocks()), 2)
        self.assertEqual(sk.ws_id({"monitor": "LG HDR WQHD", "workspace": 1}), 21)

    # ------------------------------------------------- resolver & snapshot bugs

    def _setup_fake_proc(self, procs, executables=None, desktop_files=None):
        """Wire fake /proc readers, fake executable_ok, and a temp .desktop dir."""
        self.sk.proc_argv = lambda pid: list(procs.get(pid, {}).get("argv", []))
        self.sk.proc_exe = lambda pid: procs.get(pid, {}).get("exe", "")
        self.sk.proc_environ = lambda pid: dict(procs.get(pid, {}).get("env", {}))
        self.sk.proc_cwd = lambda pid: procs.get(pid, {}).get("cwd", "")
        self.sk.proc_cgroup = lambda pid: procs.get(pid, {}).get("cgroup", "")
        self.sk.proc_flatpak_id = lambda pid: procs.get(pid, {}).get("flatpak", "")
        if executables is not None:
            exes = set(executables)
            self.sk.executable_ok = lambda prog, cwd=None: (
                prog in exes or (cwd and not os.path.isabs(prog) and os.path.normpath(os.path.join(cwd, prog)) in exes)
            )
            self.sk.shutil_which = lambda name: name if name in exes else None
        app_dir = os.path.join(self.tmp.name, "applications")
        os.makedirs(app_dir, exist_ok=True)
        for fname, content in (desktop_files or {}).items():
            with open(os.path.join(app_dir, fname), "w") as f:
                f.write(content)
        self.sk.desktop_dirs = lambda: [app_dir]

    def _use_clients(self, client_list):
        def fake_hypr(*args):
            if args[:1] == ("clients",):
                return json.dumps(client_list)
            if args[:1] == ("workspaces",):
                ws = {}
                for c in client_list:
                    wid = c["workspace"]["id"]
                    ws[wid] = ws.get(wid, 0) + 1
                return json.dumps([{"id": wid, "windows": n} for wid, n in ws.items()])
            return ""
        self.sk.hypr = fake_hypr
        self.sk.dispatch = lambda expr: None

    @staticmethod
    def _client(addr, cls, wid=1, pid=100, title=None, **extra):
        return {
            "address": addr,
            "class": cls,
            "title": title if title is not None else cls,
            "pid": pid,
            "workspace": {"id": wid, "name": str(wid)},
            "grouped": [],
            "at": [0, 0],
            **extra,
        }

    def test_resolver_sweeflow_and_repair(self):
        self._setup_fake_proc(
            {
                101: {"argv": ["/home/user/.local/bin/sweeflow"]},
                102: {"argv": ["waypipe", "ssh", "box", "foot"]},
            },
            executables={"/home/user/.local/bin/sweeflow", "waypipe"},
        )
        self._use_clients([
            self._client("0x1", "sweeflow-com.apple.MobileSMS", wid=1, pid=101, title="Messages", at=[0, 0]),
            self._client("0x2", "waypipe-remote", wid=1, pid=102, title="Remote", at=[10, 0]),
        ])
        # Pre-existing broken saved sweeflow entry must NOT be reused by snapshot.
        self.write(
            "[[space]]\nname = 'Mac'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Mac'\n\n"
            "    [[space.group.window]]\n    app = '/home/user/.local/bin/sweeflow'\n"
            "    class = '^sweeflow\\-com\\.apple\\.MobileSMS$'\n"
        )
        code, out, _ = self.run_cli("snapshot", "Mac")
        self.assertEqual(code, 0)
        wins = self.config()["space"][0]["group"][0]["window"]
        self.assertEqual(len(wins), 1)
        self.assertEqual(wins[0]["app"], "/home/user/.local/bin/sweeflow launch com.apple.MobileSMS")
        self.assertIn("left out: waypipe-remote", out)

        # repair_app also repairs the broken entry directly at `up` time.
        repaired = self.sk.repair_app({
            "app": "/home/user/.local/bin/sweeflow",
            "class": r"^sweeflow\-com\.apple\.MobileSMS$",
        }, [])
        self.assertEqual(repaired["app"], "/home/user/.local/bin/sweeflow launch com.apple.MobileSMS")

    def test_resolver_chromium_pwa_and_crx(self):
        appid = "kjgfgldnnfoeklkmfkjfagphfepbbdan"
        appid2 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        appid3 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        self.sk.BROWSERS = {
            "chromium": {"bins": ["chromium"], "dir": os.path.join(self.tmp.name, "chromium"), "class": "chromium", "webapp": "chrome"},
            "brave": {"bins": ["brave"], "dir": os.path.join(self.tmp.name, "brave"), "class": "brave-browser", "webapp": "brave"},
        }
        self._setup_fake_proc(
            {
                201: {
                    "argv": [f"/usr/lib/chromium/chromium --ozone-platform=wayland --profile-directory=Profile 1 --app-id={appid}"],
                    "exe": "/usr/lib/chromium/chromium",
                },
                202: {
                    "argv": [f"/usr/lib/brave/brave --app-id={appid2}"],
                    "exe": "/usr/lib/brave/brave",
                },
                203: {
                    "argv": [f"/usr/lib/chromium/chromium --app-id={appid3}"],
                    "exe": "/usr/lib/chromium/chromium",
                },
            },
            executables={"chromium", "brave"},
            desktop_files={
                f"chrome-{appid3}-Default.desktop": (
                    "[Desktop Entry]\nType=Application\nName=Custom PWA\n"
                    f"Exec=chromium --profile-directory=Default --app-id={appid3} %U\n"
                ),
            },
        )
        self._use_clients([
            self._client("0x1", f"chrome-{appid}-Profile_1", wid=1, pid=201, title="Google Meet", at=[0, 0]),
            self._client("0x2", f"crx_{appid2}", wid=1, pid=202, title="Brave PWA", at=[10, 0]),
            self._client("0x3", f"chrome-{appid3}-Default", wid=1, pid=203, title="Desktop PWA", at=[20, 0]),
        ])
        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        wins = [w for g in self.config()["space"][0]["group"] for w in g["window"]]
        self.assertEqual(wins[0]["app"], f"chromium '--profile-directory=Profile 1' --app-id={appid}")
        self.assertEqual(wins[1]["app"], f"brave --profile-directory=Default --app-id={appid2}")
        self.assertEqual(wins[2]["app"], f"chromium --profile-directory=Default --app-id={appid3}")

        # repair_app fixes previously saved single-string Chromium PWA cmdline.
        repaired = self.sk.repair_app({
            "app": f"'/usr/lib/chromium/chromium --ozone-platform=wayland --profile-directory=Profile 1 --app-id={appid}'",
            "class": rf"^chrome\-{appid}\-Profile_1$",
        }, [])
        self.assertEqual(repaired["app"], f"chromium '--profile-directory=Profile 1' --app-id={appid}")

    def test_resolver_desktop_electron_gapp_env_and_servers(self):
        self._setup_fake_proc(
            {
                301: {"argv": ["/usr/lib/electron/electron /usr/lib/code/out/main.js"]},
                302: {"argv": ["/usr/bin/nautilus", "--gapplication-service"]},
                303: {"argv": ["/usr/bin/legacy-app"]},
                304: {"argv": ["foot", "--server"]},
                305: {"argv": ["emacs", "--daemon"]},
                306: {"argv": ["wezterm-mux-server"]},
            },
            executables={"code", "nautilus", "env", "legacy-app", "footclient", "emacsclient", "wezterm"},
            desktop_files={
                "code.desktop": "[Desktop Entry]\nType=Application\nStartupWMClass=Code\nExec=code %F\n",
                "org.gnome.Nautilus.desktop": (
                    "[Desktop Entry]\nType=Application\nExec=nautilus --new-window %U\n"
                    "[Desktop Action other]\nExec=nautilus --wrong\n"
                ),
                "legacy.desktop": "[Desktop Entry]\nType=Application\nStartupWMClass=LegacyApp\nExec=env GDK_BACKEND=x11 legacy-app %u\n",
            },
        )
        self._use_clients([
            self._client("0x1", "Code", wid=1, pid=301, at=[0, 0]),
            self._client("0x2", "org.gnome.Nautilus", wid=1, pid=302, at=[10, 0]),
            self._client("0x3", "LegacyApp", wid=1, pid=303, at=[20, 0]),
            self._client("0x4", "footclient", wid=1, pid=304, at=[30, 0]),
            self._client("0x5", "emacs", wid=1, pid=305, at=[40, 0]),
            self._client("0x6", "org.wezfurlong.wezterm", wid=1, pid=306, at=[50, 0]),
        ])
        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        wins = [w for g in self.config()["space"][0]["group"] for w in g["window"]]
        self.assertEqual([w["app"] for w in wins], [
            "code",
            "nautilus --new-window",
            "env GDK_BACKEND=x11 legacy-app",
            "footclient",
            "emacsclient -c",
            "wezterm",
        ])

    def test_resolver_packaging_appimage_flatpak_snap_steam(self):
        self._setup_fake_proc(
            {
                401: {"argv": ["/tmp/.mount_T3CodeXYZ/t3code"], "env": {"APPIMAGE": "/opt/T3-Code.AppImage"}},
                402: {"argv": ["/app/bin/calc"], "flatpak": "org.gnome.Calculator"},
                403: {"argv": ["/app/bin/signal"], "cgroup": "0::/user.slice/app-flatpak-org.signal.Signal-999.scope"},
                404: {"argv": ["/snap/firefox/4123/usr/lib/firefox/firefox"], "cgroup": "0::/user.slice/snap.firefox.firefox-12345678-1234-1234-1234-123456789abc.scope"},
                405: {"argv": ["wine-preloader", "C:\\game\\game.exe"], "env": {"SteamAppId": "12345"}},
            },
            executables={"/opt/T3-Code.AppImage", "flatpak", "snap", "steam"},
        )
        self._use_clients([
            self._client("0x1", "com.t3tools.T3Code", wid=1, pid=401, at=[0, 0]),
            self._client("0x2", "org.gnome.Calculator", wid=1, pid=402, at=[10, 0]),
            self._client("0x3", "Signal", wid=1, pid=403, at=[20, 0]),
            self._client("0x4", "firefox", wid=1, pid=404, at=[30, 0]),
            self._client("0x5", "steam_app_12345", wid=1, pid=405, at=[40, 0]),
        ])
        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        wins = [w for g in self.config()["space"][0]["group"] for w in g["window"]]
        self.assertEqual([w["app"] for w in wins], [
            "/opt/T3-Code.AppImage",
            "flatpak run org.gnome.Calculator",
            "flatpak run org.signal.Signal",
            "snap run firefox",
            "steam steam://rungameid/12345",
        ])

    def test_resolver_relative_cwd_and_rejects_unrunnable_cmdlines(self):
        proj = os.path.join(self.tmp.name, "proj")
        os.makedirs(proj, exist_ok=True)
        self._setup_fake_proc(
            {
                501: {"argv": ["./mytool"], "cwd": proj},
                502: {"argv": ["python3", "app.py"], "cwd": proj},
                503: {"argv": ["/usr/lib/foo/bar --flag1 --flag2"]},          # rewritten single string
                504: {"argv": ["/nonexistent/bin/app"]},                       # missing executable
                505: {"argv": ["/tmp/.mount_ABC/app"]},                        # unbacked AppImage mount
                506: {"argv": ["/app/bin/mystery"]},                           # unbacked Flatpak
                507: {"argv": ["nautilus", "--gapplication-service"]},         # D-Bus service
                508: {"argv": ["electron", "--type=renderer"]},                # helper process
                509: {"argv": ["wine-preloader", "C:\\unknown.exe"]},          # raw wine without Steam
            },
            executables={os.path.join(proj, "mytool"), "python3", "nautilus", "electron"},
        )
        self._use_clients([
            self._client("0x1", "mytool", wid=1, pid=501, at=[0, 0]),
            self._client("0x2", "pyapp", wid=1, pid=502, at=[10, 0]),
            self._client("0x3", "rewritten", wid=1, pid=503, at=[20, 0]),
            self._client("0x4", "missing", wid=1, pid=504, at=[30, 0]),
            self._client("0x5", "mountonly", wid=1, pid=505, at=[40, 0]),
            self._client("0x6", "flatpakonly", wid=1, pid=506, at=[50, 0]),
            self._client("0x7", "gapp", wid=1, pid=507, at=[60, 0]),
            self._client("0x8", "helper", wid=1, pid=508, at=[70, 0]),
            self._client("0x9", "rawwine", wid=1, pid=509, at=[80, 0]),
        ])
        code, out, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        wins = [w for g in self.config()["space"][0]["group"] for w in g["window"]]
        self.assertEqual(len(wins), 2)
        self.assertEqual(wins[0]["app"], "./mytool")
        self.assertEqual(wins[0]["cwd"], proj)
        self.assertEqual(wins[1]["app"], "python3 app.py")
        self.assertEqual(wins[1]["cwd"], proj)
        for bad in ("rewritten", "missing", "mountonly", "flatpakonly", "gapp", "helper", "rawwine"):
            self.assertIn(f"left out: {bad}", out)

    def test_snapshot_and_status_ignore_transient_dialogs(self):
        self._setup_fake_proc(
            {601: {"argv": ["foot"]}, 602: {"argv": ["hyprland-dialog", "--title", "ANR"]}},
            executables={"foot", "hyprland-dialog"},
        )
        self._use_clients([
            self._client("0x1", "foot", wid=1, pid=601, at=[0, 0]),
            self._client("0x2", "hyprland-dialog", wid=1, pid=602, title="Application Not Responding", at=[10, 0]),
            self._client("0x3", "xdg-desktop-portal-gtk", wid=1, pid=602, at=[20, 0]),
            self._client("0x4", "hyprpolkitagent", wid=1, pid=602, at=[30, 0]),
            self._client("0x5", "pinentry-gtk", wid=1, pid=602, at=[40, 0]),
            self._client("0x6", "foot", wid=1, pid=601, floating=True, transient=True, at=[50, 0]),
            # Workspace 2 has ONLY a transient dialog: must not appear as unsaved or new space.
            self._client("0x7", "hyprland-dialog", wid=2, pid=602, at=[0, 0]),
        ])
        code, status_out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        spaces = json.loads(status_out)["spaces"]
        self.assertEqual([s["workspace"] for s in spaces], [1])
        self.assertEqual(spaces[0]["open"], 1)

        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        saved_spaces = self.config()["space"]
        self.assertEqual(len(saved_spaces), 1)
        wins = [w for g in saved_spaces[0]["group"] for w in g["window"]]
        self.assertEqual(len(wins), 1)
        self.assertEqual(wins[0]["app"], "foot")

    def test_snapshot_keeps_multi_window_single_pid_apps(self):
        appid = "kjgfgldnnfoeklkmfkjfagphfepbbdan"
        self.sk.BROWSERS = {
            "chromium": {"bins": ["chromium"], "dir": os.path.join(self.tmp.name, "chromium"), "class": "chromium", "webapp": "chrome"},
        }
        self._setup_fake_proc(
            {
                701: {"argv": ["ghostty"]},
                702: {"argv": ["/usr/bin/nautilus", "--gapplication-service"]},
                703: {"argv": [f"/usr/lib/chromium/chromium --profile-directory=Profile 1 --app-id={appid}"], "exe": "/usr/lib/chromium/chromium"},
                704: {"argv": ["/usr/bin/sweeflow"]},
            },
            executables={"ghostty", "nautilus", "chromium", "/usr/bin/sweeflow"},
            desktop_files={
                "com.mitchellh.ghostty.desktop": "[Desktop Entry]\nType=Application\nExec=ghostty\n",
                "org.gnome.Nautilus.desktop": "[Desktop Entry]\nType=Application\nExec=nautilus --new-window %U\n",
            },
        )
        # All pairs share the SAME pid, distinct addresses.
        self._use_clients([
            self._client("0x1", "com.mitchellh.ghostty", wid=1, pid=701, title="term 1", at=[0, 0]),
            self._client("0x2", "com.mitchellh.ghostty", wid=1, pid=701, title="term 2", at=[10, 0]),
            self._client("0x3", "org.gnome.Nautilus", wid=1, pid=702, title="Home", at=[20, 0]),
            self._client("0x4", "org.gnome.Nautilus", wid=1, pid=702, title="Downloads", at=[30, 0]),
            self._client("0x5", f"chrome-{appid}-Profile_1", wid=1, pid=703, title="Meet 1", at=[40, 0]),
            self._client("0x6", f"chrome-{appid}-Profile_1", wid=1, pid=703, title="Meet 2", at=[50, 0]),
            # Sweeflow reopens_all=True: 2 windows collapse into 1 entry.
            self._client("0x7", "sweeflow-com.apple.Notes", wid=1, pid=704, title="Notes 1", at=[60, 0]),
            self._client("0x8", "sweeflow-com.apple.Notes", wid=1, pid=704, title="Notes 2", at=[70, 0]),
        ])
        code, _, _ = self.run_cli("snapshot")
        self.assertEqual(code, 0)
        wins = [w for g in self.config()["space"][0]["group"] for w in g["window"]]
        ghosttys = [w for w in wins if w["app"] == "ghostty"]
        nautiluses = [w for w in wins if w["app"] == "nautilus --new-window"]
        pwas = [w for w in wins if "--app-id=" in w["app"]]
        sweeflows = [w for w in wins if "sweeflow launch" in w["app"]]
        self.assertEqual(len(ghosttys), 2)
        self.assertTrue(all(w.get("new") is True for w in ghosttys))
        self.assertEqual(len(nautiluses), 2)
        self.assertTrue(all(w.get("new") is True for w in nautiluses))
        self.assertEqual(len(pwas), 2)
        self.assertTrue(all(w.get("new") is True for w in pwas))
        self.assertEqual(len(sweeflows), 1)

    def test_known_app_preserves_hand_fixed_and_honors_explicit_new_false(self):
        self._setup_fake_proc(
            {750: {"argv": ["/usr/bin/app"]}},
            executables={"/usr/local/bin/custom-wrapper", "/usr/bin/single-app"},
        )
        self.write(
            "[[space]]\nname = 'Work'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Work'\n\n"
            "    [[space.group.window]]\n    app = '/usr/local/bin/custom-wrapper --flag'\n"
            "    class = '^CustomApp$'\n\n"
            "    [[space.group.window]]\n    app = '/usr/bin/single-app'\n"
            "    class = '^SingleApp$'\n    new = false\n"
        )
        self._use_clients([
            self._client("0x1", "CustomApp", wid=1, pid=750, at=[0, 0]),
            self._client("0x2", "SingleApp", wid=1, pid=750, at=[10, 0]),
            self._client("0x3", "SingleApp", wid=1, pid=750, at=[20, 0]),
        ])
        code, _, _ = self.run_cli("snapshot", "Work")
        self.assertEqual(code, 0)
        wins = [w for g in self.config()["space"][0]["group"] for w in g["window"]]
        self.assertEqual([w["app"] for w in wins], [
            "/usr/local/bin/custom-wrapper --flag",
            "/usr/bin/single-app",
        ])

    def test_up_passes_cwd_to_launch(self):
        proj = os.path.join(self.tmp.name, "proj")
        os.makedirs(proj, exist_ok=True)
        self.sk.desktop_dirs = lambda: []
        self.write(
            "[[space]]\nname = 'Dev'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Dev'\n\n"
            f"    [[space.group.window]]\n    app = 'python3 app.py'\n    class = '^pyapp$'\n    cwd = '{proj}'\n"
        )
        seen = []
        live = []

        def fake_launch(cmd, cwd=None):
            seen.append((cmd, cwd))
            live.append(self._client("0x1", "pyapp", wid=1))
            return self.sk.Launch()

        self.sk.launch = fake_launch
        self.sk.hypr = lambda *args: json.dumps(live) if args[:1] == ("clients",) else "[]"
        self.sk.dispatch = lambda expr: None

        code, _, _ = self.run_cli("up", "Dev")
        self.assertEqual(code, 0)
        self.assertEqual(seen, [(["python3", "app.py"], proj)])

    # ------------------------------------------------- launch speed & cold browser

    def test_up_fails_fast_on_missing_command(self):
        time.sleep = _REAL_SLEEP
        self.sk.WAIT = 20
        self.sk.desktop_dirs = lambda: []
        self.write(self.space("Broken", 1, "does-not-exist-xyz-999"))
        self._use_clients([])
        t0 = _REAL_MONOTONIC()
        code, out, _ = self.run_cli("up", "Broken")
        elapsed = _REAL_MONOTONIC() - t0
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 2.0, "missing command must fail immediately, not wait 20s")
        self.assertIn("command not found: does-not-exist-xyz-999", out)

    def test_up_fails_fast_when_launched_process_exits_nonzero(self):
        time.sleep = _REAL_SLEEP
        self.sk.WAIT = 20
        self.sk.POLL = 0.05
        self.sk.desktop_dirs = lambda: []
        # Bypass uwsm-app so the test runs a real local failing script.
        orig_which = self.sk.shutil_which
        self.sk.shutil_which = lambda name: None if name == "uwsm-app" else orig_which(name)
        script = os.path.join(self.tmp.name, "fail.sh")
        with open(script, "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(script, 0o755)
        self.write(
            "[[space]]\nname = 'Fail'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Fail'\n\n"
            f"    [[space.group.window]]\n    app = '{script}'\n    class = '^NeverAppears$'\n"
        )
        self._use_clients([])
        t0 = _REAL_MONOTONIC()
        code, out, _ = self.run_cli("up", "Fail")
        elapsed = _REAL_MONOTONIC() - t0
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 2.0, "failing process must stop waiting immediately")
        self.assertIn("exited with status 1", out)

    def test_up_launches_disjoint_apps_in_one_wave_and_prints_timing(self):
        self.sk.desktop_dirs = lambda: []
        self.write(
            "[[space]]\nname = 'Work'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Work'\n\n"
            "    [[space.group.window]]\n    app = 'slack'\n    class = '^Slack$'\n\n"
            "    [[space.group.window]]\n    app = 'foot'\n    class = '^foot$'\n    new = true\n\n"
            "    [[space.group.window]]\n    app = 'foot'\n    class = '^foot$'\n    new = true\n"
        )
        live = []
        launches = []
        wave_sizes = []
        orig_run_wave = self.sk._run_launch_wave

        def spy_wave(wave, settle_until=None):
            wave_sizes.append(len(wave))
            return orig_run_wave(wave, settle_until)

        def fake_launch(cmd, cwd=None):
            launches.append(cmd)
            cls = "Slack" if cmd[0] == "slack" else "foot"
            live.append(self._client(f"0x{len(live) + 1:x}", cls, wid=1))
            return self.sk.Launch()

        self.sk._run_launch_wave = spy_wave
        self.sk.launch = fake_launch
        self.sk.hypr = lambda *args: json.dumps(live) if args[:1] == ("clients",) else "[]"
        self.sk.dispatch = lambda expr: None

        code, out, _ = self.run_cli("up", "Work")
        self.assertEqual(code, 0)
        # Slack + first foot run together in wave 1; second foot (same class) in wave 2.
        self.assertEqual(wave_sizes, [2, 1])
        self.assertEqual(len(launches), 3)
        self.assertRegex(out, r"Opened 1 space\(s\) in \d+\.\ds")

    def test_up_settles_cold_browser_before_second_launch(self):
        bdir = os.path.join(self.tmp.name, "Brave-Browser")
        os.makedirs(bdir, exist_ok=True)
        with open(os.path.join(bdir, "Local State"), "w") as f:
            json.dump({"profile": {"info_cache": {"Default": {"name": "Personal"}}}}, f)
        self.sk.BROWSERS = {
            "brave": {"bins": ["brave"], "dir": bdir, "class": "brave-browser", "webapp": "brave"},
        }
        self.sk._DEFAULT_WEBAPP_BROWSER = "brave"
        self.sk.shutil_which = lambda name: name if name in ("brave", "omarchy-launch-webapp") else None
        self.sk.desktop_dirs = lambda: []
        self.write(
            "[[space]]\nname = 'Mail'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Mail'\n\n"
            "    [[space.group.window]]\n    browser = 'brave'\n    profile = 'Personal'\n"
            "    tabs = ['https://mail.google.com/']\n\n"
            "    [[space.group.window]]\n    app = 'omarchy-launch-webapp https://web.whatsapp.com/'\n"
            "    class = '-web\\.whatsapp\\.com__'\n\n"
            "    [[space.group.window]]\n    app = 'omarchy-launch-webapp https://calendar.google.com/'\n"
            "    class = '-calendar\\.google\\.com__'\n"
        )
        now = [100.0]
        sleeps = []
        sock_path = os.path.join(bdir, "SingletonSocket")
        live = []
        events = []

        def fake_time():
            return now[0]

        def fake_sleep(s):
            sleeps.append(s)
            now[0] += s
            # SingletonSocket appears once the browser finishes cold-start init.
            if len(live) == 1 and not os.path.exists(sock_path):
                open(sock_path, "w").close()

        def fake_launch(cmd, cwd=None):
            events.append(("launch", cmd[0], os.path.exists(sock_path), round(now[0], 2)))
            if cmd[0] == "brave":
                live.append(self._client("0x1", "brave-browser", wid=1))
            elif "whatsapp" in " ".join(cmd):
                live.append(self._client("0x2", "brave-web.whatsapp.com__-Default", wid=1))
            else:
                live.append(self._client("0x3", "brave-calendar.google.com__-Default", wid=1))
            return self.sk.Launch()

        self.sk.time.time = fake_time
        self.sk.time.sleep = fake_sleep
        self.sk.launch = fake_launch
        self.sk.hypr = lambda *args: json.dumps(live) if args[:1] == ("clients",) else "[]"
        self.sk.dispatch = lambda expr: None

        code, _, _ = self.run_cli("up", "Mail")
        self.assertEqual(code, 0)
        self.assertEqual(len(events), 3)
        # First launch was cold (no SingletonSocket).
        self.assertFalse(events[0][2])
        # Second launch (WhatsApp) waited until SingletonSocket existed AND settle elapsed.
        self.assertTrue(events[1][2])
        self.assertGreaterEqual(events[1][3] - events[0][3], self.sk.BROWSER_COLD_SETTLE)
        # Third launch did NOT incur another cold-start settle.
        self.assertLess(events[2][3] - events[1][3], self.sk.BROWSER_COLD_SETTLE)

    # ----------------------------------------------- login redirects & removals

    def test_snapshot_preserves_prelogin_urls(self):
        bdir = os.path.join(self.tmp.name, "Brave-Browser")
        os.makedirs(bdir, exist_ok=True)
        self.sk.BROWSERS = {
            "brave": {"bins": ["brave"], "dir": bdir, "class": "brave-browser", "webapp": "brave"},
        }
        self.sk.profile_names = lambda b: {"Default": "Work"}
        self.sk.session_windows = lambda b, d: [{
            "tabs": [
                # Case 1: OAuth/Authentik SSO redirect (opaque state, positional match)
                "https://auth.corp.example/if/flow/employee-login/?client_id=gl&code_challenge=xyz&state=abc",
                # Case 2: Redirect param pointing at old tab's host
                "https://sso.corp.example/login?redirect_uri=https%3A%2F%2Fci.corp.example%2Fcallback",
                # Case 3: Same-host login page
                "https://wiki.corp.example/users/sign_in",
                # Case 4: Normal navigation (NOT an auth redirect) -> must update
                "https://docs.example.com/new-page",
            ],
            "titles": ["Sign in", "Sign in", "Sign in", "Docs"],
            "active": "Sign in",
        }]
        self.write(
            "[[space]]\nname = 'Work'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Work'\n\n"
            "    [[space.group.window]]\n    browser = 'brave'\n    profile = 'Work'\n"
            "    tabs = [\n"
            "      'https://gitlab.corp.example/team/app/-/pipelines',\n"
            "      'https://ci.corp.example/builds/42',\n"
            "      'https://wiki.corp.example/engineering/runbook',\n"
            "      'https://docs.example.com/old-page',\n"
            "    ]\n"
        )
        self._use_clients([self._client("0x1", "brave-browser", wid=1, pid=801, title="Sign in - Brave")])
        code, out, _ = self.run_cli("snapshot", "Work")
        self.assertEqual(code, 0)
        tabs = self.config()["space"][0]["group"][0]["window"][0]["tabs"]
        self.assertEqual(tabs, [
            "https://gitlab.corp.example/team/app/-/pipelines",
            "https://ci.corp.example/builds/42",
            "https://wiki.corp.example/engineering/runbook",
            "https://docs.example.com/new-page",
        ])
        self.assertIn("kept saved URL (login redirect): https://gitlab.corp.example/team/app/-/pipelines", out)

    def test_snapshot_reports_removed_windows(self):
        self._setup_fake_proc({901: {"argv": ["foot"]}}, executables={"foot", "/usr/bin/sweeflow"})
        self.write(
            "[[space]]\nname = 'Work'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Work'\n\n"
            "    [[space.group.window]]\n    app = 'foot'\n    class = '^foot$'\n    new = true\n\n"
            "    [[space.group.window]]\n    app = '/usr/bin/sweeflow launch com.apple.MobileSMS'\n"
            "    class = '^sweeflow\\-com\\.apple\\.MobileSMS$'\n"
        )
        self._use_clients([self._client("0x1", "foot", wid=1, pid=901)])
        code, out, _ = self.run_cli("snapshot", "Work")
        self.assertEqual(code, 0)
        self.assertIn("(1 removed)", out)
        self.assertIn("removed: /usr/bin/sweeflow launch com.apple.MobileSMS", out)

    # ---------------------------------------------- code-review regression tests

    def test_is_transient_ignores_hyprland_null_handles(self):
        c = self._client("0x1", "foot", wid=1, floating=True, parent="0x0", transientFor="0x0")
        self.assertFalse(self.sk.is_transient(c))
        c_real = self._client("0x2", "foot", wid=1, floating=True, parent="0x55a1b2c3")
        self.assertTrue(self.sk.is_transient(c_real))

    def test_literal_class_rejects_regex_escapes_and_quantifiers(self):
        self.assertEqual(self.sk.literal_class(r"^sweeflow\-com\.apple\.Notes$"), "sweeflow-com.apple.Notes")
        self.assertEqual(self.sk.literal_class(r"^foot\d$"), "")
        self.assertEqual(self.sk.literal_class(r"^a{2}$"), "")
        self.assertEqual(self.sk.literal_class("^foo\\$"), "")

    def test_auth_redirect_avoids_false_positives_and_shares_claimed_across_windows(self):
        for normal in (
            "https://github.com/org/repo/blob/main/src/auth/middleware.py",
            "https://github.com/org/auth-service?ref=main",
            "https://developers.google.com/identity/protocols/oauth2",
            "https://auth.example.com/admin/users",
        ):
            self.assertFalse(self.sk._auth_redirect_targets(normal)[0], normal)

        # Unrelated login page at same tab index (no OAuth/redirect params, different parent domain)
        # must NOT overwrite a closed unrelated tab.
        old_space = {
            "groups": [{"name": "W", "windows": [
                {"browser": "brave", "profile": "Work", "tabs": ["https://example.org/dashboard"]},
            ]}],
        }
        new_groups = [{"name": "W", "windows": [
            {"browser": "brave", "profile": "Work", "tabs": ["https://other-site.net/login"]},
        ]}]
        self.sk._preserve_prelogin_tabs(new_groups, old_space)
        self.assertEqual(new_groups[0]["windows"][0]["tabs"], ["https://other-site.net/login"])

        # Two windows of the same profile share claimed_old: a tab moved to window 2
        # must not be reclaimed by a login redirect in window 1.
        old_space2 = {
            "groups": [{"name": "W", "windows": [
                {"browser": "brave", "profile": "Work", "tabs": ["https://gitlab.corp.example/repo"]},
                {"browser": "brave", "profile": "Work", "tabs": ["https://docs.corp.example/page"]},
            ]}],
        }
        new_groups2 = [{"name": "W", "windows": [
            {"browser": "brave", "profile": "Work", "tabs": ["https://auth.corp.example/if/flow/login/?client_id=x&state=1"]},
            {"browser": "brave", "profile": "Work", "tabs": ["https://gitlab.corp.example/repo"]},
        ]}]
        self.sk._preserve_prelogin_tabs(new_groups2, old_space2)
        self.assertEqual(
            new_groups2[0]["windows"][0]["tabs"],
            ["https://auth.corp.example/if/flow/login/?client_id=x&state=1"],
        )

    def test_resolver_and_launch_edge_cases(self):
        # 1. Chrome installed at /opt/google/chrome/chrome must map to "chrome", not "chromium".
        self.sk.BROWSERS = {
            "chromium": {"bins": ["chromium"], "dir": os.path.join(self.tmp.name, "chromium"), "class": "chromium", "webapp": "chrome"},
            "chrome": {"bins": ["google-chrome-stable"], "dir": os.path.join(self.tmp.name, "chrome"), "class": "google-chrome", "webapp": "chrome"},
        }
        self._setup_fake_proc(
            {
                1: {"argv": ["/opt/google/chrome/chrome --profile-directory=Profile 2 --app-id=" + "a" * 32], "exe": "/opt/google/chrome/chrome"},
                # 2. Child process launched from an AppImage inherits APPIMAGE env,
                #    but its own binary is /usr/bin/foot -> must NOT become the AppImage.
                2: {"argv": ["/usr/bin/foot"], "exe": "/usr/bin/foot", "env": {"APPIMAGE": "/opt/Parent.AppImage", "APPDIR": "/tmp/.mount_Parent"}},
                # 3. SteamAppId=0 must NOT resolve to steam://rungameid/0.
                3: {"argv": ["wine-preloader", "C:\\app.exe"], "env": {"SteamAppId": "0"}},
            },
            executables={"chromium", "google-chrome-stable", "/usr/bin/foot", "/opt/Parent.AppImage", "steam"},
        )
        e1, _ = self.sk.resolve_app({"class": f"chrome-{'a' * 32}-Profile_2", "pid": 1, "title": "PWA"}, [])
        self.assertEqual(e1["app"], f"google-chrome-stable '--profile-directory=Profile 2' --app-id={'a' * 32}")
        e2, _ = self.sk.resolve_app({"class": "foot", "pid": 2, "title": "term"}, [])
        self.assertEqual(e2["app"], "/usr/bin/foot")
        e3, _ = self.sk.resolve_app({"class": "wine_app", "pid": 3, "title": "game"}, [])
        self.assertIsNone(e3)

        # 4. parse_desktop_exec drops flag preceding %c / %i and _unwrap_env handles -S.
        self.assertEqual(self.sk.parse_desktop_exec("kate -caption %c %U"), ["kate"])
        self.assertEqual(self.sk._unwrap_env(["env", "-S", "FOO=1 bar --baz"]), ("bar", ["--baz"], None))

        # 5. Overlapping regexes in _split_waves must not share a wave.
        waves = self.sk._split_waves([
            {"conflict_key": ("pattern", "foot"), "pattern": "foot"},
            {"conflict_key": ("pattern", "^footclient$"), "pattern": "^footclient$"},
        ])
        self.assertEqual([len(w) for w in waves], [1, 1])

        # 6. Stale SingletonLock pointing to a dead PID must treat browser as cold.
        bdir = os.path.join(self.tmp.name, "stale-brave")
        os.makedirs(bdir, exist_ok=True)
        open(os.path.join(bdir, "SingletonSocket"), "w").close()
        os.symlink("host-99999999", os.path.join(bdir, "SingletonLock"))
        self.sk.BROWSERS = {"brave": {"bins": ["brave"], "dir": bdir, "class": "brave-browser", "webapp": "brave"}}
        self.assertFalse(self.sk.browser_running("brave", []))

        # 7. launch() resolves relative ./tool against cwd before passing to uwsm-app.
        proj = os.path.join(self.tmp.name, "relproj")
        os.makedirs(proj, exist_ok=True)
        tool = os.path.join(proj, "mytool")
        with open(tool, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(tool, 0o755)
        self.sk.executable_ok = lambda p, c=None: p == tool
        self.sk.shutil_which = lambda name: "/usr/bin/uwsm-app" if name == "uwsm-app" else None
        spawned = []
        orig_popen = self.sk.subprocess.Popen
        try:
            class DummyProc:
                def poll(self):
                    return 0
            def spy_popen(args, **kwargs):
                spawned.append((args, kwargs.get("cwd")))
                return DummyProc()
            self.sk.subprocess.Popen = spy_popen
            ln = self.sk.launch(["./mytool", "--ok"], cwd=proj)
            self.assertIsNone(ln.error)
            self.assertEqual(spawned, [(["uwsm-app", "--", tool, "--ok"], proj)])
        finally:
            self.sk.subprocess.Popen = orig_popen

    def test_up_ejects_single_window_second_group_from_previous_group(self):
        self.sk.desktop_dirs = lambda: []
        self.write(
            "[[space]]\nname = 'Two'\nworkspace = 1\n\n"
            "  [[space.group]]\n  name = 'G1'\n\n"
            "    [[space.group.window]]\n    app = 'slack'\n    class = '^Slack$'\n\n"
            "    [[space.group.window]]\n    app = 'foot'\n    class = '^foot$'\n    new = true\n\n"
            "  [[space.group]]\n  name = 'G2'\n\n"
            "    [[space.group.window]]\n    app = 'gimp'\n    class = '^gimp$'\n"
        )
        live = []
        dispatched = []

        def fake_launch(cmd, cwd=None):
            cls = {"slack": "Slack", "foot": "foot", "gimp": "gimp"}[cmd[0]]
            addr = f"0x{len(live) + 1:x}"
            # Simulate Hyprland spawning Group 2's gimp inside Group 1's active group.
            grouped = ["0x1", "0x2", addr] if cls == "gimp" else []
            live.append(self._client(addr, cls, wid=1, grouped=grouped))
            return self.sk.Launch()

        def fake_dispatch(expr):
            dispatched.append(expr)
            if "out_of_group = true" in expr:
                for c in live:
                    if c["class"] == "gimp":
                        c["grouped"] = []

        self.sk.launch = fake_launch
        self.sk.hypr = lambda *args: json.dumps(live) if args[:1] == ("clients",) else "[]"
        self.sk.dispatch = fake_dispatch

        code, _, _ = self.run_cli("up", "Two")
        self.assertEqual(code, 0)
        gimp = next(c for c in live if c["class"] == "gimp")
        self.assertEqual(gimp["grouped"], [], "Group 2's sole window must be ejected out of Group 1")
        self.assertTrue(any("out_of_group = true" in d for d in dispatched))

    def test_browser_restores_on_startup_respects_managed_policy(self):
        bdir = os.path.join(self.tmp.name, "Brave")
        pdir = os.path.join(bdir, "Default")
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "Preferences"), "w") as f:
            json.dump({"profile": {"exit_type": "Normal"}, "session": {"restore_on_startup": 1}}, f)
        self.sk.session_windows = lambda b, d: [{"tabs": ["https://a.test/"], "titles": ["A"], "active": "A"}]
        b = {"dir": bdir}
        # Without managed policy, Preferences restore_on_startup=1 warns.
        self.assertTrue(self.sk.browser_restores_on_startup("brave", b, "Default"))

        # Managed policy RestoreOnStartup=5 overrides Preferences -> no false warning.
        pol_dir = os.path.join(self.tmp.name, "policies")
        os.makedirs(pol_dir, exist_ok=True)
        with open(os.path.join(pol_dir, "user.json"), "w") as f:
            json.dump({"RestoreOnStartup": 5}, f)
        self.sk.browser_policy_dirs = lambda bname: [pol_dir] if bname == "brave" else []
        self.assertFalse(self.sk.browser_restores_on_startup("brave", b, "Default"))

        # Managed policy RestoreOnStartup=1 overrides Preferences restore_on_startup=5 -> warns.
        with open(os.path.join(pdir, "Preferences"), "w") as f:
            json.dump({"profile": {"exit_type": "Normal"}, "session": {"restore_on_startup": 5}}, f)
        with open(os.path.join(pol_dir, "user.json"), "w") as f:
            json.dump({"RestoreOnStartup": 1}, f)
        self.assertTrue(self.sk.browser_restores_on_startup("brave", b, "Default"))

    def test_browser_match_handles_dynamic_spa_titles_like_grafana(self):
        self.sk.BROWSERS = {"brave": {"bins": [], "dir": "", "class": "brave-browser", "webapp": "brave"}}
        # Case 1: SNSS still has initial app shell title 'Grafana' while window shows full dashboard title.
        sw_shell = {
            "tabs": ["https://grafana.example.co/d/default-home-dashboard/home?refresh=1m"],
            "titles": ["Grafana"],
            "active": "Grafana",
            "active_url": "https://grafana.example.co/d/default-home-dashboard/home?refresh=1m",
        }
        win = [{"address": "0x1", "class": "brave-browser", "title": "Overview - Dashboards - Grafana - Brave"}]
        m = self.sk.match_browser_windows(win, [("brave", "Work", sw_shell)])
        self.assertIn("0x1", m)
        self.assertEqual(m["0x1"][2]["tabs"], sw_shell["tabs"])

        # Case 2: SNSS has empty title (before JS updated document.title) -> host label matches.
        sw_empty = {
            "tabs": ["https://grafana.example.co/d/default-home-dashboard/home?refresh=1m"],
            "titles": [""],
            "active": "",
            "active_url": "https://grafana.example.co/d/default-home-dashboard/home?refresh=1m",
        }
        m2 = self.sk.match_browser_windows(win, [("brave", "Work", sw_empty)])
        self.assertIn("0x1", m2)

        # Case 3: Ambiguity guard — two identical-scoring Grafana windows competing for 1 candidate must not guess.
        two_wins = [
            {"address": "0x1", "class": "brave-browser", "title": "CPU - Dashboards - Grafana - Brave"},
            {"address": "0x2", "class": "brave-browser", "title": "RAM - Dashboards - Grafana - Brave"},
        ]
        self.assertEqual(self.sk.match_browser_windows(two_wins, [("brave", "Work", sw_empty)]), {})

        # Case 4: Two distinct dashboards disambiguated by URL path tokens.
        sw_a = {
            "tabs": ["https://grafana.example.co/d/billing-metrics/billing"],
            "titles": ["Grafana"],
            "active": "Grafana",
            "active_url": "https://grafana.example.co/d/billing-metrics/billing",
        }
        sw_b = {
            "tabs": ["https://grafana.example.co/d/alerts-feed/alerts"],
            "titles": ["Grafana"],
            "active": "Grafana",
            "active_url": "https://grafana.example.co/d/alerts-feed/alerts",
        }
        wins_ab = [
            {"address": "0x1", "class": "brave-browser", "title": "Alerts - Dashboards - Grafana - Brave"},
            {"address": "0x2", "class": "brave-browser", "title": "Billing - Dashboards - Grafana - Brave"},
        ]
        m4 = self.sk.match_browser_windows(wins_ab, [("brave", "Work", sw_a), ("brave", "Work", sw_b)])
        self.assertEqual(m4["0x1"][2]["tabs"], sw_b["tabs"])
        self.assertEqual(m4["0x2"][2]["tabs"], sw_a["tabs"])

    def test_delete_then_resave_carries_pins_and_merges_save_rename(self):
        self._setup_fake_proc(
            {100: {"argv": ["foot"]}, 101: {"argv": ["slack"]}},
            executables={"foot", "slack"},
        )
        self.write(
            self.space("Main", 1, "foot")
            + "[[space]]\nname = 'Chat'\nworkspace = 2\npin = ['^Slack$', '^Discord$']\n\n"
            + "  [[space.group]]\n  name = 'Chat'\n\n"
            + "    [[space.group.window]]\n    app = 'slack'\n    class = '^Slack$'\n\n"
        )
        self._use_clients([
            self._client("0x1", "foot", wid=1, pid=100),
            self._client("0x2", "Slack", wid=2, pid=101),
        ])
        # Delete Chat -> pins are gone while deleted.
        code, _, _ = self.run_cli("delete", "Chat")
        self.assertEqual(code, 0)
        h_after_delete = len(self.history())

        # Save workspace 2 (Slack is open): carries '^Slack$' by class match!
        code, out, _ = self.run_cli("snapshot", "#2")
        self.assertEqual(code, 0)
        self.assertIn("kept pin(s)", out)
        ws2 = next(s for s in self.config()["space"] if s["workspace"] == 2)
        self.assertEqual(ws2["pin"], ["^Slack$"])

        # Rename 'Workspace 2' back to 'Chat' within 60s:
        # 1) carries remaining '^Discord$' pin by name match without duplicating '^Slack$'
        # 2) merges into the saveNew version instead of burning a second history slot.
        code, _, _ = self.run_cli("rename", "Workspace 2", "Chat")
        self.assertEqual(code, 0)
        chat = next(s for s in self.config()["space"] if s["name"] == "Chat")
        self.assertEqual(chat["pin"], ["^Slack$", "^Discord$"])
        self.assertEqual(len(self.history()), h_after_delete + 1)

        # Direct `rename #3 Comms` on an unsaved workspace writes only ONE version.
        self._use_clients([
            self._client("0x1", "foot", wid=1, pid=100),
            self._client("0x2", "Slack", wid=2, pid=101),
            self._client("0x3", "foot", wid=3, pid=100),
        ])
        before_n = len(self.history())
        code, _, _ = self.run_cli("rename", "#3", "Comms")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.history()), before_n + 1)
        self.assertEqual(self.history()[0]["event"], {"kind": "saveNew", "names": ["Comms"]})

    def test_up_stops_after_grace_when_launcher_exits_cleanly_without_window(self):
        self.sk.desktop_dirs = lambda: []
        self.sk.WAIT = 20
        self.sk.EXIT_GRACE = 2.0
        self.sk.POLL = 0.2
        self.write(
            "[[space]]\nname = 'Bad'\nworkspace = 9\n\n  [[space.group]]\n  name = 'Bad'\n\n"
            "    [[space.group.window]]\n    app = 'true'\n    class = '^nothing$'\n    new = true\n"
        )
        now = [100.0]

        def fake_time():
            return now[0]

        def fake_sleep(s):
            now[0] += s

        class ExitedProc:
            pid = -1
            def poll(self):
                return 0

        self.sk.time.time = fake_time
        self.sk.time.sleep = fake_sleep
        self.sk.launch = lambda cmd, cwd=None: self.sk.Launch(proc=ExitedProc())
        self._use_clients([])

        code, out, _ = self.run_cli("up", "Bad")
        self.assertEqual(code, 0)
        self.assertIn("exited without opening a window", out)
        elapsed = now[0] - 100.0
        self.assertGreaterEqual(elapsed, self.sk.EXIT_GRACE)
        self.assertLess(elapsed, 5.0, "clean exit without window must not wait full WAIT (20s)")

    def test_up_handoff_within_grace_and_live_process_past_grace_both_succeed(self):
        self.sk.desktop_dirs = lambda: []
        self.sk.WAIT = 20
        self.sk.EXIT_GRACE = 2.0
        self.sk.POLL = 0.25

        # Case 1: launcher exits 0 immediately, daemon opens window 0.75s later (within grace).
        self.write(
            "[[space]]\nname = 'Handoff'\nworkspace = 1\n\n  [[space.group]]\n  name = 'Handoff'\n\n"
            "    [[space.group.window]]\n    app = 'sweeflow launch com.example.App'\n    class = '^sweeflow-app$'\n"
        )
        now = [200.0]
        live = []

        class ExitedProc:
            pid = -1
            def poll(self):
                return 0

        def fake_sleep(s):
            now[0] += s
            if now[0] - 200.0 >= 0.75 and not live:
                live.append(self._client("0x1", "sweeflow-app", wid=1))

        self.sk.time.time = lambda: now[0]
        self.sk.time.sleep = fake_sleep
        self.sk.launch = lambda cmd, cwd=None: self.sk.Launch(proc=ExitedProc())
        self.sk.hypr = lambda *a: json.dumps(live) if a[:1] == ("clients",) else "[]"
        self.sk.dispatch = lambda expr: None

        code, out, _ = self.run_cli("up", "Handoff")
        self.assertEqual(code, 0)
        self.assertIn("+ sweeflow launch com.example.App", out)

        # Case 2: slow app stays alive past EXIT_GRACE (opens at 4.0s) -> keeps full WAIT.
        self.write(
            "[[space]]\nname = 'Slow'\nworkspace = 2\n\n  [[space.group]]\n  name = 'Slow'\n\n"
            "    [[space.group.window]]\n    app = 'slowapp'\n    class = '^SlowApp$'\n"
        )
        now[0] = 300.0
        live.clear()

        class AliveProc:
            pid = -1
            def poll(self):
                return None

        def fake_sleep_slow(s):
            now[0] += s
            if now[0] - 300.0 >= 4.0 and not live:
                live.append(self._client("0x2", "SlowApp", wid=2))

        self.sk.time.sleep = fake_sleep_slow
        self.sk.launch = lambda cmd, cwd=None: self.sk.Launch(proc=AliveProc())

        code, out, _ = self.run_cli("up", "Slow")
        self.assertEqual(code, 0)
        self.assertIn("+ slowapp", out)
        self.assertGreaterEqual(now[0] - 300.0, 4.0)

    def test_up_real_true_command_stops_after_exit_grace(self):
        time.sleep = _REAL_SLEEP
        self.sk.WAIT = 20
        self.sk.EXIT_GRACE = 0.25
        self.sk.POLL = 0.05
        self.sk.desktop_dirs = lambda: []
        orig_which = self.sk.shutil_which
        self.sk.shutil_which = lambda name: None if name == "uwsm-app" else orig_which(name)
        self.write(
            "[[space]]\nname = 'Bad'\nworkspace = 9\n\n  [[space.group]]\n  name = 'Bad'\n\n"
            "    [[space.group.window]]\n    app = 'true'\n    class = '^nothing$'\n    new = true\n"
        )
        self._use_clients([])
        t0 = _REAL_MONOTONIC()
        code, out, _ = self.run_cli("up", "Bad")
        elapsed = _REAL_MONOTONIC() - t0
        self.assertEqual(code, 0)
        self.assertIn("exited without opening a window", out)
        self.assertLess(elapsed, 2.0)

    # -------------------------------------------------------- permissions

    def _mode(self, path):
        return stat.S_IMODE(os.lstat(path).st_mode)

    def test_private_permissions_on_create_under_permissive_umask(self):
        old_umask = os.umask(0o022)
        try:
            self.sk.MERGE_SECONDS = -1
            cfg = {"settings": {}, "spaces": [
                {"name": "Work", "workspace": 1, "monitor": "", "pin": [], "groups": [
                    {"name": "Work", "windows": [
                        {"browser": "brave", "profile": "Work", "tabs": ["https://example.com/?token=secret"]},
                        {"app": "myapp --api-key=secret", "class": "^myapp$"},
                    ]}
                ]}
            ]}
            self.assertEqual(self.sk.save(cfg, "Saved Work", "snapshot"), "saved")
            self.assertEqual(self._mode(self.sk.CONFIG), 0o600)
            self.assertEqual(self._mode(self.sk.history_path()), 0o600)

            # Second save with umask 0000 creates a backup; every artifact must still be 0600.
            os.umask(0o000)
            cfg["spaces"][0]["name"] = "Work2"
            self.assertEqual(self.sk.save(cfg, "Renamed", "rename"), "saved")
            baks = self.sk.backups()
            self.assertEqual(len(baks), 1)
            self.assertEqual(self._mode(self.sk.CONFIG), 0o600)
            self.assertEqual(self._mode(self.sk.history_path()), 0o600)
            self.assertEqual(self._mode(baks[0]), 0o600)
        finally:
            os.umask(old_umask)

    def test_copy_private_does_not_inherit_loose_mode_and_preserves_mtime(self):
        src = os.path.join(self.tmp.name, "src.toml")
        dst = os.path.join(self.tmp.name, "dst.toml.bak.1")
        with open(src, "w") as f:
            f.write("secret = 'token'\n")
        os.chmod(src, 0o644)
        os.utime(src, (1700000000, 1700000000))
        old_umask = os.umask(0o000)
        try:
            self.sk.copy_private(src, dst)
        finally:
            os.umask(old_umask)
        self.assertEqual(self._mode(dst), 0o600)
        with open(dst) as f:
            self.assertEqual(f.read(), "secret = 'token'\n")
        self.assertEqual(int(os.stat(dst).st_mtime), 1700000000)

    def test_existing_loose_config_history_and_backups_are_migrated(self):
        # Simulate legacy 0644/0640/0664 artifacts from an older version.
        self.write(self.space("Work", 1, "foot"))
        hist = self.sk.history_path()
        with open(hist, "w") as f:
            json.dump({"current": {"action": "Saved", "time": "2026-01-01T00:00:00"}, "versions": {}}, f)
        bak1 = self.sk.CONFIG + ".bak.1700000000000000001"
        bak2 = self.sk.CONFIG + ".bak.1700000000000000002"
        with open(bak1, "w") as f:
            f.write(self.space("Old1", 1, "foot"))
        with open(bak2, "w") as f:
            f.write(self.space("Old2", 1, "foot"))
        os.chmod(self.sk.CONFIG, 0o644)
        os.chmod(hist, 0o640)
        os.chmod(bak1, 0o664)
        os.chmod(bak2, 0o755)

        # Even a read-only CLI command migrates all of them to 0600.
        self.use(FakeHyprland({1: ["foot"]}))
        code, _, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertEqual(self._mode(self.sk.CONFIG), 0o600)
        self.assertEqual(self._mode(hist), 0o600)
        self.assertEqual(self._mode(bak1), 0o600)
        self.assertEqual(self._mode(bak2), 0o600)
        self.assertEqual(self._mode(os.path.join(self.tmp.name, "spacekeeper-changed")), 0o600)
        self.assertEqual(self._mode(os.path.join(self.tmp.name, "spacekeeper-busy")), 0o600)

        # Unchanged save() also migrates if permissions were loosened again (e.g. by an editor).
        cfg = self.sk.load()
        self.sk.save(cfg)  # write canonical form first
        os.chmod(self.sk.CONFIG, 0o644)
        os.chmod(hist, 0o644)
        os.chmod(bak1, 0o644)
        self.assertEqual(self.sk.save(cfg), "unchanged")
        self.assertEqual(self._mode(self.sk.CONFIG), 0o600)
        self.assertEqual(self._mode(hist), 0o600)
        self.assertEqual(self._mode(bak1), 0o600)

    def test_runtime_files_use_private_permissions(self):
        old_umask = os.umask(0o000)
        old_sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "testsig"
        try:
            self.write(self.space("Work", 1, "foot"))
            self.use(FakeHyprland({1: ["foot"]}))
            code, _, _ = self.run_cli("up", "--once-per-session")
            self.assertEqual(code, 0)
            self.assertEqual(self._mode(os.path.join(self.tmp.name, "spacekeeper-lock")), 0o600)
            self.assertEqual(self._mode(os.path.join(self.tmp.name, "spacekeeper-opened-testsig")), 0o600)
            self.sk.set_busy("up", ["Work"])
            self.sk.mark_changed()
            self.assertEqual(self._mode(os.path.join(self.tmp.name, "spacekeeper-busy")), 0o600)
            self.assertEqual(self._mode(os.path.join(self.tmp.name, "spacekeeper-changed")), 0o600)
        finally:
            if old_sig is None:
                os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            else:
                os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = old_sig
            os.umask(old_umask)

    def test_tighten_private_does_not_follow_symlinks(self):
        target = os.path.join(self.tmp.name, "outside.txt")
        with open(target, "w") as f:
            f.write("keep mode\n")
        os.chmod(target, 0o644)
        link = self.sk.CONFIG + ".bak.9999999999999999999"
        os.symlink(target, link)
        self.sk.migrate_private_files()
        self.assertEqual(self._mode(target), 0o644)


if __name__ == "__main__":
    unittest.main()
