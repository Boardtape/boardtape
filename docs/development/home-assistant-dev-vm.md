# A Home Assistant development VM

Boardtape's Home Assistant app, and its Music Assistant support, are tested against a disposable Home Assistant OS virtual machine: the *dev VM*. This guide sets one up on a Linux host with KVM and libvirt, takes snapshots you can return to, and fills it with synthetic test media. Spikes [#19](https://github.com/Boardtape/boardtape/issues/19) (serving inside Home Assistant) and [#14](https://github.com/Boardtape/boardtape/issues/14) (Music Assistant scoped rescan and chapters) use it, as will work on the app itself.

It was written and checked on 2026-12-16 with Home Assistant OS 18.4, Home Assistant Core 2026.12.2, the stable Music Assistant app, and a Linux Mint 22.3 host on amd64. Screens and folder names change between Home Assistant releases; where yours differ, prefer what your instance shows, and correct this guide in a pull request.

## Ground rules

- **Never use a Home Assistant instance you depend on.** The dev VM runs unreleased apps and hands out admin tokens to test code. It is not your home's instance, does not share its network, and is never restored from its backups. A host that already runs a home instance can run the dev VM beside it, as this guide does.
- **Keep it off your home network.** On the same network, Home Assistant's discovery finds your other instance and your devices, both instances answer to `homeassistant.local`, and Music Assistant can find your speakers. The dev VM gets a private libvirt network of its own instead.
- **Synthetic media only.** As in the tests, no real artists, recordings or video IDs: the library is generated tones with made-up names.
- **Its own password.** Don't reuse the password of any other Home Assistant instance. Create admin tokens on the dev VM only.

## What you need

- A Linux host (amd64) with KVM, libvirt, `virt-install` and `qemu-img`, which you can reach over SSH. On Debian, Ubuntu and Linux Mint they come from the `qemu-system-x86`, `libvirt-daemon-system`, `virtinst` and `qemu-utils` packages.
- The OVMF UEFI firmware (`ovmf` package), in `/usr/share/OVMF/`.
- Free on the host: 2 CPUs, 4 GB of memory and about 40 GB of disk (a 32 GB virtual disk, which grows as it is used, plus its snapshots).

This guide doesn't cover macOS, Windows or arm64 hosts. arm64 coverage comes from beta testers.

Commands below run on the host unless a step says otherwise. Replace `<user>@<host>` with your login on the host. The network range `192.168.150.0/24`, the dev VM's address `192.168.150.10` and its MAC address `52:54:00:de:00:01` are example values; change all of them together if the range is in use where you are.

## 1. Check the host

These commands only read.

```bash
which virsh virt-install qemu-img qemu-system-x86_64
systemctl is-active libvirtd
sudo virsh list --all
sudo virsh net-list --all
ls /usr/share/OVMF/
nproc; free -h; df -h /var/lib/libvirt/images
```

`virsh list` shows the VMs already defined. Note their names, so that you never type one of them in a later command. `virsh net-list` shows the existing networks: `default` is libvirt's shared NAT network, which other VMs may be using, so the dev VM doesn't join it.

## 2. Create a private network

This adds a NAT network called `ha-dev`. The dev VM reaches the internet through the host (it needs to, to download apps and updates); nothing on your LAN can reach it. The `<host>` entry pins the dev VM's address to its MAC address.

```bash
cat > ~/ha-dev-net.xml <<'EOF'
<network>
  <name>ha-dev</name>
  <forward mode='nat'/>
  <bridge name='virbr-hadev' stp='on' delay='0'/>
  <ip address='192.168.150.1' netmask='255.255.255.0'>
    <dhcp>
      <range start='192.168.150.100' end='192.168.150.200'/>
      <host mac='52:54:00:de:00:01' name='ha-dev' ip='192.168.150.10'/>
    </dhcp>
  </ip>
</network>
EOF
sudo virsh net-define ~/ha-dev-net.xml
sudo virsh net-autostart ha-dev
sudo virsh net-start ha-dev
sudo virsh net-list --all
```

`ha-dev` should be listed as active, beside any networks that were already there.

## 3. Download Home Assistant OS

