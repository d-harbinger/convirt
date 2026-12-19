"""Turn a system VM's definition into one the session connection can run.

A VM under qemu:///system runs QEMU as libvirt's user, which cannot open
a window in the desktop session; under qemu:///session QEMU runs as the
desktop user, so an own window (SDL or GTK) with 3D works there. Moving
keeps the disks where they are and changes only what the session cannot
use as it is:

- a libvirt network becomes its bridge (virbr0 for "default"), reached
  through QEMU's bridge helper, with the same MAC address, so the guest
  stays on the same network;
- a virtiofs share gets an ID map in which the desktop user's own UID and
  GID map to themselves, so files the guest's user writes keep the owner
  they had under the system connection; other IDs go to the user's
  subordinate range, as libvirt's own default does;
- the UEFI variables file moves to the user's libvirt folder;
- unix channel paths in libvirt's system folders are dropped, so the
  session picks its own.

What the session cannot have at all (host devices, macvtap, block
devices, storage pool volumes) is refused, with the reason, before
anything changes. The functions here touch neither libvirt nor files.
"""
import copy
import os

from . import core

SYSTEM_DIRS = ("/var/lib/libvirt/", "/run/libvirt/", "/var/run/libvirt/")


def blockers(root):
    """Why this definition cannot run under the session, or []."""
    found = []
    devices = core._devices(root)
    if devices.find("hostdev") is not None:
        found.append("a host device is passed through to the guest")
    for interface in devices.findall("interface"):
        if interface.get("type") == "direct":
            found.append("a network card uses macvtap")
        elif interface.get("type") not in ("network", "bridge", "user"):
            found.append("a network card of type %s" % interface.get("type"))
    for disk in devices.findall("disk"):
        if disk.get("type") == "block":
            found.append("a disk is a host block device")
        elif disk.get("type") == "volume":
            found.append("a disk is a volume of a libvirt storage pool")
    return found


def disk_files(root):
    """The disk image files the guest uses, as (path, read_only)."""
    found = []
    for disk in core._devices(root).findall("disk"):
        source = disk.find("source")
        if disk.get("type") == "file" and source is not None \
                and source.get("file"):
            found.append((source.get("file"),
                          disk.find("readonly") is not None))
    return found


def nvram_path(root):
    nvram = root.find("os/nvram")
    if nvram is not None and (nvram.text or "").strip():
        return nvram.text.strip()
    return None


def networks(root):
    """The libvirt networks the guest's cards are plugged into."""
    names = []
    for interface in core._devices(root).findall("interface"):
        source = interface.find("source")
        if interface.get("type") == "network" and source is not None:
            names.append(source.get("network"))
    return names


def has_virtiofs(root):
    return any(_virtiofs(fs) for fs in core._devices(root).findall(
        "filesystem"))


def _virtiofs(fs):
    driver = fs.find("driver")
    return driver is not None and driver.get("type") == "virtiofs"


def idmap(own, sub):
    """An ID map in which own maps to itself and every other ID from 0 to
    sub's count goes to the subordinate range sub = (start, count)."""
    start, count = sub
    entries = []
    if own > 0:
        entries.append((0, start, min(own, count)))
    if own < count:
        entries.append((own + 1, start + own, count - own - 1))
    entries.insert(1 if own > 0 else 0, (own, own, 1))
    return [e for e in entries if e[2] > 0]


def to_session(root, bridges, uid, gid, subuid, subgid, nvram):
    """A copy of the system definition root, made for the session.

    bridges maps each network name to its bridge; uid and gid are the
    desktop user's; subuid and subgid are its (start, count) ranges, or
    None when the VM has no virtiofs share; nvram is the new path of the
    UEFI variables file, or None when the VM has none.
    """
    problems = blockers(root)
    if problems:
        raise ValueError("; ".join(problems))
    root = copy.deepcopy(root)
    devices = core._devices(root)

    for interface in devices.findall("interface"):
        source = interface.find("source")
        if interface.get("type") != "network" or source is None:
            continue
        name = source.get("network")
        if name not in bridges:
            raise ValueError("the network %s has no bridge" % name)
        interface.set("type", "bridge")
        source.attrib.clear()
        source.set("bridge", bridges[name])

    for fs in devices.findall("filesystem"):
        if not _virtiofs(fs):
            continue
        if subuid is None or subgid is None:
            raise ValueError("this user has no subordinate IDs in "
                             "/etc/subuid and /etc/subgid, which a shared "
                             "folder under the session needs")
        for old in fs.findall("idmap"):
            fs.remove(old)
        mapping = core.ET.SubElement(fs, "idmap")
        for tag, own, sub in (("uid", uid, subuid), ("gid", gid, subgid)):
            for start, target, count in idmap(own, sub):
                core.ET.SubElement(mapping, tag, {
                    "start": str(start), "target": str(target),
                    "count": str(count)})

    if nvram:
        element = root.find("os/nvram")
        if element is not None:
            element.text = nvram

    for channel in devices.findall("channel"):
        source = channel.find("source")
        if channel.get("type") == "unix" and source is not None \
                and source.get("path", "").startswith(SYSTEM_DIRS):
            del source.attrib["path"]
    return root


def session_nvram(name, home):
    """Where the session keeps the UEFI variables of the VM named name."""
    return os.path.join(home, ".config", "libvirt", "qemu", "nvram",
                        name + "_VARS.fd")


def subids(user, path):
    """(start, count) of user's first subordinate range in path, or None."""
    try:
        with open(path) as handle:
            for line in handle:
                fields = line.strip().split(":")
                if len(fields) == 3 and fields[0] == user:
                    return int(fields[1]), int(fields[2])
    except (OSError, ValueError):
        return None
    return None
