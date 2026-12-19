"""Talk to libvirt, keep backups, and apply switch changes.

Two backends share one interface: Libvirt runs virsh, and Files treats a
directory of XML files as the set of VMs so the rest of the program can
be tested and drawn without libvirt.
"""
import base64
import copy
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time

from . import check, core, hostsetup, move, movehelper, packages

SESSION = "qemu:///session"
URIS = (SESSION, "qemu:///system")
# Where distributions keep QEMU's bridge helper.
BRIDGE_HELPERS = ("/usr/libexec/qemu-bridge-helper",
                  "/usr/lib/qemu/qemu-bridge-helper",
                  "/usr/lib/qemu-bridge-helper")
KEEP_BACKUPS = 20
# The slot that holds a VM's definition from before convirt first changed it.
ORIGINAL = "original"


class Vm:
    def __init__(self, uri, name, running):
        self.uri = uri
        self.name = name
        self.running = running

    @property
    def session(self):
        return self.uri.endswith("session")

    @property
    def label(self):
        if self.session:
            return self.name
        return "%s (system)" % self.name


class Libvirt:
    def _virsh(self, uri, *args, readonly=False, stdin=None):
        command = ["virsh", "-c", uri]
        if readonly:
            command.insert(1, "-r")
        try:
            return subprocess.run(command + list(args), input=stdin,
                                  capture_output=True, text=True, timeout=30)
        except FileNotFoundError:
            raise RuntimeError("virsh is not installed")
        except subprocess.TimeoutExpired:
            raise RuntimeError("libvirt did not answer")

    def list(self):
        vms = []
        for uri in URIS:
            everything = self._virsh(uri, "list", "--all", "--name",
                                     readonly=True)
            if everything.returncode != 0:
                continue
            running = self._virsh(uri, "list", "--name", readonly=True)
            up = set(running.stdout.split("\n"))
            for name in everything.stdout.split("\n"):
                if name.strip():
                    vms.append(Vm(uri, name.strip(), name in up))
        return vms

    def xml(self, vm, live=False):
        args = ["dumpxml", vm.name] if live \
            else ["dumpxml", "--inactive", vm.name]
        result = self._virsh(vm.uri, *args, readonly=True)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())
        return result.stdout

    def define(self, vm, text):
        result = self._virsh(vm.uri, "define", "/dev/stdin", stdin=text)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())

    def undefine(self, vm):
        result = self._virsh(vm.uri, "undefine", vm.name, "--keep-nvram")
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())

    def version(self, uri):
        """The libvirt version the connection runs, as (major, minor)."""
        result = self._virsh(uri, "version", "--daemon", readonly=True)
        found = re.search(r"daemon: libvirt (\d+)\.(\d+)", result.stdout) \
            or re.search(r"libvirt (\d+)\.(\d+)", result.stdout)
        return (int(found.group(1)), int(found.group(2))) if found else None

    def network_xml(self, vm, name):
        """The definition of one libvirt network, or None if unreadable."""
        result = self._virsh(vm.uri, "net-dumpxml", name, readonly=True)
        return result.stdout if result.returncode == 0 else None

    def render_nodes(self, vm):
        return render_nodes(system=not vm.session, probe=cached_gl_probe)

    def power(self, vm, action):
        """start, shutdown (as the power button would) or destroy (off)."""
        result = self._virsh(vm.uri, action, vm.name)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())

    def is_running(self, vm):
        result = self._virsh(vm.uri, "domstate", vm.name, readonly=True)
        return result.stdout.strip() == "running"

    def network_names(self, vm):
        result = self._virsh(vm.uri, "net-list", "--all", "--name",
                             readonly=True)
        if result.returncode != 0:
            return []
        return [n.strip() for n in result.stdout.split("\n") if n.strip()]

    def host_interfaces(self, vm):
        return host_interfaces()

    def audio_devices(self, vm):
        return audio_devices()

    def audio_types(self, vm):
        return audio_types()


