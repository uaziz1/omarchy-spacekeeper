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
import struct
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout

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
        self.sk.blocks = lambda: [(0, "eDP-1", "Laptop")]
        self.sk.time.sleep = lambda s: None

    def tearDown(self):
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
        for i in range(14):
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


if __name__ == "__main__":
    unittest.main()
