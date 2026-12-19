"""Tests for moving a system VM to the session and back, without libvirt."""
import base64
import json
import os
import pwd
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from convirtlib import core, move, movehelper  # noqa: E402
from convirtlib.manager import Files, Manager, Vm  # noqa: E402

SYSTEM_VM = """<domain type='kvm'>
  <name>workstation</name>
  <memory unit='KiB'>8388608</memory>
  <memoryBacking><source type='memfd'/><access mode='shared'/></memoryBacking>
  <os firmware='efi'>
    <type arch='x86_64' machine='pc-q35-10.1'>hvm</type>
    <nvram template='/usr/share/edk2/ovmf/OVMF_VARS.fd'>/var/lib/libvirt/qemu/nvram/workstation_VARS.fd</nvram>
  </os>
  <devices>
    <emulator>/usr/bin/qemu-system-x86_64</emulator>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2'/>
      <source file='DISK'/>
      <target dev='vda' bus='virtio'/>
    </disk>
    <disk type='file' device='cdrom'>
      <source file='ISO'/>
      <target dev='sda' bus='sata'/>
      <readonly/>
    </disk>
    <filesystem type='mount' accessmode='passthrough'>
      <driver type='virtiofs'/>
      <source dir='/srv/share'/>
      <target dir='share'/>
    </filesystem>
    <interface type='network'>
      <mac address='52:54:00:12:34:56'/>
      <source network='default'/>
      <model type='virtio'/>
    </interface>
    <channel type='unix'>
      <source mode='bind' path='/var/lib/libvirt/qemu/channel/target/domain-1-workstation/org.qemu.guest_agent.0'/>
      <target type='virtio' name='org.qemu.guest_agent.0'/>
    </channel>
    <graphics type='spice'><listen type='none'/></graphics>
    <video><model type='virtio' heads='1'/></video>
  </devices>
</domain>"""
DEFAULT_NET = "<network><name>default</name><bridge name='virbr0'/></network>"


