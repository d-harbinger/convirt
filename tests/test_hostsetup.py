"""Tests for letting libvirt's QEMU open an NVIDIA GPU, without root."""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from convirtlib import hostsetup  # noqa: E402
from convirtlib.manager import Files, Manager, Vm  # noqa: E402

# The cgroup_device_acl part of libvirt's qemu.conf as it ships, around it
# enough of the file to show the rest is left alone.
SHIPPED = """\
# Master configuration file for the QEMU driver.
#
#user = "qemu"
#
# This will only need setting if newer QEMU suddenly
# wants some device we don't already know about.
#
#cgroup_device_acl = [
#    "/dev/null", "/dev/full", "/dev/zero",
#    "/dev/random", "/dev/urandom",
#    "/dev/ptmx", "/dev/userfaultfd"
#]
#
# RDMA migration requires the following extra files to be added to the list:
#   "/dev/infiniband/rdma_cm",
#
#seccomp_sandbox = 1
"""
NVIDIA = ["/dev/nvidiactl", "/dev/nvidia-modeset", "/dev/nvidia0",
          "/dev/dri/renderD128"]
DEFAULTS = ["/dev/null", "/dev/full", "/dev/zero", "/dev/random",
            "/dev/urandom", "/dev/ptmx", "/dev/userfaultfd"]


def accept(_devices):
    """Stands in for the device check, which needs the real devices."""


class EditTest(unittest.TestCase):
    def test_shipped_defaults_become_active_with_the_devices(self):
        text = hostsetup.edit(SHIPPED, NVIDIA)
        self.assertEqual(hostsetup.allowed(text), DEFAULTS + NVIDIA)
        self.assertIn(hostsetup.MARK, text)
        # The comments and every other line stay as they were.
        self.assertTrue(text.startswith(SHIPPED.split("#]\n")[0] + "#]\n"))
        self.assertTrue(text.endswith(SHIPPED.split("#]\n")[1]))

    def test_an_active_list_gains_only_what_it_lacks(self):
        active = SHIPPED + 'cgroup_device_acl = [\n    "/dev/null",\n' \
            '    "/dev/kvm", "/dev/nvidiactl"\n]\n'
        text = hostsetup.edit(active, NVIDIA)
        self.assertEqual(hostsetup.allowed(text),
                         ["/dev/null", "/dev/kvm"] + NVIDIA)
        self.assertEqual(len(hostsetup.ACTIVE.findall(text)), 1)

    def test_missing_tells_what_is_left_to_allow(self):
        self.assertEqual(hostsetup.missing(SHIPPED, NVIDIA), NVIDIA)
        self.assertEqual(hostsetup.missing(
            hostsetup.edit(SHIPPED, NVIDIA), NVIDIA), [])

    def test_a_file_without_any_list_is_not_guessed_at(self):
        with self.assertRaises(ValueError):
            hostsetup.edit("#user = \"qemu\"\n", NVIDIA)


