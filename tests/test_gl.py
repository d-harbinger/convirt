"""Tests for finding out, before 3D is turned on, whether the host can run it."""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from convirtlib import check, core, packages  # noqa: E402
from convirtlib.manager import (  # noqa: E402
    Files, Manager, gl_probe, render_nodes)
from test_switches import SPICE_VM  # noqa: E402

NODE = {"node": "/dev/dri/renderD128", "driver": "amdgpu", "usable": True}
HARDWARE = dict(NODE, gl={"ok": True, "stage": "done", "detail": "",
                          "renderer": "AMD Radeon RX 7600 (radeonsi)"})
SOFTWARE = dict(NODE, driver="vmwgfx", gl={
    "ok": True, "stage": "done", "detail": "",
    "renderer": "llvmpipe (LLVM 23.1.6, 256 bits)"})
BROKEN = dict(NODE, driver="nvidia", gl={
    "ok": False, "stage": "egl", "renderer": "",
    "detail": "eglInitialize failed: EGL_NOT_INITIALIZED"})
UNTESTED = dict(NODE, gl={"ok": None, "detail": "the OpenGL test gave no answer"})


def ran(stdout="", returncode=0):
    def run(command, **_kwargs):
        return subprocess.CompletedProcess(command, returncode, stdout, "")
    return run


class GlProblemTest(unittest.TestCase):
    def test_hardware_and_unknown_are_no_problem(self):
        self.assertIsNone(core.gl_problem(None))
        self.assertIsNone(core.gl_problem([NODE]))
        self.assertIsNone(core.gl_problem([HARDWARE]))
        self.assertIsNone(core.gl_problem([UNTESTED]))

    def test_each_reason_is_named(self):
        self.assertIn("no GPU render node", core.gl_problem([]))
        self.assertIn("cannot be opened",
                      core.gl_problem([dict(NODE, usable=False)]))
        self.assertIn("EGL_NOT_INITIALIZED", core.gl_problem([BROKEN]))
        problem = core.gl_problem([SOFTWARE])
        self.assertIn("no hardware 3D", problem)
        self.assertIn("vmwgfx", problem)
        self.assertIn("llvmpipe", problem)
        self.assertNotIn("LLVM 23", problem)

    def test_switch_is_fixed_off_when_the_host_cannot(self):
        root = core.parse(SPICE_VM)
        for node in (SOFTWARE, BROKEN):
            state = core.read_state(root, {"render": [node]})["accel3d"]
            self.assertEqual((state["value"], state["enabled"]),
                             ("off", False))
        state = core.read_state(root, {"render": [HARDWARE]})["accel3d"]
        self.assertTrue(state["enabled"])

    def test_switch_set_on_a_host_that_cannot_can_be_turned_off(self):
        root = core.parse(SPICE_VM)
        core.apply(root, "accel3d", "on")
        state = core.read_state(root, {"render": [BROKEN]})["accel3d"]
        self.assertEqual((state["value"], state["enabled"]), ("on", True))
        self.assertTrue(state["meaning"].startswith("set, but"))


class ChangeGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vms = os.path.join(self.tmp.name, "vms")
        os.mkdir(self.vms)
        with open(os.path.join(self.vms, "sample.xml"), "w") as handle:
            handle.write(SPICE_VM)

    def tearDown(self):
        self.tmp.cleanup()

    def manager(self, node, dirs=(), family=None):
        return Manager(Files(self.vms, render=[node]),
                       os.path.join(self.tmp.name, "state"),
                       {"dirs": dirs}, family=family)

    def test_3d_on_is_refused_while_qemu_lacks_a_module(self):
        modules = os.path.join(self.tmp.name, "qemu")
        os.mkdir(modules)
        for module in ("hw-display-virtio-gpu-gl", "ui-spice-core"):
            open(os.path.join(modules, module + ".so"), "w").close()
        manager = self.manager(HARDWARE, (modules,), "arch")
        vm = manager.find("sample")
        with self.assertRaises(RuntimeError) as caught:
            manager.change(vm, "accel3d", "on")
        message = str(caught.exception)
        self.assertIn("QEMU lacks", message)
        self.assertIn("sudo pacman -S", message)
        self.assertIn("qemu-ui-opengl", message)
        self.assertIn("qemu-ui-egl-headless", message)
        self.assertNotIn("qemu-ui-spice-core", message)

    def test_missing_mesa_names_its_packages(self):
        broken = dict(BROKEN, driver="amdgpu")
        manager = self.manager(broken, family="fedora")
        vm = manager.find("sample")
        with self.assertRaises(RuntimeError) as caught:
            manager.change(vm, "accel3d", "on")
        self.assertIn("sudo dnf install mesa-dri-drivers", str(caught.exception))

    def test_3d_on_is_refused_and_nothing_is_stored(self):
        for node in (SOFTWARE, BROKEN):
            manager = self.manager(node)
            vm = manager.find("sample")
            with self.assertRaises(RuntimeError) as caught:
                manager.change(vm, "accel3d", "on")
            self.assertIn("would not start", str(caught.exception))
            self.assertEqual(core.values(manager.stored(vm))["accel3d"],
                             "off")

    def test_3d_on_goes_ahead_on_a_hardware_gpu(self):
        manager = self.manager(HARDWARE)
        vm = manager.find("sample")
        self.assertTrue(manager.change(vm, "accel3d", "on"))

    def test_3d_off_is_never_refused(self):
        root = core.parse(SPICE_VM)
        core.apply(root, "accel3d", "on")
        with open(os.path.join(self.vms, "sample.xml"), "w") as handle:
            handle.write(core.serialize(root))
        manager = self.manager(BROKEN)
        vm = manager.find("sample")
        self.assertTrue(manager.change(vm, "accel3d", "off"))


class PackagesTest(unittest.TestCase):
    def os_release(self, text):
        handle = tempfile.NamedTemporaryFile("w", delete=False)
        self.addCleanup(os.remove, handle.name)
        handle.write(text)
        handle.close()
        return packages.family(handle.name)

    def test_family_from_id_and_id_like(self):
        self.assertEqual(self.os_release("ID=fedora\n"), "fedora")
        self.assertEqual(self.os_release('ID=nobara\nID_LIKE="fedora"\n'),
                         "fedora")
        self.assertEqual(self.os_release("ID=endeavouros\nID_LIKE=arch\n"),
                         "arch")
        self.assertEqual(self.os_release("ID=ubuntu\nID_LIKE=debian\n"),
                         "debian")
        self.assertEqual(self.os_release('ID=linuxmint\nID_LIKE="ubuntu"\n'),
                         "debian")
        self.assertIsNone(self.os_release('ID=rocky\nID_LIKE="rhel fedora"\n'))
        self.assertIsNone(self.os_release("ID=gentoo\n"))
        self.assertIsNone(packages.family("/nonexistent/os-release"))

    def test_qemu_module_packages(self):
        self.assertEqual(packages.qemu_package("hw-display-virtio-gpu-gl",
                                               "fedora"),
                         "qemu-device-display-virtio-gpu-gl")
        self.assertEqual(packages.qemu_package("ui-opengl", "fedora"),
                         "qemu-ui-opengl")
        self.assertEqual(packages.qemu_package("hw-display-virtio-gpu-gl",
                                               "arch"),
                         "qemu-hw-display-virtio-gpu-gl")
        self.assertEqual(packages.qemu_package("audio-pa", "arch"),
                         "qemu-audio-pa")
        self.assertEqual(packages.qemu_package("ui-egl-headless", "debian"),
                         "qemu-system-modules-opengl")
        self.assertIsNone(packages.qemu_package("ui-opengl", None))

    def test_every_module_convirt_checks_has_a_package(self):
        modules = {m for group in check.MODULES.values() for m in group}
        modules |= set(core.AUDIO_MODULES.values())
        for family in packages.FAMILIES:
            for module in modules:
                self.assertIsNotNone(packages.qemu_package(module, family),
                                     (family, module))

    def test_install_command_lists_each_package_once(self):
        self.assertEqual(
            packages.qemu_install(("ui-opengl", "ui-egl-headless"), "debian"),
            "sudo apt install qemu-system-modules-opengl")
        self.assertIsNone(packages.qemu_install(("ui-opengl",), None))

    def test_mesa_only_for_gpus_mesa_drives(self):
        self.assertEqual(packages.mesa_install("i915", "arch"),
                         "sudo pacman -S mesa")
        self.assertIsNone(packages.mesa_install("vmwgfx", "arch"))
        self.assertIsNone(packages.mesa_install("nvidia", "fedora"))

    def test_row_names_the_install_for_a_mesa_gpu(self):
        software = dict(SOFTWARE, driver="amdgpu")
        problem = core.gl_problem([software], "debian")
        self.assertIn("sudo apt install libgl1-mesa-dri", problem)
        self.assertNotIn("install", core.gl_problem([SOFTWARE], "debian"))