class ConvertTest(unittest.TestCase):
    def convert(self, text=SYSTEM_VM):
        return move.to_session(core.parse(text), {"default": "virbr0"},
                               1000, 1000, (524288, 65536), (524288, 65536),
                               "~/.config/libvirt/qemu/nvram/x.fd")

    def test_network_becomes_its_bridge_with_the_same_mac(self):
        interface = core._devices(self.convert()).find("interface")
        self.assertEqual(interface.get("type"), "bridge")
        self.assertEqual(interface.find("source").attrib,
                         {"bridge": "virbr0"})
        self.assertEqual(interface.find("mac").get("address"),
                         "52:54:00:12:34:56")

    def test_the_users_own_id_maps_to_itself_in_the_share(self):
        mapping = core._devices(self.convert()).find("filesystem/idmap")
        uids = [(int(e.get("start")), int(e.get("target")),
                 int(e.get("count"))) for e in mapping.findall("uid")]
        self.assertEqual(uids, [(0, 524288, 1000), (1000, 1000, 1),
                                (1001, 525288, 64535)])
        self.assertEqual(len(mapping.findall("gid")), 3)
        # No guest ID maps to two host IDs, and the range stays the user's.
        guest = [g for s, _t, c in uids for g in range(s, s + c)]
        self.assertEqual(len(guest), len(set(guest)))
        for start, target, count in uids:
            if target != 1000:
                self.assertGreaterEqual(target, 524288)
                self.assertLessEqual(target + count, 524288 + 65536)

    def test_nvram_and_system_paths_move_to_the_user(self):
        root = self.convert()
        self.assertEqual(root.find("os/nvram").text,
                         "~/.config/libvirt/qemu/nvram/x.fd")
        self.assertEqual(root.find("os/nvram").get("template"),
                         "/usr/share/edk2/ovmf/OVMF_VARS.fd")
        source = core._devices(root).find("channel/source")
        self.assertNotIn("path", source.attrib)

    def test_the_system_definition_is_left_as_it_was(self):
        root = core.parse(SYSTEM_VM)
        before = core.serialize(root)
        move.to_session(root, {"default": "virbr0"}, 1000, 1000,
                        (524288, 65536), (524288, 65536), None)
        self.assertEqual(core.serialize(root), before)

    def test_what_the_session_cannot_have_is_refused(self):
        for device, reason in (
                ("<hostdev mode='subsystem' type='pci'/>", "host device"),
                ("<interface type='direct'><source dev='eth0'/></interface>",
                 "macvtap"),
                ("<disk type='block' device='disk'><source dev='/dev/sdb'/>"
                 "</disk>", "block device")):
            text = SYSTEM_VM.replace("</devices>", device + "</devices>")
            with self.assertRaises(ValueError) as caught:
                self.convert(text)
            self.assertIn(reason, str(caught.exception))

    def test_a_share_without_subordinate_ids_is_refused(self):
        with self.assertRaises(ValueError):
            move.to_session(core.parse(SYSTEM_VM), {"default": "virbr0"},
                            1000, 1000, None, None, None)

    def test_idmap_edges(self):
        self.assertEqual(move.idmap(0, (100000, 65536)),
                         [(0, 0, 1), (1, 100000, 65535)])
        self.assertEqual(move.idmap(70000, (100000, 65536)),
                         [(0, 100000, 65536), (70000, 70000, 1)])

    def test_subids_reads_the_users_line(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write("other:100000:65536\nme:524288:65536\n")
        self.addCleanup(os.remove, handle.name)
        self.assertEqual(move.subids("me", handle.name), (524288, 65536))
        self.assertIsNone(move.subids("nobody", handle.name))


class FakeVirsh:
    """Answers the virsh calls movehelper makes, as libvirt would."""

    def __init__(self, xml, state="shut off"):
        self.xml, self.state, self.calls = xml, state, []
        self.defined = True

    def __call__(self, command, input=None, **_kwargs):
        args = command[3:]
        self.calls.append(args)
        out, code = "", 0
        if args[0] == "domstate":
            out, code = (self.state, 0) if self.defined else ("", 1)
        elif args[0] == "dumpxml":
            out = self.xml
        elif args[0] == "net-dumpxml":
            out = DEFAULT_NET
        elif args[0] == "undefine":
            self.defined = False
        elif args[0] == "define":
            self.defined, self.xml = True, input
        return subprocess.CompletedProcess(command, code, out, "")


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.disk, self.iso = os.path.join(t, "disk.qcow2"), \
            os.path.join(t, "install.iso")
        self.nvram = os.path.join(t, "vars.fd")
        for path, mode in ((self.disk, 0o600), (self.iso, 0o644),
                           (self.nvram, 0o600)):
            with open(path, "wb") as handle:
                handle.write(b"UEFI" if path == self.nvram else b"x")
            os.chmod(path, mode)
        xml = SYSTEM_VM.replace("DISK", self.disk).replace("ISO", self.iso) \
            .replace("/var/lib/libvirt/qemu/nvram/workstation_VARS.fd",
                     self.nvram)
        self.virsh = FakeVirsh(xml)
        self.store = os.path.join(t, "store")
        self.conf = os.path.join(t, "bridge.conf")
        self.chowned = []
        self.me = os.getuid()

    def tearDown(self):
        self.tmp.cleanup()

    def chown(self, path, uid, gid):
        self.chowned.append((os.path.basename(path), uid, gid))

    def to_user(self):
        return movehelper.to_user("workstation", self.me, self.virsh,
                                  self.store, self.conf, self.chown)

    def test_to_user_hands_over_disks_and_undefines(self):
        out = self.to_user()
        gid = pwd.getpwuid(self.me).pw_gid
        # The writable disk is the user's; the readable ISO is left alone.
        self.assertEqual(self.chowned, [("disk.qcow2", self.me, gid)])
        self.assertEqual(base64.b64decode(out["nvram"]), b"UEFI")
        self.assertIn(["undefine", "workstation", "--keep-nvram"],
                      self.virsh.calls)
        with open(self.conf) as handle:
            self.assertEqual(handle.read(), "allow virbr0\n")
        record = os.path.join(self.store, "workstation.json")
        self.assertEqual(os.stat(record).st_mode & 0o777, 0o600)

    def test_to_system_puts_back_exactly_what_to_user_changed(self):
        self.to_user()
        owner = os.stat(self.disk)
        self.chowned.clear()
        movehelper.to_system("workstation", self.virsh, self.store,
                             self.chown)
        self.assertEqual(self.chowned, [("disk.qcow2", owner.st_uid,
                                         owner.st_gid)])
        self.assertTrue(self.virsh.defined)
        self.assertIn("<source network='default'/>", self.virsh.xml)
        self.assertFalse(os.path.exists(os.path.join(self.store,
                                                     "workstation.json")))

    def test_a_running_vm_is_not_touched(self):
        self.virsh.state = "running"
        with self.assertRaises(ValueError):
            self.to_user()
        self.assertEqual(self.chowned, [])
        self.assertTrue(self.virsh.defined)

    def test_a_failure_part_way_gives_the_disks_back(self):
        os.remove(self.nvram)
        with self.assertRaises(OSError):
            self.to_user()
        owner = os.stat(self.disk)
        self.assertEqual(self.chowned[-1], ("disk.qcow2", owner.st_uid,
                                            owner.st_gid))
        self.assertTrue(self.virsh.defined)

    def test_a_symlinked_disk_is_refused(self):
        os.remove(self.disk)
        os.symlink("/etc/shadow", self.disk)
        with self.assertRaises(ValueError):
            self.to_user()
        self.assertEqual(self.chowned, [])

    def test_bridge_conf_is_added_to_once(self):
        with open(self.conf, "w") as handle:
            handle.write("allow br0")
        self.assertEqual(movehelper.allow_bridges(["virbr0"], self.conf),
                         ["allow virbr0"])
        self.assertEqual(movehelper.allow_bridges(["virbr0"], self.conf), [])
        with open(self.conf) as handle:
            self.assertEqual(handle.read(), "allow br0\nallow virbr0\n")

    def test_only_a_plain_vm_name_is_taken(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        self.assertEqual(movehelper.main(["movehelper.py", "to-user", "x"]),
                         2)
        self.assertFalse(movehelper.NAME.fullmatch("../etc"))
        self.assertFalse(movehelper.NAME.fullmatch("a b"))
        self.assertTrue(movehelper.NAME.fullmatch("fedora-45.kde"))


class ManagerMoveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.vms = os.path.join(t, "vms")
        os.makedirs(os.path.join(self.vms, "system"))
        os.makedirs(os.path.join(self.vms, "networks"))
        with open(os.path.join(self.vms, "system", "workstation.xml"),
                  "w") as handle:
            handle.write(SYSTEM_VM)
        with open(os.path.join(self.vms, "networks", "default.xml"),
                  "w") as handle:
            handle.write(DEFAULT_NET)
        sub = os.path.join(t, "subid")
        me = pwd.getpwuid(os.getuid())
        with open(sub, "w") as handle:
            handle.write("%s:524288:65536\n" % me.pw_name)
        helper = os.path.join(t, "qemu-bridge-helper")
        open(helper, "w").close()
        self.manager = Manager(Files(self.vms), os.path.join(t, "state"),
                               {"dirs": ()}, family=None)
        self.manager.move_paths = {"subuid": sub, "subgid": sub,
                                   "bridge_helpers": (helper,)}
        self.user = me._replace(pw_dir=t) if hasattr(me, "_replace") \
            else me
        self.vm = Vm("qemu:///system", "workstation", False)

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self):
        return self.manager.move_plan(self.vm, pwd.struct_passwd(
            (self.user.pw_name, "x", self.user.pw_uid, self.user.pw_gid,
             "", self.tmp.name, "/bin/sh")))

    def test_move_defines_the_session_copy_and_writes_nvram(self):
        plan = self.plan()
        command = self.manager.move_start(plan)
        self.assertEqual(command[0], "pkexec")
        self.assertEqual(command[-2:], ["to-user", "workstation"])
        session = self.manager.move_finish(plan, json.dumps(
            {"nvram": base64.b64encode(b"UEFI").decode()}))
        self.assertTrue(session.session)
        self.assertTrue(self.manager.moved_here(session))
        with open(plan["nvram"], "rb") as handle:
            self.assertEqual(handle.read(), b"UEFI")
        self.assertEqual(os.stat(plan["nvram"]).st_mode & 0o777, 0o600)
        stored = core.parse(self.manager.backend.xml(session))
        self.assertEqual(core._devices(stored).find("interface")
                         .get("type"), "bridge")

    def test_a_refused_password_leaves_no_session_copy(self):
        plan = self.plan()
        self.manager.move_start(plan)
        self.manager.move_abort(plan)
        self.assertFalse(any(v.session for v in self.manager.list()))
        self.assertFalse(self.manager.moved_here(
            Vm("qemu:///session", "workstation", False)))

    def test_missing_prerequisites_are_all_named_before_anything(self):
        self.manager.move_paths["bridge_helpers"] = ()
        self.manager.move_paths["subuid"] = os.path.join(self.tmp.name, "no")
        with self.assertRaises(RuntimeError) as caught:
            self.plan()
        self.assertIn("bridge helper", str(caught.exception))
        self.assertIn("subordinate IDs", str(caught.exception))
        self.assertFalse(any(v.session for v in self.manager.list()))

    def test_a_running_vm_must_shut_down_first(self):
        with open(os.path.join(self.vms, "system", "workstation.live.xml"),
                  "w") as handle:
            handle.write(SYSTEM_VM)
        with self.assertRaises(RuntimeError) as caught:
            self.plan()
        self.assertIn("shut", str(caught.exception))

    def test_move_back_removes_the_session_copy(self):
        plan = self.plan()
        self.manager.move_start(plan)
        session = self.manager.move_finish(plan, '{"nvram": null}')
        command = self.manager.move_back_command(session)
        self.assertEqual(command[-2:], ["to-system", "workstation"])
        system = self.manager.move_back_finish(session)
        self.assertFalse(system.session)
        self.assertFalse(any(v.session for v in self.manager.list()))


if __name__ == "__main__":
    unittest.main()
