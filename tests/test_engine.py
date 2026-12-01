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
    def space(name, ws, cls):
        return (f"[[space]]\nname = '{name}'\nworkspace = {ws}\n\n  [[space.group]]\n  name = '{name}'\n\n"
                f"    [[space.group.window]]\n    app = '{cls}'\n    class = '^{cls}$'\n\n")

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