class CheckLinesTest(unittest.TestCase):
    def state(self, on):
        root = core.parse(SPICE_VM)
        if on:
            core.apply(root, "accel3d", "on")
        return core.read_state(root)

    def run_check(self, node, on=False, session=True):
        return check.check(self.state(on), set(), "sample", session, False,
                           [node], dirs=())

    def test_off_still_says_what_the_host_can_do(self):
        verdict, lines = self.run_check(SOFTWARE)
        self.assertEqual(verdict, "off")
        gl = [line for line in lines if line.label == "OpenGL on the node"]
        self.assertEqual(len(gl), 1)
        self.assertIs(gl[0].ok, False)
        self.assertIn("software only", gl[0].detail)

    def test_failed_opengl_makes_the_verdict(self):
        verdict, lines = self.run_check(BROKEN, on=True)
        self.assertEqual(verdict, "not working")
        self.assertIn("EGL_NOT_INITIALIZED",
                      check.report("sample", verdict, lines))

    def test_hardware_names_the_renderer_and_who_tested(self):
        _, lines = self.run_check(HARDWARE, session=False)
        gl = [line for line in lines if line.label == "OpenGL on the node"]
        self.assertIs(gl[0].ok, True)
        self.assertIn("radeonsi", gl[0].detail)
        self.assertIn("not as libvirt's QEMU", gl[0].detail)


class ProbeTest(unittest.TestCase):
    def test_answer_is_read_from_the_last_line(self):
        found = gl_probe("/dev/dri/renderD128", run=ran(
            'noise\n{"ok": true, "stage": "done", "detail": "", '
            '"renderer": "llvmpipe"}\n'))
        self.assertEqual((found["ok"], found["renderer"]), (True, "llvmpipe"))

    def test_a_crash_is_a_failure(self):
        found = gl_probe("/dev/dri/renderD128", run=ran("", -11))
        self.assertIs(found["ok"], False)
        self.assertIn("crashed", found["detail"])

    def test_what_the_test_cannot_tell_is_unknown(self):
        self.assertIsNone(gl_probe("x", run=ran("garbage"))["ok"])
        self.assertIsNone(gl_probe("x", run=ran(
            '{"ok": false, "stage": "open", "detail": "Permission denied",'
            ' "renderer": ""}'))["ok"])

        def slow(command, **_kwargs):
            raise subprocess.TimeoutExpired(command, 20)
        self.assertIsNone(gl_probe("x", run=slow)["ok"])

    def test_only_the_node_libvirt_hands_qemu_is_tried(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = os.path.join(tmp, "dri")
            os.makedirs(dev)
            for name in ("renderD128", "renderD129"):
                open(os.path.join(dev, name), "w").close()
            tried = []
            nodes = render_nodes(root=dev, sysfs=tmp,
                                 probe=lambda n: tried.append(n) or {"ok": True})
        self.assertEqual(tried, [os.path.join(dev, "renderD128")])
        self.assertIn("gl", nodes[0])
        self.assertNotIn("gl", nodes[1])

    def test_probe_script_answers_for_a_missing_node(self):
        found = gl_probe("/dev/dri/does-not-exist")
        self.assertIsNone(found["ok"])
        self.assertEqual(found["stage"], "open")


if __name__ == "__main__":
    unittest.main()
