"""The root half of moving a system VM to the session, and back.

Run through pkexec, which names the desktop user in PKEXEC_UID:

    movehelper.py to-user NAME     hand the shut-off system VM's disks to
                                   the user, print its UEFI variables,
                                   allow its bridges for QEMU's bridge
                                   helper, and undefine the system copy
    movehelper.py to-system NAME   define the system copy again and give
                                   the disks back their old owners

It takes only a VM name and reads everything else from libvirt, so what
it changes is what that VM uses. What to-user changes is recorded in
/var/lib/libvirt/convirt-moved/NAME.json (root only), and to-system puts
exactly that back. A to-user that fails part way undoes what it did.
"""
import base64
import json
import os
import pwd
import re
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))

from convirtlib import core, move  # noqa: E402

STORE = "/var/lib/libvirt/convirt-moved"
BRIDGE_CONF = "/etc/qemu/bridge.conf"
SYSTEM = "qemu:///system"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}")


def virsh(*args, stdin=None, run=subprocess.run):
    result = run(["virsh", "-c", SYSTEM] + list(args), input=stdin,
                 capture_output=True, text=True)
    if result.returncode != 0:
        raise ValueError(result.stderr.strip() or "virsh failed")
    return result.stdout


def bridge_of(network, run=subprocess.run):
    found = core.parse(virsh("net-dumpxml", network, run=run)).find("bridge")
    if found is None or not found.get("name"):
        raise ValueError("the network %s has no bridge" % network)
    return found.get("name")


def allow_bridges(bridges, conf=BRIDGE_CONF):
    """Add an allow line for each bridge QEMU's bridge helper must use;
    return the lines added."""
    try:
        with open(conf) as handle:
            text = handle.read()
    except FileNotFoundError:
        text = ""
    have = {line.split()[1] for line in text.splitlines()
            if len(line.split()) == 2 and line.split()[0] == "allow"}
    if "all" in have:
        return []
    added = ["allow %s" % b for b in sorted(set(bridges)) if b not in have]
    if added:
        os.makedirs(os.path.dirname(conf), exist_ok=True)
        with open(conf, "a") as handle:
            if text and not text.endswith("\n"):
                handle.write("\n")
            handle.write("\n".join(added) + "\n")
    return added


def to_user(name, uid, run=subprocess.run, store=STORE, conf=BRIDGE_CONF,
            chown=os.chown):
    gid = pwd.getpwuid(uid).pw_gid
    if virsh("domstate", name, run=run).strip() != "shut off":
        raise ValueError("%s is not shut off" % name)
    text = virsh("dumpxml", "--inactive", "--security-info", name, run=run)
    root = core.parse(text)
    problems = move.blockers(root)
    if problems:
        raise ValueError("; ".join(problems))
    owners, done = {}, []
    try:
        for path, read_only in move.disk_files(root):
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("%s is not a plain file" % path)
            if read_only and info.st_mode & stat.S_IROTH:
                continue
            owners[path] = [info.st_uid, info.st_gid,
                            stat.S_IMODE(info.st_mode)]
            chown(path, uid, gid)
            done.append(path)
        nvram = move.nvram_path(root)
        data = None
        if nvram:
            with open(nvram, "rb") as handle:
                data = base64.b64encode(handle.read()).decode()
        bridges = [bridge_of(n, run) for n in move.networks(root)]
        added = allow_bridges(bridges, conf)
        os.makedirs(store, mode=0o700, exist_ok=True)
        record = os.path.join(store, name + ".json")
        descriptor = os.open(record, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                             0o600)
        with os.fdopen(descriptor, "w") as handle:
            json.dump({"xml": text, "owners": owners,
                       "bridge_lines": added}, handle)
        flags = ["--keep-nvram"] if nvram else []
        virsh("undefine", name, *flags, run=run)
    except (OSError, ValueError):
        for path in done:
            chown(path, owners[path][0], owners[path][1])
        raise
    return {"nvram": data}


def to_system(name, run=subprocess.run, store=STORE, chown=os.chown):
    record = os.path.join(store, name + ".json")
    if not os.path.exists(record):
        raise ValueError("convirt did not move %s from the system "
                         "connection" % name)
    with open(record) as handle:
        saved = json.load(handle)
    result = run(["virsh", "-c", SYSTEM, "domstate", name],
                 capture_output=True, text=True)
    if result.returncode == 0:
        raise ValueError("a system VM named %s exists already" % name)
    for path, (uid, gid, _mode) in saved["owners"].items():
        if os.path.exists(path):
            chown(path, uid, gid)
    virsh("define", "/dev/stdin", stdin=saved["xml"], run=run)
    os.remove(record)
    return {}


def main(argv):
    if os.geteuid() != 0 or "PKEXEC_UID" not in os.environ:
        print("run through pkexec, as root", file=sys.stderr)
        return 2
    if len(argv) != 3 or argv[1] not in ("to-user", "to-system") \
            or not NAME.fullmatch(argv[2]):
        print("usage: movehelper.py to-user|to-system NAME", file=sys.stderr)
        return 2
    try:
        if argv[1] == "to-user":
            out = to_user(argv[2], int(os.environ["PKEXEC_UID"]))
        else:
            out = to_system(argv[2])
    except (OSError, ValueError, KeyError) as error:
        print("error: %s" % error, file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
