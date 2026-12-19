"""Which package of this host's distribution holds a QEMU module or Mesa.

Three families are known: Fedora, Arch and Debian (Ubuntu and Mint
included), each with derivatives that name it in ID_LIKE. The names were
read from each family's own package index (dnf repoquery, the Arch
package search API, packages.debian.org and packages.ubuntu.com). On any
other distribution nothing is suggested, so no name is guessed.
"""

FAMILIES = ("fedora", "arch", "debian")
# Rebuilds of Red Hat Enterprise Linux name ID_LIKE fedora but package
# QEMU differently (qemu-kvm-*), so they are not taken for Fedora.
NOT_FEDORA = ("rhel", "centos", "rocky", "almalinux", "ol")

# Debian packs QEMU's modules into a few packages.
DEBIAN_QEMU = {
    "hw-display-virtio-gpu-gl": "qemu-system-modules-opengl",
    "hw-display-virtio-vga-gl": "qemu-system-modules-opengl",
    "ui-opengl": "qemu-system-modules-opengl",
    "ui-egl-headless": "qemu-system-modules-opengl",
    "audio-dbus": "qemu-system-modules-opengl",
    "ui-spice-core": "qemu-system-modules-spice",
    "audio-spice": "qemu-system-modules-spice",
    "ui-sdl": "qemu-system-gui",
    "ui-gtk": "qemu-system-gui",
    "audio-pipewire": "qemu-system-gui",
    "audio-pa": "qemu-system-gui",
    "audio-sdl": "qemu-system-gui",
    "audio-jack": "qemu-system-gui",
    "audio-alsa": "qemu-system-common",
    "audio-oss": "qemu-system-common",
}
# Mesa's GBM, EGL and hardware drivers.
MESA = {
    "fedora": ("mesa-dri-drivers", "mesa-libEGL", "mesa-libgbm"),
    "arch": ("mesa",),
    "debian": ("libgl1-mesa-dri", "libegl-mesa0", "libgbm1"),
}
INSTALL = {
    "fedora": "sudo dnf install",
    "arch": "sudo pacman -S",
    "debian": "sudo apt install",
}
# Kernel GPU drivers whose OpenGL comes from Mesa, so a failing or
# software-only OpenGL on them is a missing or broken Mesa package.
MESA_DRIVERS = ("amdgpu", "radeon", "i915", "xe", "nouveau")


def family(path="/etc/os-release"):
    """fedora, arch or debian for this host, or None."""
    fields = {}
    try:
        with open(path) as handle:
            for line in handle:
                key, _, value = line.strip().partition("=")
                fields[key] = value.strip().strip("\"'")
    except OSError:
        return None
    own = fields.get("ID", "")
    if own in NOT_FEDORA:
        return None
    for name in [own] + fields.get("ID_LIKE", "").split():
        if name == "ubuntu":
            name = "debian"
        if name in FAMILIES:
            return name
    return None


def qemu_package(module, family):
    """The package that holds a QEMU module such as ui-opengl, or None."""
    if family == "fedora":
        if module.startswith("hw-display-"):
            return "qemu-device-display-" + module[len("hw-display-"):]
        return "qemu-" + module
    if family == "arch":
        return "qemu-" + module
    if family == "debian":
        return DEBIAN_QEMU.get(module)
    return None


def install(packages, family):
    """The command that installs packages, or None when unknown."""
    names = []
    for name in packages:
        if name and name not in names:
            names.append(name)
    if family not in INSTALL or not names:
        return None
    return "%s %s" % (INSTALL[family], " ".join(names))


def qemu_install(modules, family):
    """The install command for QEMU modules, or None."""
    found = [qemu_package(m, family) for m in modules]
    if None in found:
        return None
    return install(found, family)


def mesa_install(driver, family):
    """The install command for Mesa when driver gets its OpenGL from it."""
    if driver not in MESA_DRIVERS:
        return None
    return install(MESA.get(family, ()), family)
