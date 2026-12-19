"""Tests for getting a VM whose start failed back to settings that start."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from convirtlib import cli, core  # noqa: E402
from convirtlib.manager import Files, Manager  # noqa: E402
from test_switches import SPICE_VM  # noqa: E402


class FussyFiles(Files):
    """A host on which QEMU will not start a VM with 3D on, as with an
    NVIDIA GPU that libvirt's QEMU cannot open."""

    def power(self, vm, action):
        if action == "start":
            with open(self._path(vm)) as handle:
                if core.values(core.parse(handle.read()))["accel3d"] == "on":
                    raise RuntimeError(
                        "internal error: process exited while connecting "
                        "to monitor: qemu-system-x86_64: egl: "
                        "eglInitialize failed: EGL_NOT_INITIALIZED")
        super().power(vm, action)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vms = os.path.join(self.tmp.name, "vms")
        os.mkdir(self.vms)
        with open(os.path.join(self.vms, "sample.xml"), "w") as handle:
            handle.write(SPICE_VM)
        self.state = os.path.join(self.tmp.name, "state")
        self.manager = Manager(FussyFiles(self.vms), self.state,
                               {"dirs": ()}, family=None)
        self.vm = self.manager.find("sample")

    def tearDown(self):
        self.tmp.cleanup()

    def accel3d(self):
        return core.values(self.manager.stored(self.vm))["accel3d"]

    def test_nothing_to_go_back_to_at_first(self):
        self.assertIsNone(self.manager.recovery(self.vm))

    def test_failed_start_goes_back_to_the_last_good_start(self):
        self.manager.start(self.vm)
        self.manager.force_off(self.vm)
        self.manager.change(self.vm, "accel3d", "on")
        self.manager.change(self.vm, "clipboard", "off")
        with self.assertRaises(RuntimeError):
            self.manager.start(self.vm)
        self.assertEqual(self.manager.recovery(self.vm), "last start")

        self.manager.restore_last_start(self.vm)
        self.assertEqual(self.accel3d(), "off")
        self.assertEqual(core.values(self.manager.stored(self.vm))
                         ["clipboard"], "on", "every change since, not one")
        self.manager.start(self.vm)
        self.assertTrue(self.manager.refresh_running(self.vm))

        # Going back is itself a change, so undo returns to the failing one.
        self.manager.force_off(self.vm)
        self.manager.undo(self.vm)
        self.assertEqual(self.accel3d(), "on")

    def test_without_a_good_start_undo_is_offered(self):
        self.manager.change(self.vm, "accel3d", "on")
        with self.assertRaises(RuntimeError):
            self.manager.start(self.vm)
        self.assertEqual(self.manager.recovery(self.vm), "undo")

    def test_a_failed_start_keeps_the_last_good_one(self):
        self.manager.start(self.vm)
        self.manager.force_off(self.vm)
        self.manager.change(self.vm, "accel3d", "on")
        with self.assertRaises(RuntimeError):
            self.manager.start(self.vm)
        path = os.path.join(self.state, "session-sample", "last-start.xml")
        with open(path) as handle:
            self.assertEqual(core.values(core.parse(handle.read()))
                             ["accel3d"], "off")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_cli_names_the_way_back(self):
        self.manager.change(self.vm, "accel3d", "on")
        printed = []
        plain = cli.Files
        cli.Files = FussyFiles
        cli.print = lambda *args, **_kw: printed.append(" ".join(args))
        try:
            code = cli.main(["--files", self.vms, "--backups", self.state,
                             "start", "sample"])
        finally:
            cli.Files = plain
            del cli.print
        self.assertEqual(code, 1)
        self.assertIn("EGL_NOT_INITIALIZED", printed[0])
        self.assertIn("convirt undo sample", printed[1])


if __name__ == "__main__":
    unittest.main()