def audio_devices(run=subprocess.run):
    """This desktop's sound outputs and inputs, as {"sinks": [(name,
    label)], "sources": [...]}, read from PipeWire or PulseAudio through
    pactl; None when neither answers. Monitors of outputs are not inputs."""
    found = {}
    for kind in ("sinks", "sources"):
        try:
            result = run(["pactl", "--format=json", "list", kind],
                         capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode != 0:
            return None
        try:
            entries = json.loads(result.stdout)
        except ValueError:
            return None
        devices = []
        for entry in entries:
            properties = entry.get("properties") or {}
            if properties.get("device.class") == "monitor":
                continue
            name = entry.get("name")
            if name:
                devices.append((name, entry.get("description") or name))
        found[kind] = devices
    return found


def audio_types(dirs=check.MODULE_DIRS):
    """The host sound systems this QEMU can use, or None when QEMU is not
    split into modules and so has whatever it was built with."""
    directory = check.module_dir(dirs)
    if directory is None:
        return None
    return {kind for kind, module in core.AUDIO_MODULES.items()
            if not check.missing_modules((module,), directory)}


def host_interfaces(sysfs="/sys/class/net"):
    """This host's bridges, and its wired cards that macvtap can sit on."""
    bridges, wired = [], []
    try:
        names = sorted(os.listdir(sysfs))
    except OSError:
        return {"bridges": bridges, "wired": wired}
    for name in names:
        path = os.path.join(sysfs, name)
        if os.path.isdir(os.path.join(path, "bridge")):
            bridges.append(name)
        elif os.path.exists(os.path.join(path, "device")) \
                and not os.path.isdir(os.path.join(path, "wireless")):
            wired.append(name)
    return {"bridges": bridges, "wired": wired}


GLPROBE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "glprobe.py")
_gl_seen = {}