Use the **KVM (.qcow2)** image linked from [home-assistant.io's Linux installation page](https://www.home-assistant.io/installation/linux). It is the `haos_ova-<version>.qcow2.xz` file of a [Home Assistant OS release](https://github.com/home-assistant/operating-system/releases). The image called *generic x86-64* is for installing on a physical PC, not for a VM.

Take the version from home-assistant.io's link, not just the newest GitHub release: a release can be for some boards only. In December 2026 the page linked 18.4, while 18.5 was a Raspberry Pi-only release.

```bash
cd /var/lib/libvirt/images
sudo wget https://github.com/home-assistant/operating-system/releases/download/18.4/haos_ova-18.4.qcow2.xz
sudo unxz haos_ova-18.4.qcow2.xz
sudo mv haos_ova-18.4.qcow2 ha-dev.qcow2
sudo qemu-img info ha-dev.qcow2
```

`qemu-img info` should show `virtual size: 32 GiB` and `corrupt: false`. If the virtual size is smaller, grow it with `sudo qemu-img resize ha-dev.qcow2 32G` before the first start.

## 4. Create the VM

```bash
sudo virt-install \
  --name ha-dev \
  --description "Disposable Home Assistant OS for Boardtape testing. Not a home instance." \
  --os-variant generic \
  --memory 4096 \
  --vcpus 2 \
  --cpu host-passthrough \
  --boot loader=/usr/share/OVMF/OVMF_CODE_4M.fd,loader.readonly=yes,loader.type=pflash,nvram.template=/usr/share/OVMF/OVMF_VARS_4M.fd \
  --disk /var/lib/libvirt/images/ha-dev.qcow2,bus=scsi \
  --controller type=scsi,model=virtio-scsi \
  --network network=ha-dev,model=virtio,mac=52:54:00:de:00:01 \
  --channel unix,target.type=virtio,target.name=org.qemu.guest_agent.0 \
  --graphics none \
  --import \
  --noautoconsole
```

- The firmware is the OVMF build **without** Secure Boot: Home Assistant OS does not boot with it. Check the file names in `/usr/share/OVMF/` on your host; some distributions call it `OVMF_CODE.fd`.
- The disk is on a virtio-SCSI controller and the guest agent channel lets the host shut the VM down cleanly, both as home-assistant.io recommends.
- `--network` puts the VM on `ha-dev` with the MAC address the network expects.
- The VM doesn't start with the host. Start it with `sudo virsh start ha-dev` when you need it.
- The warning `Using --osinfo generic, VM performance may suffer` is expected: libvirt has no profile for Home Assistant OS.

Wait two minutes, then check:

```bash
sudo virsh list --all
sudo virsh net-dhcp-leases ha-dev
```

`ha-dev` should be running, with the address `192.168.150.10`.

## 5. Open it in a browser

Only the host can reach the `ha-dev` network. From your own computer, open an SSH tunnel through the host, and leave it running:

```bash
ssh -N -L 8124:192.168.150.10:80 <user>@<host>
```

Then browse to <http://127.0.0.1:8124>. Port 8124 keeps it apart from any instance you use on 8123.

**The tunnel goes to port 80, not 8123.** On the install this guide was checked with, `ha core info` reported `port: 80`. Core served the interface on port 80, and port 8123 answered every path with a `307` redirect to the host's bare address, without a port. Through a tunnel, that redirect sends the browser to port 80 on your own computer, where nothing answers. If your dev VM serves on 8123 instead, tunnel to `:8123`. To see which port it uses, run `curl -sS -i http://192.168.150.10:8123/ | head -5` on the host.

On the first start, Home Assistant downloads Core, which can take 10 to 20 minutes. While you wait, the observer at `http://192.168.150.10:4357` (from the host) reports whether the Supervisor is connected and healthy.

## 6. Onboard

1. Choose **Create my smart home**. Never restore a backup of another instance.
2. Name it something that marks it as the dev instance, such as **HA Dev**, so its browser tabs can't be mistaken for your home's.
3. Create the owner account with a password you use nowhere else.
4. Location, time zone and units can be anything.
5. Turn analytics and diagnostics off.
6. Skip any discovered devices. There should be none on the private network.
7. Don't sign in to Home Assistant Cloud.

In **Settings → About**, check that Core is at or above the version that any current security notice on home-assistant.io asks for, and update it before the first snapshot if not.

## 7. Snapshots

Snapshots are kept inside the disk file with `qemu-img`, together with a copy of the VM's UEFI variables file. This guide doesn't use libvirt's own `virsh snapshot-*` commands, because some libvirt versions refuse internal snapshots of a UEFI VM.

**Rule:** take and restore snapshots only while the dev VM is shut off. Running `qemu-img snapshot` on a disk that a running VM is using can corrupt it.

Find the UEFI variables file once:

```bash
sudo virsh dumpxml ha-dev | grep nvram
```

The commands below assume it is `/var/lib/libvirt/qemu/nvram/ha-dev_VARS.fd`.

### Take a snapshot

To take one called `<tag>`, for example `clean`:

```bash
sudo virsh shutdown ha-dev
sudo virsh domstate ha-dev    # repeat until it says "shut off"
sudo qemu-img snapshot -c <tag> /var/lib/libvirt/images/ha-dev.qcow2
sudo cp /var/lib/libvirt/qemu/nvram/ha-dev_VARS.fd /var/lib/libvirt/qemu/nvram/ha-dev_VARS.<tag>.fd
sudo qemu-img snapshot -l /var/lib/libvirt/images/ha-dev.qcow2
sudo virsh start ha-dev
```

Take **`clean`** now, straight after onboarding. Later, step 10 takes **`ready`**, with the apps and test media installed.

### Restore a snapshot

```bash
sudo virsh shutdown ha-dev
sudo virsh domstate ha-dev    # repeat until it says "shut off"
sudo qemu-img snapshot -a <tag> /var/lib/libvirt/images/ha-dev.qcow2
sudo cp /var/lib/libvirt/qemu/nvram/ha-dev_VARS.<tag>.fd /var/lib/libvirt/qemu/nvram/ha-dev_VARS.fd
sudo virsh start ha-dev
```

If the VM is still running two minutes after `shutdown`, turn it off with `sudo virsh destroy ha-dev`. Despite the name, `destroy` only cuts the VM's power; it deletes nothing. Check the name each time: these commands affect only the VM you name, so never type the name of your home instance.

To delete a snapshot you no longer need, run `sudo qemu-img snapshot -d <tag> /var/lib/libvirt/images/ha-dev.qcow2` (with the VM shut off), and delete its `ha-dev_VARS.<tag>.fd` copy.

## 8. Install the Terminal & SSH app

The official **Terminal & SSH** app gives you a shell in the browser, through Ingress. It needs no extra network access, and it can see the folders this guide uses.

1. Go to **Settings → Apps → Install app**, open **Terminal & SSH** (by Home Assistant, not the community "Advanced SSH & Web Terminal"), and install it.
2. Turn on **Show in sidebar**, start the app, and open **Terminal** from the sidebar.

In the Terminal & SSH app on this install:

- the shared media folder is `/media`;
- the local apps folder, where an unreleased app is placed to install it, is **`/local_apps`**. Older releases and many guides call it `/addons`;
- app configuration folders are in `/app_configs`.

Your own computer can't reach the `ha-dev` network directly. To copy files in, either use the browser terminal, or set an authorised key and port in the app's configuration and copy through the host with `scp -J <user>@<host> <file> root@192.168.150.10:/local_apps/`.

Home Assistant no longer has the Advanced mode switch in the user profile. Guides that say to turn it on to see this app are out of date.

## 9. Generate the synthetic test media

In the Terminal & SSH app, install FFmpeg. This installs it inside the app's container only, and it is gone after the app restarts; the files it creates in `/media` stay.

```
apk add ffmpeg
```

Then write the generator and run it:

```
cat > /tmp/make-test-media.sh <<'EOF'
#!/bin/sh
# Synthetic test media for the dev VM: generated sine tones, made-up names.
set -e
BASE=/media/boardtape-test

tone() { # file seconds frequency artist album title track
  ffmpeg -hide_banner -loglevel error -y \
    -f lavfi -i "sine=frequency=$3:duration=$2" \
    -metadata artist="$4" -metadata album_artist="$4" \
    -metadata album="$5" -metadata title="$6" \
    -metadata track="$7" -metadata date=2026 \
    "$1"
}

chaptered_set() { # file album
  printf '%s\n' ';FFMETADATA1' \
    'artist=Test Artist Gamma' 'album_artist=Test Artist Gamma' \
    "album=$2" "title=$2" 'date=2026' 'track=1/1' \
    '[CHAPTER]' 'TIMEBASE=1/1000' 'START=0' 'END=120000' 'title=Opening Tone' \
    '[CHAPTER]' 'TIMEBASE=1/1000' 'START=120000' 'END=240000' 'title=Middle Tone' \
    '[CHAPTER]' 'TIMEBASE=1/1000' 'START=240000' 'END=360000' 'title=Closing Tone' \
    > /tmp/chapters.txt
  ffmpeg -hide_banner -loglevel error -y \
    -f lavfi -i "sine=frequency=330:duration=120" \
    -f lavfi -i "sine=frequency=440:duration=120" \
    -f lavfi -i "sine=frequency=550:duration=120" \
    -i /tmp/chapters.txt \
    -filter_complex "[0:a][1:a][2:a]concat=n=3:v=0:a=1[out]" \
    -map "[out]" -map_metadata 3 -map_chapters 3 \
    "$1"
}

A="$BASE/Test Artist Alpha/Synthetic Album 001"
mkdir -p "$A"
tone "$A/01 First Tone.mp3"  60 220 "Test Artist Alpha" "Synthetic Album 001" "First Tone"  1/3
tone "$A/02 Second Tone.mp3" 60 330 "Test Artist Alpha" "Synthetic Album 001" "Second Tone" 2/3
tone "$A/03 Third Tone.mp3"  60 440 "Test Artist Alpha" "Synthetic Album 001" "Third Tone"  3/3

B="$BASE/Test Artist Beta/Synthetic Album 002"
mkdir -p "$B"
tone "$B/01 Low Tone.flac"  90 110 "Test Artist Beta" "Synthetic Album 002" "Low Tone"  1/2
tone "$B/02 High Tone.flac" 90 880 "Test Artist Beta" "Synthetic Album 002" "High Tone" 2/2

C="$BASE/Test Artist Gamma"
mkdir -p "$C/Synthetic Live Set 003" "$C/Synthetic Live Set 004"
chaptered_set "$C/Synthetic Live Set 003/Synthetic Live Set 003.m4a" "Synthetic Live Set 003"
chaptered_set "$C/Synthetic Live Set 004/Synthetic Live Set 004.mp3" "Synthetic Live Set 004"

echo "Done."
EOF
sh /tmp/make-test-media.sh
```

It prints `Done.` and creates seven files under `/media/boardtape-test`:

| Artist | Album | Files |
|---|---|---|
| Test Artist Alpha | Synthetic Album 001 | 3 MP3 files, 1 minute each |
| Test Artist Beta | Synthetic Album 002 | 2 FLAC files, 90 seconds each |
| Test Artist Gamma | Synthetic Live Set 003 | 1 M4A file, 6 minutes, 3 chapters |
| Test Artist Gamma | Synthetic Live Set 004 | 1 MP3 file, 6 minutes, 3 chapters |

Check the files and the chapters:

```
find /media/boardtape-test -type f
ffprobe -v error -show_chapters -of compact "/media/boardtape-test/Test Artist Gamma/Synthetic Live Set 003/Synthetic Live Set 003.m4a"
```

`ffprobe` should list three chapters: 0 to 120 s, 120 to 240 s and 240 to 360 s.

## 10. Install Music Assistant

1. In **Settings → Apps → Install app**, open **Music Assistant** (not a beta or development version), install it, turn on **Show in sidebar**, and start it.
2. Open it from the sidebar and accept the defaults of its first start.
3. In Music Assistant's settings, open **Music**, choose **Add a music source**, search for **Local files** and add it. Choose **Music** as what to add, open the folder `/media/boardtape-test`, and choose **Finish**. In Music Assistant 2.10, add a **Filesystem (local disk)** music provider instead, and type that path.

The library should show three artists and four albums. On the versions this guide was checked with, each chaptered set appeared as a single 6-minute track on an album of type "Live", with no chapters on the album page. Spike #14 looks at chapters further.

Then take the **`ready`** snapshot (step 7). Restore `ready` between test runs, and `clean` when you need an instance without the apps.

## Removing the dev VM

This deletes the dev VM, its disk with all its snapshots, and its network. It doesn't touch other VMs, but check every name before you press Enter.

```bash
sudo virsh destroy ha-dev                 # only if it is running
sudo virsh undefine ha-dev --nvram
sudo rm /var/lib/libvirt/images/ha-dev.qcow2
sudo rm /var/lib/libvirt/qemu/nvram/ha-dev_VARS.*.fd
sudo virsh net-destroy ha-dev
sudo virsh net-undefine ha-dev
```

## Troubleshooting

- **The browser shows nothing through the tunnel, but `curl` on the host gets a `307`.** Home Assistant is serving on port 80 and redirecting from 8123. Tunnel to `:80`, as in step 5.
- **The VM's console.** `sudo virsh console ha-dev` connects to its text console; press Enter for a login prompt. Log in as `root` (no password on the console) to reach the Home Assistant command line, where `ha core info` and `ha supervisor info` show versions and state. Leave with Ctrl+].
- **`ls /addons` fails in the Terminal & SSH app.** The folder is `/local_apps` (step 8).
