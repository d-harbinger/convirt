# convirt

![The convirt window: rows grouped under Sound (card, microphone, host sound system, output, input, and latency and sample rate under an expander), Picture and Links to the host; amber caution icons beside the session VM, the microphone and the shared clipboard, grey notes beside host sound and the network; a green line confirms a change of host sound to PipeWire, the changed row is marked to apply at the next start, and an amber line offers Shut down and start](docs/screenshot.png)

convirt shows the sound, display and host-link settings of a libvirt virtual machine as a short list of rows, and changes them without hand-editing XML. Profiles keep exact copies of a configuration.

| Row | Values | What it controls |
|---|---|---|
| Sound card | off, or a model: Intel HDA (ICH9, ICH6), AC97, USB audio, virtio sound, ES1370, SB16 | Which sound card the guest has, if any. Each model says whether it records: USB audio and SB16 play only. |
| Microphone | none, microphone, line in | On an Intel HDA card, the codec: `hda-output` plays only, `hda-micro` gives the guest a microphone, `hda-duplex` (QEMU's default) a line in. Other cards have a fixed input. |
| Host sound | PipeWire, PulseAudio, SPICE, ALSA, SDL, JACK, OSS, D-Bus, none | The host sound system QEMU plays into and records from. SPICE sends the sound to the viewer and needs the virt-manager display. A system whose QEMU module is missing is marked "not installed". |
| Plays to | the host's default output, or one of its outputs | With PipeWire or PulseAudio, which host output the guest plays to. The list holds what the host has. |
| Records from | the host's default input, or one of its inputs | With PipeWire or PulseAudio, which host input the guest's microphone hears. |
| Latency | default, 10 to 200 ms | Under **Latency and sample rate**: the latency asked of PipeWire or PulseAudio. |
| Sample rate | the guest's choice, 44.1 kHz, 48 kHz | Under **Latency and sample rate**: a fixed rate both ways, so QEMU does not convert. |
| 3D acceleration | on, off | Whether the guest renders on the host GPU through virgl. |
| Display | Own window (SDL), Own window (GTK), virt-manager | A QEMU window on the desktop, of either kind, or a SPICE display shown inside virt-manager. |
| Screens | 1 to 4 | How many screens the guest sees (libvirt's `heads` on a virtio or QXL video model). With the SPICE display, **Open** shows each screen in its own virt-viewer window, which can go full screen on its own monitor (*View → Displays* turns each one on); virt-manager's console shows only the first. The SDL window shows only the first screen: it does not report the others as present, so the guest keeps them disconnected. How the GTK window shows extra screens is not yet checked. |
| Shared clipboard | on, off | Whether host and guest share the clipboard. Only the virt-manager display has one. |
| Network | unplugged, or a connection | What the network card is plugged into: a libvirt network, a host bridge, macvtap on a wired host interface, or user-mode networking. The list holds what the host has. |

Each row states what its current value means, from the definition and from what the host has: the microphone row says what the guest's input hears, and a row that does not apply to the chosen sound system or card is shown fixed with the reason. A change is stored at once and takes effect at the next full shut off and start of the VM. Two lines under the rows hold their place: the first confirms the last change in green (red when it failed) with **Undo**, then fades to grey; the second says whether the running VM matches. While a VM runs, a changed row is marked "at next start" and says what runs now and what the next start brings, and the second line offers **Shut down and start**: convirt asks the guest to shut down, as its power button would, waits up to a minute (then offers Force off), and starts it again. **Start**, **Shut down** and **Open** (the VM's screen in virt-viewer or virt-manager) sit beside the VM's name, so the whole round trip happens in one window.

## Does 3D work?

The 3D row's **Details**, and `./convirt check VM` from a shell, check each step the 3D path needs and say which one fails:

- a GPU render node on the host that QEMU can open, and its driver;
- OpenGL on that node, tried the way QEMU tries it (a GBM device, then EGL, then a context), naming the renderer it gets. A driver Mesa cannot start fails here (`EGL_NOT_INITIALIZED`), and a renderer that is software (`llvmpipe`) means the host has no hardware 3D to pass through. For a system VM this is tried as the user running convirt, not as libvirt's QEMU user, so a pass there does not cover libvirt's confinement of QEMU;
- the QEMU modules for virgl and the chosen display (`hw-display-virtio-gpu-gl`, `ui-opengl`, `ui-sdl` and the like; Arch, Debian and Fedora ship them as separate packages);
- for a running VM, what QEMU was actually started with (a `-gl` video device and an OpenGL display), read from its process;
- what QEMU wrote to its log since the VM last started. A system VM's log is readable by root only, so the check prints the `sudo tail` line instead.

The host's lines are checked whether 3D is on or off, so they answer before the switch is turned. When the host has no render node, no OpenGL on it, or only software OpenGL, the switch is fixed off and the row says why; `convirt set VM accel3d on` refuses the same way, and nothing is stored. A switch already on stays movable, so it can be turned off. The OpenGL test runs once per start of convirt, in its own process (`convirtlib/glprobe.py`), so a driver that crashes takes only the test down.

The row itself reads "✓ working in QEMU" or "✗ not working" with the first failing step. A running QEMU with the GL device and an OpenGL display counts as working even when its log cannot be read, since QEMU exits at start when its OpenGL fails. Each check is saved to `~/.local/state/convirt/3d-<session|system>-<vm>.txt`. Inside a Linux guest, `journalctl -k | grep virgl` showing `+virgl` is the final word.

## Requirements

- Linux with libvirt and the `virsh` command.
- Python 3.9 or newer.
- For the window: GTK 3 and its Python bindings. A machine with virt-manager installed already has them.

| Distribution | Packages |
|---|---|
| Arch and derivatives | `python-gobject gtk3 libvirt` |
| Debian, Ubuntu, Mint | `python3-gi gir1.2-gtk-3.0 libvirt-clients` |
| Fedora | `python3-gobject gtk3 libvirt-client` |

The tool installs nothing and runs on the machine that hosts the VMs. It needs no root, except for the one-time host setup for 3D on an NVIDIA GPU (below), which asks for the admin password through polkit (`pkexec`). For **Open**, virt-viewer or virt-manager.

3D acceleration also needs a host GPU with hardware OpenGL, its Mesa driver, and QEMU's OpenGL modules. A virtual GPU without 3D of its own cannot be given 3D by any package.

| Distribution | Packages for 3D |
|---|---|
| Arch and derivatives | `mesa qemu-hw-display-virtio-gpu-gl qemu-hw-display-virtio-vga-gl qemu-ui-opengl qemu-ui-egl-headless` |
| Debian, Ubuntu, Mint | `libgl1-mesa-dri libegl-mesa0 libgbm1 qemu-system-modules-opengl` |
| Fedora | `mesa-dri-drivers mesa-libEGL mesa-libgbm qemu-device-display-virtio-gpu-gl qemu-device-display-virtio-vga-gl qemu-ui-opengl qemu-ui-egl-headless` |

An own window also needs `ui-sdl` or `ui-gtk` (Arch `qemu-ui-sdl`, `qemu-ui-gtk`; Fedora the same names; Debian `qemu-system-gui`), and the virt-manager display needs `ui-spice-core` (Arch and Fedora `qemu-ui-spice-core`; Debian `qemu-system-modules-spice`). On these three families, the 3D row, **Details** and a refused change name the missing packages with the command that installs them; on other distributions they name the missing QEMU module or library.

## Run

```sh
git clone https://github.com/d-harbinger/convirt.git
cd convirt
./convirt
```

To add it to the application menu, and to take it out again:

```sh
sh install.sh
sh install.sh --remove
```

The menu entry points at the cloned folder, so the folder has to stay where it is.

The same switches work from a shell:

```sh
./convirt list
./convirt show workstation
./convirt set workstation mic off
./convirt undo workstation
./convirt revert workstation      # back to the settings it last started with
./convirt stop workstation        # as the power button; `off` powers off at once
./convirt start workstation
./convirt check workstation       # exits 1 when 3D is set and not working
./convirt open workstation        # the window, on that VM
```

`sound` takes `off`, `on` or a model (`ich9`, `ich6`, `ac97`, `usb`, `virtio`, `es1370`, `sb16`). `mic` takes `off`, `on` (line in) or `micro`. `audio` takes `default` (libvirt's choice for the display), `pipewire`, `pulseaudio`, `spice`, `alsa`, `sdl`, `jack`, `oss`, `dbus` or `none`. `speaker` and `recorder` take `default` or a device name as `pactl list sinks` and `pactl list sources` print it. `latency` takes `default` or milliseconds, `rate` takes `default` or a rate in Hz. `accel3d` and `clipboard` take `on` or `off`. `display` takes `sdl`, `gtk` or `spice`. `network` takes `off`, `on` (plug the cable back in), `network:NAME`, `bridge:NAME`, `direct:DEVICE` (macvtap) or `user`; the card keeps its model and MAC address.

## Also attached

Shared folders, host devices passed through to the guest and USB redirection ports also link a VM to its host, and they have no switch. The window and `convirt show` list them under "Also attached" so they are not missed. Remove them in virt-manager for a VM that holds untrusted software.

## Host setup for 3D on an NVIDIA GPU

A system VM's QEMU runs as libvirt's own user, in a private `/dev` holding only the devices libvirt's `cgroup_device_acl` allows, plus the render node. NVIDIA's proprietary driver also opens `/dev/nvidiactl`, `/dev/nvidiaN` and `/dev/nvidia-modeset`, so without them QEMU fails at start with `egl: eglInitialize failed: EGL_NOT_INITIALIZED`. libvirt has no setting per VM for this; the list is host-wide, in `/etc/libvirt/qemu.conf`. A session VM does not need it: its QEMU runs as the desktop user.

On a system VM whose host GPU is driven by `nvidia`, the 3D row says so and shows **Set up host…**. The button lists the exact devices and what they open, then asks for the admin password once through polkit and runs `convirtlib/hostsetup.py` as root, which:

- accepts only NVIDIA device files and DRI render nodes that exist as character devices;
- copies `qemu.conf` to `qemu.conf.convirt-backup` (once; a later setup keeps the first backup);
- adds the devices to `cgroup_device_acl`, starting from the defaults the file ships with when the list is still commented out, and changes nothing else;
- restarts `virtqemud` or `libvirtd` if one is running. Running VMs keep running; the list applies to each VM's next start.

It is done once per host, for every system VM. **Details** on the 3D row then offers **Undo host setup**, which puts the backup back; Undo puts back the whole file as it was, so an edit made to `qemu.conf` since the setup is lost with it. From a shell: `convirt host-setup VM` and `convirt host-undo`.

What it opens: every system VM's QEMU can open NVIDIA's device files, not only VMs with 3D. A guest that broke out of QEMU would reach the NVIDIA kernel driver. convirt records the setup in `~/.local/state/convirt/host-3d.txt`, because `qemu.conf` is readable by root only on most hosts.

On Fedora, SELinux can deny the NVIDIA driver inside libvirt's QEMU even after this setup; a start that still fails shows the error, and **Start as it last ran** returns the VM to settings that start.

## Move a VM to the session

libvirt runs each VM under one of two connections. Under the **system** connection (`qemu:///system`), QEMU runs as libvirt's own user, apart from the desktop. Under the **session** connection (`qemu:///session`), QEMU runs as the desktop user. Only a session VM can open its own window on the desktop, which is the one 3D path that draws straight to the screen; a system VM's 3D goes through the virt-manager display, where each frame is copied to the viewer and can tear. On NVIDIA's proprietary driver the viewer cannot take the frame without the copy.

**Move to session…** beside a shut-off system VM's name moves it. It first checks everything the session needs and names every reason it cannot, changing nothing. Then it:

- defines a session copy in which a card plugged into a libvirt network is plugged into that network's bridge (`virbr0` for `default`) through QEMU's bridge helper, with the same MAC address, so the guest keeps its network and address;
- gives a virtiofs share an ID map in which the desktop user's own UID and GID map to themselves, so files keep the owner they had; other guest IDs go to the user's range in `/etc/subuid` and `/etc/subgid` (libvirt 10.0 or newer);
- moves the UEFI variables to `~/.config/libvirt/qemu/nvram/`;
- asks for the admin password once and runs `convirtlib/movehelper.py` as root, which reads the VM's disks and networks from libvirt itself, gives the writable disk images to the user, adds `allow BRIDGE` to `/etc/qemu/bridge.conf` if missing, records what it changed in `/var/lib/libvirt/convirt-moved/`, and undefines the system copy so the VM cannot run twice.

If the password is not given or the root half fails, the session copy is removed and nothing has changed. **Move back to system…** beside a moved VM defines the system copy again from that record and gives the disks back their owners. `convirt move-to-session VM` and `convirt move-to-system VM` do the same from a shell.

What cannot move is refused: host devices passed through, macvtap cards, host block devices and storage pool volumes. A TPM starts empty under the session. What it opens: a guest that broke out of QEMU would act as the desktop user, not as libvirt's separate user.

## Profiles

A profile is an exact, named copy of one VM's configuration, including the parts that have no switch.

```sh
./convirt save workstation "video calls"
./convirt profiles workstation
./convirt restore workstation "video calls"
```

The configuration from before convirt first changed a VM is kept in a profile named `original`, which cannot be overwritten. Restoring a profile is itself a change, so undo returns to the configuration it replaced. `convirt slots` still lists them, and they are stored under `slots/` as before.

## What a change does

Every change reads the stored definition of the VM, edits it, saves the previous definition, and hands the new one to libvirt. If libvirt rejects it, the stored definition stays as it was.

- **Undo.** The previous definitions are kept in `~/.local/state/convirt/`, readable only by the owner, twenty per VM. Undo restores the newest one.
- **A start that fails.** Each start convirt makes that succeeds keeps the definition it started with (`last-start.xml` beside the backups). When a start fails, the error line offers **Start as it last ran**, which puts that definition back, every change since included, and starts the VM; `convirt revert VM` does the same from a shell. Before convirt has started a VM once, it offers **Undo last change and start** instead. Going back is itself a change, so Undo returns to the settings that failed.
- **Own window.** Both kinds remove the SPICE display and the devices that only exist with it (shared clipboard channel, USB redirection), point audio at PipeWire or PulseAudio, and pass the desktop session's display name to QEMU. Run the tool inside the desktop session so it can read that name.
- **SDL or GTK.** The two kinds differ in how they take the pointer. The SDL window holds the pointer whenever it is inside the window and lets go when it touches the window edge. The GTK window holds it only after a click. In both, Ctrl+Alt+G releases it. libvirt has no GTK display type, so the tool passes it to QEMU as a raw `-display` argument; whether the GTK window shows a picture with 3D on depends on the host's graphics driver.
- **virt-manager.** This display uses a private socket, not a TCP port, and restores the shared clipboard channel.
- **3D acceleration row.** The row says the switch is set and names the kernel driver of the host's GPU render node, or says the host has none or that QEMU could not open it. The definition cannot show whether QEMU turned virgl on; inside a Linux guest, the kernel log line `[drm] features: +virgl` does.
- **Network row.** The row names what each card is plugged into, read from the definition and the libvirt network: a NAT, isolated or routed network, a host bridge, macvtap on a host interface, or user-mode networking. What the guest can reach from there also depends on the host's firewall, so the row does not guess it.
- **3D on a virt-manager display.** The picture is rendered on the GPU and then copied to the viewer, which can tear. The own-window display avoids the copy.
- **System VMs.** A VM under the system connection runs as another user and cannot open a window in the desktop session, so its Display switch is fixed.
- **Sound card models.** Only the Intel HDA cards (`ich6`, `ich9`) take a codec, so only they have a Microphone choice; AC97, ES1370 and virtio sound always have an input, USB audio and SB16 never do. Changing the model keeps the input where the new card can have one and drops the card's PCI address, which libvirt assigns again. Sound card off removes the card.
- **Host sound.** A chosen sound system stays when the display changes, with its output, input and latency, except SPICE sound, which only exists with the SPICE display: switching to an own window replaces it with the desktop session's PipeWire or PulseAudio. PipeWire gets the session's runtime folder (`runtimeDir`). A system VM's QEMU runs as another user and reaches the desktop's PipeWire only if it is allowed to open its socket, which the row says. Changing the sound system drops the options that belong to the old one (device names, latency) and keeps the sample rate.
- **Plays to and Records from.** The lists come from `pactl` on the host, which answers for PipeWire (through pipewire-pulse) and PulseAudio; an output's monitor is not offered as an input.

## What each setting opens to the host

A row whose current value opens something to the host carries an icon; hovering it says what. ⚠ marks a channel that crosses by design or a large body of host code the guest drives; ⓘ marks a smaller exposure, or one the host's own firewall bounds. A closed value (card off, no microphone, 3D off, clipboard off, network isolated or unplugged) carries none. `convirt show VM` prints the same notes, marked `!` and `i`.

| Where | When | What it opens |
|---|---|---|
| Beside the VM | Session VM | ⚠ QEMU runs as the desktop user, so a guest escape reaches what that account can reach. A system VM's QEMU runs as a separate account. |
| 3D acceleration | On | ⚠ The guest's GL command streams are parsed by host code (virglrenderer) and passed to the host GPU driver. |
| Display | Own window | ⓘ QEMU joins the desktop session as a client; ⚠ on X11, where any client can read input to other windows and capture them. |
| Microphone | Input on, with PipeWire or PulseAudio | ⚠ The guest can record from the host input. With SPICE it records only what the viewer sends (ⓘ). |
| Host sound | PipeWire on a system VM | ⚠ The system's QEMU user is let into the session's PipeWire, whose session manager (WirePlumber) gives native clients every node, cameras and screen-share streams included. On a session VM, QEMU has the same access as the user's own apps (ⓘ). |
| Sound card | SB16, ES1370, AC97 | ⓘ Older emulated hardware: more legacy device code than Intel HDA or virtio. |
| Shared clipboard | On | ⚠ Synced both ways while a viewer is open; the same agent channel carries drag-and-drop file transfer. |
| Network | NAT or routed network | ⓘ The guest reaches the LAN through the host, and the host itself on the bridge address; the host firewall decides which host services answer. |
| Network | Isolated network | ⓘ Nothing leaves the host, but the guest still reaches the host itself. |
| Network | Host bridge, macvtap, or a bridged libvirt network | ⚠ The guest is a full peer on the LAN. |
| Network | User-mode | ⚠ Services the host binds only to localhost are reachable from the guest at its gateway address, which SLIRP maps to the host's loopback. |
| Also attached | Shared folders, host devices, USB redirection | ⚠ Host folders the guest can read and write; host hardware handed to the guest. |

What the notes cannot show is the host's own confinement of QEMU: SELinux or AppArmor labels and seccomp, applied by libvirt where the distribution enables them. For a VM that exists to contain untrusted software, the closed values throughout, on a system VM, keep the most between the guest and the host.

## Tests

```sh
python3 -m unittest discover -s tests
```

The tests cover the switch logic and the change and undo flow on sample definitions. They do not start a VM.

## License

MIT. See `LICENSE`.