def gl_probe(node, run=subprocess.run):
    """What trying OpenGL on a render node gave, as glprobe.py prints it:
    ok is True, False, or None when the test could not tell."""
    try:
        result = run([sys.executable, "-I", GLPROBE, node],
                     capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return {"ok": None, "detail": "the OpenGL test did not finish"}
    if result.returncode < 0:
        return {"ok": False,
                "detail": "the GPU driver crashed when OpenGL started"}
    try:
        found = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": None, "detail": "the OpenGL test gave no answer"}
    if found.get("stage") in ("open", "libraries"):
        # This user cannot open the node, or cannot load Mesa: neither
        # says what QEMU will get.
        found["ok"] = None
    return found


def cached_gl_probe(node):
    """gl_probe, once per node for the life of the process."""
    if node not in _gl_seen:
        _gl_seen[node] = gl_probe(node)
    return _gl_seen[node]


def render_nodes(system=False, root="/dev/dri", sysfs="/sys/class/drm",
                 probe=None):
    """The GPU render nodes on this host, each with its kernel driver.

    A session VM runs QEMU as this user, so a node counts as usable only
    if this user can open it. libvirt opens one for a system VM itself.
    With probe, the first usable node, the one libvirt hands QEMU, also
    gets "gl": what trying OpenGL on it gave.
    """
    nodes = []
    try:
        names = sorted(n for n in os.listdir(root) if n.startswith("renderD"))
    except OSError:
        return nodes
    for name in names:
        node = os.path.join(root, name)
        driver = os.path.join(sysfs, name, "device", "driver")
        try:
            driver = os.path.basename(os.readlink(driver))
        except OSError:
            driver = "unknown driver"
        usable = system or os.access(node, os.R_OK | os.W_OK)
        nodes.append({"node": node, "driver": driver, "usable": usable})
    first = next((n for n in nodes if n["usable"]), None)
    if probe is not None and first is not None:
        first["gl"] = probe(first["node"])
    return nodes


def forward_mode(text):
    """A libvirt network's forward mode; "isolated" when it forwards none."""
    if text is None:
        return None
    try:
        forward = core.parse(text).find("forward")
    except core.ET.ParseError:
        return None
    if forward is None:
        return "isolated"
    return forward.get("mode", "nat")


class Files:
    """Each NAME.xml in a directory is a VM; NAME.live.xml means running,
    and the same in its system/ folder is a VM under the system connection.

    NAME.xml under networks/ is a libvirt network. render is the list of
    render nodes to report, or None to leave the host's GPU unsaid. An
    audio.json beside the VMs holds the host's sound: "sinks" and "sources"
    as [name, label] pairs and "types", the sound systems QEMU has.
    """

    def __init__(self, directory, render=None, interfaces=None):
        self.directory = directory
        self.render = render
        self.interfaces = interfaces or {"bridges": [], "wired": []}

    def _audio(self):
        path = os.path.join(self.directory, "audio.json")
        if not os.path.exists(path):
            return {}
        with open(path) as handle:
            return json.load(handle)

    def audio_devices(self, vm):
        audio = self._audio()
        if "sinks" not in audio:
            return None
        return {kind: [tuple(d) for d in audio.get(kind, [])]
                for kind in ("sinks", "sources")}

    def audio_types(self, vm):
        types = self._audio().get("types")
        return None if types is None else set(types)

    def network_xml(self, vm, name):
        path = os.path.join(self.directory, "networks", name + ".xml")
        if not os.path.exists(path):
            return None
        with open(path) as handle:
            return handle.read()

    def render_nodes(self, vm):
        """The render list given, else a render.json beside the VMs (the
        manager's render node dicts, "gl" included), else None."""
        if self.render is not None:
            return self.render
        path = os.path.join(self.directory, "render.json")
        if not os.path.exists(path):
            return None
        with open(path) as handle:
            return json.load(handle)

    def power(self, vm, action):
        """Starting copies the stored definition to the live one; a shut
        down or power off removes it, so the VM reads as shut off."""
        live = self._path(vm, live=True)
        if action == "start":
            with open(self._path(vm)) as source, open(live, "w") as target:
                target.write(source.read())
        elif action in ("shutdown", "destroy"):
            if os.path.exists(live):
                os.remove(live)
        else:
            raise RuntimeError("unknown action: %s" % action)

    def is_running(self, vm):
        return os.path.exists(self._path(vm, live=True))

    def network_names(self, vm):
        directory = os.path.join(self.directory, "networks")
        if not os.path.isdir(directory):
            return []
        return sorted(f[:-4] for f in os.listdir(directory)
                      if f.endswith(".xml"))

    def host_interfaces(self, vm):
        return self.interfaces

    def _path(self, vm, live=False):
        suffix = ".live.xml" if live else ".xml"
        directory = self.directory if vm.session \
            else os.path.join(self.directory, "system")
        return os.path.join(directory, vm.name + suffix)

    def list(self):
        """Session VMs from the directory, system VMs from its system/."""
        vms = []
        for uri, directory in (
                ("qemu:///session", self.directory),
                ("qemu:///system", os.path.join(self.directory, "system"))):
            if not os.path.isdir(directory):
                continue
            for entry in sorted(os.listdir(directory)):
                if entry.endswith(".xml") and not entry.endswith(".live.xml"):
                    name = entry[:-4]
                    live = os.path.join(directory, name + ".live.xml")
                    vms.append(Vm(uri, name, os.path.exists(live)))
        return vms

    def xml(self, vm, live=False):
        with open(self._path(vm, live)) as handle:
            return handle.read()

    def define(self, vm, text):
        core.parse(text)
        os.makedirs(os.path.dirname(self._path(vm)), exist_ok=True)
        with open(self._path(vm), "w") as handle:
            handle.write(text)

    def undefine(self, vm):
        os.remove(self._path(vm))

    def version(self, uri):
        return (12, 0)


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") \
        or os.path.expanduser("~/.local/state")
    return os.path.join(base, "convirt")


class Manager:
    def __init__(self, backend, backups=None, check_paths=None,
                 family="detect"):
        self.backend = backend
        self.backups = backups or state_dir()
        # Where the 3D check looks for processes, the home folder and the
        # QEMU modules; tests point them at a temporary folder.
        self.check_paths = check_paths or {}
        # The host's distribution family, for naming packages to install.
        self.family = packages.family() if family == "detect" else family
        # Where the host setup looks for devices and libvirt's qemu.conf.
        self.host_paths = {"dev": "/dev", "conf": hostsetup.CONF}
        # Where a move to the session looks for subordinate IDs and the
        # bridge helper; tests point them at a temporary folder.
        self.move_paths = {"subuid": "/etc/subuid", "subgid": "/etc/subgid",
                           "bridge_helpers": BRIDGE_HELPERS}

    @staticmethod
    def gl_uses(root):
        """The parts of QEMU 3D on this VM needs, as if it were on."""
        wanted = copy.deepcopy(root)
        try:
            core.apply(wanted, "accel3d", "on")
        except ValueError:
            return core.gl_uses(root)
        return core.gl_uses(wanted)

    def gl_missing(self, root):
        """The QEMU modules 3D on this VM would need that the host lacks."""
        directory = check.module_dir(
            self.check_paths.get("dirs", check.MODULE_DIRS))
        needed = [m for key in sorted(self.gl_uses(root))
                  for m in check.MODULES.get(key, ())]
        return check.missing_modules(needed, directory)

    def list(self):
        """Running VMs first, then by name."""
        return sorted(self.backend.list(),
                      key=lambda vm: (not vm.running, vm.name))

    def find(self, name):
        matches = [vm for vm in self.list() if vm.name == name]
        if not matches:
            raise RuntimeError("no VM named %s" % name)
        return matches[0]

    def stored(self, vm):
        return core.parse(self.backend.xml(vm))

    def host_facts(self, vm, root):
        """What the host says about the networks and GPU a VM would use."""
        names = {i.find("source").get("network")
                 for i in root.findall("devices/interface")
                 if i.get("type") == "network" and i.find("source") is not None}
        networks = {}
        for name in sorted(n for n in names if n):
            mode = forward_mode(self.backend.network_xml(vm, name))
            if mode:
                networks[name] = mode
        # The desktop this tool runs in is the one an own window opens on.
        facts = {"networks": networks, "system": not vm.session,
                 "wayland": bool(os.environ.get("WAYLAND_DISPLAY"))}
        render = self.backend.render_nodes(vm)
        if render is not None:
            facts["render"] = render
        facts["family"] = self.family
        facts["gl_missing"] = self.gl_missing(root)
        devices = self.backend.audio_devices(vm)
        if devices is not None:
            facts["sinks"] = devices["sinks"]
            facts["sources"] = devices["sources"]
        types = self.backend.audio_types(vm)
        if types is not None:
            facts["audio_types"] = types
        return facts

    def cautions(self, vm, host=None):
        """{row: (level, text)} for what the VM's settings open."""
        root = self.stored(vm)
        return core.cautions(root, host or self.host_facts(vm, root))

    def choices(self, vm, host=None):
        """{switch: [(value, label)]} for every switch that is a list."""
        root = self.stored(vm)
        choices = core.sound_choices(root, host or self.host_facts(vm, root))
        choices["display"] = list(core.DISPLAY_LABELS.items())
        choices["screens"] = core.screen_choices()
        choices["network"] = self.network_choices(vm)
        return choices

    def network_choices(self, vm):
        """[(value, label)] for every connection this host offers the VM."""
        modes = {name: forward_mode(self.backend.network_xml(vm, name))
                 for name in self.backend.network_names(vm)}
        keys = ["off"] + ["network:%s" % n for n in sorted(modes)]
        interfaces = self.backend.host_interfaces(vm)
        keys += ["bridge:%s" % b for b in interfaces["bridges"]]
        keys += ["direct:%s" % d for d in interfaces["wired"]]
        if vm.session:
            keys.append("user")
        current = core.values(self.stored(vm))["network"]
        if current not in keys and current != "?":
            keys.append(current)
        return [(k, core.connection_label(k, modes)) for k in keys]

    # --------------------------------------------------------- lifecycle

    def start(self, vm):
        """Start the VM. A start that succeeds keeps the definition it
        started with, so a later start that fails can go back to it."""
        text = self.backend.xml(vm)
        self.backend.power(vm, "start")
        vm.running = True
        self._write_private(self._last_start_path(vm), text)

    def _last_start_path(self, vm):
        return os.path.join(self._vm_dir(vm), "last-start.xml")

    def recovery(self, vm):
        """How a VM whose start failed gets back to settings that start:
        "last start" when its last good start differs from what is stored
        now, else "undo" when there is a change to undo, else None."""
        path = self._last_start_path(vm)
        if os.path.exists(path):
            with open(path) as handle:
                if handle.read() != self.backend.xml(vm):
                    return "last start"
        return "undo" if self.can_undo(vm) else None

    def restore_last_start(self, vm):
        """Put back the definition of the last start that succeeded. Undo
        returns to the one replaced."""
        path = self._last_start_path(vm)
        if not os.path.exists(path):
            raise RuntimeError("convirt has not started this VM yet")
        with open(path) as handle:
            text = handle.read()
        backup = self._save_backup(vm, self.backend.xml(vm))
        try:
            self.backend.define(vm, text)
        except RuntimeError:
            os.remove(backup)
            raise

    def shutdown(self, vm):
        """Ask the guest to shut down, as its power button would."""
        self.backend.power(vm, "shutdown")

    def force_off(self, vm):
        self.backend.power(vm, "destroy")
        vm.running = False

    def refresh_running(self, vm):
        vm.running = self.backend.is_running(vm)
        return vm.running

    def check_3d(self, vm, write=True):
        """(verdict, text) of the 3D check; the text is also saved."""
        root = self.stored(vm)
        state = core.read_state(root)
        render = self.backend.render_nodes(vm)
        running = self.refresh_running(vm)
        # What the running VM was started with, so a QEMU started before
        # 3D was set is not judged as 3D failing.
        try:
            live = self.live_values(vm) if running else None
        except RuntimeError:
            live = None
        verdict, lines = check.check(
            state, self.gl_uses(root), vm.name, vm.session, running, render,
            family=self.family,
            started_with=live["accel3d"] if live else None,
            **self.check_paths)
        text = check.report(vm.label, verdict, lines)
        if write:
            self._write_private(self.check_file(vm), text)
        return verdict, text

    def check_file(self, vm):
        """Where the last 3D check of a VM is saved."""
        safe = "".join(c if c.isalnum() or c in "-_." else "_"
                       for c in vm.name)
        kind = "session" if vm.session else "system"
        return os.path.join(self.backups, "3d-%s-%s.txt" % (kind, safe))

    def open_screen(self, vm):
        """Show a running VM's screen in virt-viewer or virt-manager."""
        for command in (
                ["virt-viewer", "--connect", vm.uri, "--wait", "--", vm.name],
                ["virt-manager", "--connect", vm.uri,
                 "--show-domain-console", vm.name]):
            if shutil.which(command[0]):
                subprocess.Popen(command, start_new_session=True,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return
        raise RuntimeError("install virt-viewer or virt-manager to see it")

    def live_values(self, vm):
        """The running VM's switch values, or None when it is shut off."""
        if not vm.running:
            return None
        return core.values(core.parse(self.backend.xml(vm, live=True)))

    def state(self, vm, host=None):
        """host is host_facts, passed in when a caller already has them,
        so one redraw asks the host once."""
        root = self.stored(vm)
        host = host or self.host_facts(vm, root)
        state = core.read_state(root, host)
        if not vm.session \
                and state["display"]["value"] not in core.OWN_WINDOW:
            # A system VM runs as another user and cannot open a window
            # in this desktop session.
            state["display"]["enabled"] = False
            state["display"]["meaning"] += "; fixed: an own window needs " \
                "a session VM; Move to session… beside the name does that"
        if self.host_setup(vm, host.get("render")):
            # Said first, so the reason for the button is not cut off.
            reason = "needs Set up host first: libvirt's QEMU cannot open " \
                     "the NVIDIA GPU yet"
            state["accel3d"]["meaning"] = (
                "set, but " + reason if state["accel3d"]["value"] == "on"
                else reason.capitalize())
        return state

    # ------------------------------------------------------------ host setup

    def host_setup(self, vm, render):
        """The devices libvirt must let QEMU open for 3D on this host, or
        None when it need not or already does.

        Only a system VM on an NVIDIA GPU needs this: its QEMU runs in
        libvirt's private /dev, which lacks NVIDIA's own device files.
        """
        if vm.session or not render:
            return None
        usable = [r for r in render if r["usable"]]
        if not usable or usable[0]["driver"] != "nvidia":
            return None
        nvidia = hostsetup.nvidia_devices(self.host_paths["dev"])
        if not nvidia:
            return None
        devices = nvidia + [usable[0]["node"]]
        try:
            with open(self.host_paths["conf"]) as handle:
                text = handle.read()
        except OSError:
            text = None
        if text is not None:
            # Readable here: the file itself says what is allowed.
            return devices if hostsetup.missing(text, devices) else None
        done = self.host_setup_done()
        return None if set(devices) <= set(done) else devices

    def _host_marker(self):
        return os.path.join(self.backups, "host-3d.txt")

    def host_setup_done(self):
        """The devices convirt's host setup allowed, as it last recorded."""
        try:
            with open(self._host_marker()) as handle:
                return handle.read().split()
        except OSError:
            return []

    def host_setup_command(self, action, devices=()):
        """The pkexec command that applies or undoes the host setup."""
        return ["pkexec", sys.executable, "-I", hostsetup.__file__,
                action] + list(devices)

    def host_setup_finished(self, action, devices=()):
        """Record what the host setup now allows, after it succeeded."""
        if action == "apply":
            self._write_private(self._host_marker(),
                                "\n".join(devices) + "\n")
        elif os.path.exists(self._host_marker()):
            os.remove(self._host_marker())

    # ------------------------------------------------- move to the session

    def _moved_path(self, name):
        return os.path.join(self.backups, "moved", name + ".xml")

    def moved_here(self, vm):
        """Whether convirt moved this session VM from the system one."""
        return vm.session and os.path.exists(self._moved_path(vm.name))

    def move_plan(self, vm, user=None):
        """Check that a system VM can move to the session and work out its
        session definition. Raises RuntimeError with every reason it
        cannot; changes nothing."""
        if vm.session:
            raise RuntimeError("%s already runs under the session" % vm.name)
        if self.refresh_running(vm):
            raise RuntimeError("shut %s down first" % vm.name)
        if any(v.session and v.name == vm.name for v in self.list()):
            raise RuntimeError("a session VM named %s exists already"
                               % vm.name)
        user = user or pwd.getpwuid(os.getuid())
        root = self.stored(vm)
        problems = move.blockers(root)
        bridges = {}
        for name in move.networks(root):
            found = core.parse(self.backend.network_xml(vm, name) or
                               "<network/>").find("bridge")
            if found is None or not found.get("name"):
                problems.append("the network %s has no bridge" % name)
            else:
                bridges[name] = found.get("name")
        if bridges and not any(os.path.exists(p)
                               for p in self.move_paths["bridge_helpers"]):
            problems.append("QEMU's bridge helper (qemu-bridge-helper) is "
                            "not installed")
        subuid = subgid = None
        if move.has_virtiofs(root):
            subuid = move.subids(user.pw_name, self.move_paths["subuid"])
            subgid = move.subids(user.pw_name, self.move_paths["subgid"])
            if subuid is None or subgid is None:
                problems.append("a shared folder needs subordinate IDs for "
                                "this user in /etc/subuid and /etc/subgid")
            version = self.backend.version(SESSION)
            if version is not None and version < (10, 0):
                problems.append("a shared folder under the session needs "
                                "libvirt 10.0 or newer")
        if problems:
            raise RuntimeError("; ".join(problems))
        nvram = move.nvram_path(root)
        target = move.session_nvram(vm.name, user.pw_dir) if nvram else None
        try:
            new = move.to_session(root, bridges, user.pw_uid, user.pw_gid,
                                  subuid, subgid, target)
        except ValueError as error:
            raise RuntimeError(str(error))
        return {"name": vm.name, "xml": core.serialize(new),
                "system_xml": core.serialize(root), "nvram": target}

    def move_start(self, plan):
        """Define the session copy, keep the system definition, and give
        the pkexec command for the root half."""
        session = Vm(SESSION, plan["name"], False)
        self._write_private(self._moved_path(plan["name"]),
                            plan["system_xml"])
        try:
            self.backend.define(session, plan["xml"])
        except RuntimeError:
            os.remove(self._moved_path(plan["name"]))
            raise
        return ["pkexec", sys.executable, "-I", movehelper.__file__,
                "to-user", plan["name"]]

    def move_finish(self, plan, output):
        """After the root half succeeded: write the UEFI variables."""
        found = json.loads(output.strip().splitlines()[-1])
        if found.get("nvram") and plan["nvram"]:
            os.makedirs(os.path.dirname(plan["nvram"]), mode=0o700,
                        exist_ok=True)
            descriptor = os.open(plan["nvram"],
                                 os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                                 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(base64.b64decode(found["nvram"]))
        return Vm(SESSION, plan["name"], False)

    def move_abort(self, plan):
        """After the root half failed or was refused: nothing moved."""
        session = Vm(SESSION, plan["name"], False)
        try:
            self.backend.undefine(session)
        finally:
            if os.path.exists(self._moved_path(plan["name"])):
                os.remove(self._moved_path(plan["name"]))

    def move_back_command(self, vm):
        if not self.moved_here(vm):
            raise RuntimeError("convirt did not move %s here" % vm.name)
        if self.refresh_running(vm):
            raise RuntimeError("shut %s down first" % vm.name)
        return ["pkexec", sys.executable, "-I", movehelper.__file__,
                "to-system", vm.name]

    def move_back_finish(self, vm):
        """After the root half defined the system copy again."""
        self.backend.undefine(vm)
        os.remove(self._moved_path(vm.name))
        return Vm(URIS[1], vm.name, False)

    def pending(self, vm):
        """Switches whose stored value differs from the running VM."""
        if not vm.running:
            return []
        live = core.values(core.parse(self.backend.xml(vm, live=True)))
        stored = core.values(self.stored(vm))
        pending = [name for name in core.SWITCHES
                   if live[name] != stored[name]]
        if stored["sound"] == "off":
            # Taking the card out is one change; the rows that hang off
            # the card go with it.
            pending = [name for name in pending
                       if name == "sound" or name not in core.SOUND_ROWS]
        return pending

    def change(self, vm, switch, value, facts=None):
        """Apply one switch. Return True if the definition changed."""
        if switch == "display" and value in core.OWN_WINDOW \
                and not vm.session:
            raise RuntimeError("a system VM cannot use its own window")
        if switch == "audio" and value in core.AUDIO_MODULES:
            types = self.backend.audio_types(vm)
            if types is not None and value not in types:
                module = core.AUDIO_MODULES[value]
                command = packages.qemu_install((module,), self.family)
                raise RuntimeError(
                    "QEMU's %s module is not installed%s" % (
                        module, "; install: " + command if command else ""))
        if switch == "accel3d" and value == "on":
            problem = core.gl_problem(
                self.backend.render_nodes(vm), self.family,
                self.gl_missing(core.parse(self.backend.xml(vm))))
            if problem:
                raise RuntimeError(
                    "3D acceleration cannot work on this host: %s. "
                    "With it on, the VM would not start "
                    "or would gain nothing." % problem)
        original = self.backend.xml(vm)
        root = core.parse(original)
        if core.same_value(switch, core.values(root)[switch], value):
            return False
        try:
            core.apply(root, switch, value, facts)
        except ValueError as error:
            raise RuntimeError(str(error))
        backup = self._save_backup(vm, original)
        try:
            self.backend.define(vm, core.serialize(root))
        except RuntimeError:
            os.remove(backup)
            raise
        # libvirt fills in defaults when it stores a definition; if one of
        # them undid the change, apply once more on what it stored.
        root = self.stored(vm)
        if not core.same_value(switch, core.values(root)[switch], value):
            core.apply(root, switch, value, facts)
            self.backend.define(vm, core.serialize(root))
        return True

    # ------------------------------------------------------------- slots

    def slots(self, vm):
        """Names of the saved copies of this VM's definition."""
        directory = self._slot_dir(vm)
        if not os.path.isdir(directory):
            return []
        return sorted(f[:-4] for f in os.listdir(directory)
                      if f.endswith(".xml"))

    def save_slot(self, vm, name):
        """Keep an exact copy of the stored definition under a name."""
        name = name.strip()
        allowed = all(c.isalnum() or c in " -_" for c in name)
        if not name or len(name) > 32 or not allowed:
            raise RuntimeError(
                "profile name: 1 to 32 letters, digits, spaces, - or _")
        if name == ORIGINAL and ORIGINAL in self.slots(vm):
            raise RuntimeError("the original profile is kept as it is")
        self._write_private(self._slot_path(vm, name), self.backend.xml(vm))

    def restore_slot(self, vm, name):
        """Put a saved definition back. Undo returns to the one replaced."""
        if name not in self.slots(vm):
            raise RuntimeError("no profile named %s" % name)
        with open(self._slot_path(vm, name)) as handle:
            text = handle.read()
        backup = self._save_backup(vm, self.backend.xml(vm))
        try:
            self.backend.define(vm, text)
        except RuntimeError:
            os.remove(backup)
            raise

    def _slot_dir(self, vm):
        return os.path.join(self._vm_dir(vm), "slots")

    def _slot_path(self, vm, name):
        return os.path.join(self._slot_dir(vm), name + ".xml")

    def _write_private(self, path, text):
        slot_dir = os.path.dirname(path)
        os.makedirs(os.path.dirname(slot_dir), mode=0o700, exist_ok=True)
        os.makedirs(slot_dir, mode=0o700, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                             0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(text)

    def can_undo(self, vm):
        return bool(self._backups(vm))

    def undo(self, vm):
        backups = self._backups(vm)
        if not backups:
            raise RuntimeError("nothing to undo")
        with open(backups[-1]) as handle:
            self.backend.define(vm, handle.read())
        os.remove(backups[-1])

    def _vm_dir(self, vm):
        kind = "session" if vm.session else "system"
        safe = "".join(c if c.isalnum() or c in "-_." else "_"
                       for c in vm.name)
        return os.path.join(self.backups, "%s-%s" % (kind, safe))

    def _backups(self, vm):
        directory = self._vm_dir(vm)
        if not os.path.isdir(directory):
            return []
        # Backups are named by the time they were made; the folder also
        # holds last-start.xml, which is not one.
        return sorted(os.path.join(directory, f)
                      for f in os.listdir(directory)
                      if f.endswith(".xml") and f[:-4].isdigit())

    def _save_backup(self, vm, text):
        directory = self._vm_dir(vm)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        if ORIGINAL not in self.slots(vm):
            self._write_private(self._slot_path(vm, ORIGINAL), text)
        path = os.path.join(directory, "%d.xml" % time.time_ns())
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(text)
        for old in self._backups(vm)[:-KEEP_BACKUPS]:
            os.remove(old)
        return path
