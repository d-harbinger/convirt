"""Let libvirt's QEMU open an NVIDIA GPU for 3D, once per host.

A VM under the system connection runs QEMU as libvirt's own user, in a
private /dev that holds only the devices libvirt's cgroup_device_acl
allows, plus the render node. NVIDIA's OpenGL also opens /dev/nvidiactl,
/dev/nvidiaN and /dev/nvidia-modeset; without them EGL fails inside QEMU
("egl: eglInitialize failed: EGL_NOT_INITIALIZED") and the VM does not
start. libvirt has no setting per VM for this: the list is host-wide, in
/etc/libvirt/qemu.conf.

The pure functions here work out the change. Run as a program, through
pkexec, this file makes it as root:

    hostsetup.py apply DEVICE...   add the devices, keeping a backup
    hostsetup.py undo              put the backup back

Both restart libvirt's QEMU daemon if it is running; running VMs keep
running, and the list applies to each VM's next start. The program trusts
nothing it is given: every device must be an NVIDIA or DRI render
character device that exists.
"""
import os
import re
import shutil
import stat
import subprocess
import sys

CONF = "/etc/libvirt/qemu.conf"
BACKUP = CONF + ".convirt-backup"
MARK = "# convirt: devices added for 3D acceleration; " \
       "convirt's Undo host setup restores " + BACKUP
DEVICE = re.compile(r"/dev/(nvidiactl|nvidia-modeset|nvidia[0-9]+|"
                    r"dri/renderD[0-9]+)")
ACTIVE = re.compile(r"^cgroup_device_acl\s*=\s*\[(.*?)\]", re.M | re.S)
COMMENTED = re.compile(r"^#\s*cgroup_device_acl\s*=\s*\[\n((?:#.*\n)*?)#\s*\]",
                       re.M)
DAEMONS = ("virtqemud.service", "libvirtd.service")


def nvidia_devices(root="/dev"):
    """The NVIDIA device files NVIDIA's OpenGL opens, as they exist."""
    names = ["nvidiactl", "nvidia-modeset"] + sorted(
        (n for n in _list(root) if re.fullmatch(r"nvidia[0-9]+", n)),
        key=lambda n: int(n[6:]))
    return [os.path.join(root, n) for n in names
            if os.path.exists(os.path.join(root, n))]


def _list(root):
    try:
        return os.listdir(root)
    except OSError:
        return []


def entries(body):
    return re.findall(r'"([^"]+)"', body)


def allowed(text):
    """The devices an active cgroup_device_acl allows, or None when the
    file leaves libvirt's built-in list in force."""
    found = ACTIVE.search(text)
    return entries(found.group(1)) if found else None


def missing(text, devices):
    """Which devices the configuration does not allow yet."""
    have = allowed(text) or []
    return [d for d in devices if d not in have]


def edit(text, devices):
    """qemu.conf with devices added to cgroup_device_acl.

    An active list gains the devices in place. Otherwise the commented
    list the file ships with, which holds this libvirt's built-in
    defaults, is made active with the devices added. A file with neither
    is refused rather than guessed at.
    """
    found = ACTIVE.search(text)
    if found:
        have = entries(found.group(1))
        start, end = found.span()
    else:
        commented = COMMENTED.search(text)
        if not commented:
            raise ValueError("qemu.conf has no cgroup_device_acl list, "
                             "commented or not, to start from")
        have = entries(commented.group(1))
        start = end = commented.end()
    wanted = have + [d for d in devices if d not in have]
    block = "%s\ncgroup_device_acl = [\n%s\n]" % (
        MARK, ",\n".join('    "%s"' % d for d in wanted))
    prefix = text[:start]
    if not found:
        prefix += "\n"
    return prefix + block + text[end:]


def check_devices(devices):
    """Refuse anything that is not an existing NVIDIA or render device."""
    if not devices:
        raise ValueError("no devices given")
    for device in devices:
        if not DEVICE.fullmatch(device):
            raise ValueError("not an NVIDIA or render device: %s" % device)
        try:
            mode = os.stat(device).st_mode
        except OSError:
            raise ValueError("no such device: %s" % device)
        if not stat.S_ISCHR(mode):
            raise ValueError("not a character device: %s" % device)


def restart(run=subprocess.run):
    """Restart libvirt's QEMU daemon if one is running. A socket-started
    daemon that is not running reads the new file when it next starts."""
    for unit in DAEMONS:
        if run(["systemctl", "is-active", "--quiet", unit]).returncode == 0:
            run(["systemctl", "restart", unit], check=True)
            return unit
    return None


def apply(devices, conf=CONF, backup=BACKUP, check=check_devices):
    check(devices)
    with open(conf) as handle:
        text = handle.read()
    if not missing(text, devices):
        return "already allowed"
    new = edit(text, devices)
    if not os.path.exists(backup):
        shutil.copy2(conf, backup)
    # Written in place, so the file keeps its owner, mode and SELinux label.
    with open(conf, "w") as handle:
        handle.write(new)
    return "allowed " + ", ".join(missing(text, devices))


def undo(conf=CONF, backup=BACKUP):
    if not os.path.exists(backup):
        raise ValueError("there is no host setup by convirt to undo")
    with open(backup) as handle:
        text = handle.read()
    with open(conf, "w") as handle:
        handle.write(text)
    os.remove(backup)
    return "restored " + conf


def main(argv):
    if os.geteuid() != 0:
        print("run through pkexec, as root", file=sys.stderr)
        return 2
    try:
        if len(argv) >= 3 and argv[1] == "apply":
            said = apply(argv[2:])
        elif len(argv) == 2 and argv[1] == "undo":
            said = undo()
        else:
            print("usage: hostsetup.py apply DEVICE... | undo",
                  file=sys.stderr)
            return 2
        unit = restart()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print("error: %s" % error, file=sys.stderr)
        return 1
    print(said + ("; restarted " + unit if unit else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
