# CLAUDE.md — convirt

A desktop tool that shows the sound (card, microphone codec, host sound system, output and input device, latency, sample rate), 3D acceleration, display, shared clipboard and network of a libvirt virtual machine as a short list of rows, with saved profiles, and changes them through `virsh`. MIT-licensed.

## Project at a glance

- **Stack**: Python 3.9+ standard library, plus GTK 3 through PyGObject for the window. There are no pip dependencies and no virtual environment.
- **Modules**: `convirtlib/core.py` reads and edits a domain definition as an ElementTree and touches neither libvirt nor the screen. `convirtlib/manager.py` runs `virsh`, keeps the backups, applies changes, and starts and shuts down VMs. `convirtlib/check.py` checks the 3D path on the host: render node, OpenGL on it, QEMU modules, the running QEMU's arguments and its log. `convirtlib/glprobe.py` is the OpenGL test, run as its own process. `convirtlib/hostsetup.py` is the one-time host setup for 3D on an NVIDIA GPU, run as root through `pkexec`; it only edits `cgroup_device_acl` in `/etc/libvirt/qemu.conf`. `convirtlib/move.py` turns a system VM's definition into a session one, and `convirtlib/movehelper.py` is the root half of that move, run through `pkexec`. `convirtlib/packages.py` names the package of the host's distribution (Fedora, Arch or Debian family) that holds a QEMU module or Mesa. `convirtlib/ui.py` is the window. `convirtlib/cli.py` parses the command line. `convirt` is the launcher.
- **State**: previous definitions for undo, the definition of the last good start (`last-start.xml`), the saved profiles (folder `slots/`), a record of the host setup (`host-3d.txt`) and the system definition of each VM moved to the session (`moved/`), under `~/.local/state/convirt/`, mode 0600. Outside it, the host setup writes `/etc/libvirt/qemu.conf` and its backup beside it, and a move writes the UEFI variables under `~/.config/libvirt/qemu/nvram/` and, as root, `/etc/qemu/bridge.conf` and `/var/lib/libvirt/convirt-moved/`.

## Run, install, test

| Task | Command |
|---|---|
| Run | `./convirt` (window) or `./convirt list` |
| Menu entry | `sh install.sh`, removed with `sh install.sh --remove` |
| Tests | `python3 -m unittest discover -s tests` |

## Verification boundary

The tests cover `core.py`, the change and undo flow, and the 3D check (with a fake `/proc`, log and module folder) on sample definitions through the `Files` backend, which treats a directory of XML files as the set of VMs and a `NAME.live.xml` beside one as running. Keep `core.py` free of libvirt and GTK imports so it stays testable that way.

Four hidden options exist for checking the rest without a real VM: `--files DIR` swaps libvirt for that directory (its `system/` folder holds system VMs, its `networks/` folder holds libvirt networks, an `audio.json` holds the host's outputs, inputs and QEMU sound systems, and a `render.json` holds its render nodes with what OpenGL on them gave), `--backups DIR` moves the undo store, `--snapshot FILE` draws the window's content offscreen at its full natural height, every expander open, to a PNG and exits, and `--change SWITCH=VALUE` makes one change in the window before the PNG is drawn. `docs/screenshot.png` is made with them, from a running VM with a SPICE display after `--change audio=pipewire`.

The tree is shared with the host over virtiofs on the machines where convirt is developed, and the host's menu entry runs this folder. A change that spans several files is built in a worktree (`.worktrees/<slice>`) and merged when its tests pass, so the host never runs a half-made change.

Whether a display choice shows a picture is a property of the host's graphics driver and is verified on the host, by starting a VM.

The move to the session is tested on fixtures: the conversion of a UEFI system VM with a network card, a virtiofs share and an agent channel, and the root half against a fake virsh, including undo on failure and a symlinked disk. Whether virtiofsd accepts the ID map in which the user's UID maps to itself is verified only by starting a moved VM; the kernel side, a process that unshares its own user namespace mapped that way keeping the capabilities to act as the other mapped IDs, was checked on a Linux guest with `newuidmap`.

The host setup is tested on fixtures: its edit of libvirt's shipped `qemu.conf` format, the device check and apply and undo on a scratch file. The `pkexec` run, the daemon restart and QEMU opening the NVIDIA GPU are verified on a host with one: a system VM went from `EGL_NOT_INITIALIZED` at start to `[drm] features: +virgl` in the guest, whose OpenGL renderer then names the NVIDIA GPU behind virgl.

## Gotchas

- **A stored change is not a running change.** `virsh define` only affects the next full shut off and start. The window compares the running definition with the stored one and lists the switches that differ.
- **libvirt rewrites what it stores.** It fills in defaults on define, such as the `device` attribute of a virtio video model (libvirt 12.5.0 and newer). `Manager.change` re-reads the stored definition and applies the change once more if a default undid it.
- **virgl needs the `-gl` device.** 3D acceleration is only on when the video device is `virtio-vga-gl` or `virtio-gpu-gl` and a display with OpenGL exists. `accel3d="yes"` alone does not turn it on.
- **The GTK window is a raw QEMU argument.** libvirt has no GTK graphics type, so `display gtk` removes every `<graphics>` element, which makes libvirt pass `-display none`, and adds `-display gtk,gl=on|off` through `<qemu:commandline>`; QEMU uses the last `-display` it is given.
- **An own-window display needs the session's variables.** libvirt starts QEMU with a nearly empty environment, so `WAYLAND_DISPLAY` and `XDG_RUNTIME_DIR` (or `DISPLAY` and `XAUTHORITY` on X11) are passed through `<qemu:env>`. They are read from the environment the tool runs in.
- **SPICE-only devices go with the SPICE display.** A `spicevmc` channel or USB redirection device cannot exist without a SPICE display, so switching to an own window removes them.
- **System VMs cannot use an own window.** QEMU under `qemu:///system` runs as another user and cannot reach the desktop session.

## Where things are documented

- `README.md` — requirements per distribution, usage, what each change does, and the risk of 3D acceleration.