class DeviceCheckTest(unittest.TestCase):
    def test_only_nvidia_and_render_devices_pass(self):
        for bad in ("/etc/shadow", "/dev/sda", "/dev/kvm", "/dev/mem",
                    "/dev/nvidia0/../sda", "/dev/dri/../sda",
                    "/dev/nvidia0 /dev/sda", "dev/nvidiactl", ""):
            with self.assertRaises(ValueError, msg=bad):
                hostsetup.check_devices([bad])
        with self.assertRaises(ValueError):
            hostsetup.check_devices([])

    def test_a_device_must_exist_as_a_character_device(self):
        with self.assertRaises(ValueError):
            hostsetup.check_devices(["/dev/nvidia9999"])

    @unittest.skipUnless(os.path.exists("/dev/dri/renderD128"),
                         "no render node on this machine")
    def test_a_real_render_node_passes(self):
        hostsetup.check_devices(["/dev/dri/renderD128"])


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conf = os.path.join(self.tmp.name, "qemu.conf")
        self.backup = self.conf + ".convirt-backup"
        with open(self.conf, "w") as handle:
            handle.write(SHIPPED)
        os.chmod(self.conf, 0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        with open(self.conf) as handle:
            return handle.read()

    def test_apply_then_undo_returns_the_file(self):
        said = hostsetup.apply(NVIDIA, self.conf, self.backup, accept)
        self.assertIn("/dev/nvidiactl", said)
        self.assertEqual(hostsetup.missing(self.read(), NVIDIA), [])
        self.assertEqual(os.stat(self.conf).st_mode & 0o777, 0o600)
        self.assertEqual(hostsetup.apply(NVIDIA, self.conf, self.backup,
                                         accept), "already allowed")
        hostsetup.undo(self.conf, self.backup)
        self.assertEqual(self.read(), SHIPPED)
        self.assertFalse(os.path.exists(self.backup))

    def test_a_second_apply_keeps_the_first_backup(self):
        hostsetup.apply(NVIDIA[:1], self.conf, self.backup, accept)
        hostsetup.apply(NVIDIA, self.conf, self.backup, accept)
        hostsetup.undo(self.conf, self.backup)
        self.assertEqual(self.read(), SHIPPED)

    def test_undo_without_a_setup_refuses(self):
        with self.assertRaises(ValueError):
            hostsetup.undo(self.conf, self.backup)

    def test_apply_checks_devices_first(self):
        with self.assertRaises(ValueError):
            hostsetup.apply(["/etc/shadow"], self.conf, self.backup)
        self.assertEqual(self.read(), SHIPPED)

    def test_restart_only_a_running_daemon(self):
        calls = []

        def run(command, check=False):
            calls.append(command)
            active = command[:2] == ["systemctl", "is-active"] \
                and command[-1] == "libvirtd.service"
            return subprocess.CompletedProcess(command, 0 if active else 3)
        self.assertEqual(hostsetup.restart(run), "libvirtd.service")
        self.assertIn(["systemctl", "restart", "libvirtd.service"], calls)
        self.assertNotIn(["systemctl", "restart", "virtqemud.service"], calls)

    def test_the_program_refuses_to_run_as_a_user(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        self.assertEqual(hostsetup.main(["hostsetup.py", "undo"]), 2)


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dev = os.path.join(self.tmp.name, "dev")
        os.mkdir(self.dev)
        for name in ("nvidiactl", "nvidia-modeset", "nvidia0"):
            open(os.path.join(self.dev, name), "w").close()
        vms = os.path.join(self.tmp.name, "vms")
        os.mkdir(vms)
        self.manager = Manager(Files(vms), os.path.join(self.tmp.name, "s"),
                               {"dirs": ()}, family=None)
        self.manager.host_paths = {
            "dev": self.dev, "conf": os.path.join(self.tmp.name, "none")}
        self.system = Vm("qemu:///system", "guest", False)
        self.render = [{"node": "/dev/dri/renderD128", "driver": "nvidia",
                        "usable": True}]
        self.devices = [os.path.join(self.dev, n) for n in
                        ("nvidiactl", "nvidia-modeset", "nvidia0")] \
            + ["/dev/dri/renderD128"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_needed_only_for_a_system_vm_on_nvidia(self):
        self.assertEqual(self.manager.host_setup(self.system, self.render),
                         self.devices)
        session = Vm("qemu:///session", "guest", False)
        self.assertIsNone(self.manager.host_setup(session, self.render))
        amd = [dict(self.render[0], driver="amdgpu")]
        self.assertIsNone(self.manager.host_setup(self.system, amd))
        self.assertIsNone(self.manager.host_setup(self.system, None))

    def test_a_readable_qemu_conf_decides(self):
        conf = os.path.join(self.tmp.name, "qemu.conf")
        with open(conf, "w") as handle:
            handle.write(hostsetup.edit(SHIPPED, self.devices))
        self.manager.host_paths["conf"] = conf
        self.assertIsNone(self.manager.host_setup(self.system, self.render))

    def test_recorded_setup_counts_when_the_file_is_root_only(self):
        self.manager.host_setup_finished("apply", self.devices)
        self.assertIsNone(self.manager.host_setup(self.system, self.render))
        self.manager.host_setup_finished("undo")
        self.assertEqual(self.manager.host_setup(self.system, self.render),
                         self.devices)

    def test_the_command_goes_through_pkexec(self):
        command = self.manager.host_setup_command("apply", self.devices)
        self.assertEqual(command[0], "pkexec")
        self.assertTrue(os.path.isabs(command[1]))
        self.assertEqual(command[2:4], ["-I", hostsetup.__file__])
        self.assertEqual(command[4:], ["apply"] + self.devices)


if __name__ == "__main__":
    unittest.main()
