#!/usr/bin/env python3
"""
NetPulse minimal guest VM builder (cross-platform: Windows / Linux / macOS).

What it produces in ./out :
    Image              raw arm64 Linux kernel Image (extracted from Alpine linux-lts zboot)
    rootfs.cpio.gz     initramfs with busybox + network ops toolchain + selected kernel modules
    config-<kver>      kernel config used (for reference / later custom trimming)
    test_key(.pub)     throw-away SSH keypair baked into the guest (root login)
    vm-info.json       build manifest (kernel version, packages, modules, sizes)

Design notes:
    * No compilation needed: uses Alpine's prebuilt linux-lts kernel (7.x LTS) and
      musl aarch64 packages.  Everything is assembled in memory into a cpio archive,
      so it works on Windows without symlink privileges.
    * Kernel modules are decompressed (.ko.gz -> .ko) and a dependency-ordered
      preload list is written to /etc/modules.boot, plus filtered modules.dep /
      modules.alias so `modprobe` keeps working for hot-plugged USB NICs.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".cache"
OUT = ROOT / "out"

DEFAULT_MIRROR = os.environ.get("ALPINE_MIRROR", "https://mirrors.tuna.tsinghua.edu.cn/alpine")
RELEASE = os.environ.get("ALPINE_RELEASE", "latest-stable")
ARCH = "aarch64"

# Packages baked into the guest rootfs (dependencies are resolved automatically).
PACKAGES = [
    # base userland
    "musl",
    "busybox",
    "busybox-binsh",
    "busybox-extras",
    "kmod",
    # iproute2 suite: ip, ss, tc, bridge, nstat, rtacct, lnstat, genl ...
    "iproute2",
    # capture / L1-L2
    "tcpdump",
    "ethtool",
    "arp-scan",
    "lldpd",
    # reachability / path
    "iputils",          # ping, arping, tracepath, clockdiff
    "traceroute",
    "mtr",
    "nmap",
    # DNS / HTTP / TLS
    "bind-tools",       # dig, host, nslookup, delv
    "curl",
    "ca-certificates-bundle",
    "openssl",
    # throughput / raw tcp
    "iperf3",
    "netcat-openbsd",
    "socat",
    # DHCP / DNS server side
    "dhcpcd",
    "dnsmasq",
    # remote execution
    "dropbear",
    "dropbear-ssh",
    "dropbear-scp",
]

# Kernel modules to ship (transitive dependencies are pulled from modules.dep).
KERNEL_MODULES = [
    # virtio (qemu -M virt)
    "virtio_pci",
    "virtio_blk",
    "virtio_net",
    "virtio_console",
    "virtio-rng",
    # 9p host share
    "9pnet_virtio",
    "9pnet",
    "9p",
    "netfs",
    # filesystems (optional disk / ext4 later)
    "ext4",
    # USB host controller + USB NIC drivers
    "xhci-pci",
    "xhci-hcd",
    "usbcore",
    "usbnet",
    "r8152",
    "ax88179_178a",
    "asix",
    "cdc_ether",
    "cdc_ncm",
    "cdc_eem",
    "lan78xx",
    "smsc95xx",
    "rndis_host",
    "mcs7830",
    "plusb",
    "dm9601",
    "sr9700",
    "smsc75xx",
    # USB/IP (optional alternative passthrough path)
    "usbip-core",
    "vhci-hcd",
    "usbip-host",
    # networking extras
    "af_packet",
    "bridge",
    "8021q",
]

# Fixed password for the guest root account (used only for local/dev access).
ROOT_PASSWORD = "netpulse"
ROOT_SHADOW_HASH = "$6$netpulse$trkJdMVoa2OLQ8JKhS1IcshKcnWcHS2ii6mRtrm8B1w0g4a3FAKuAblxrJsH1qDldUDgTboPeubNZQXQ9xsKt1"

KERNEL_PACKAGE = "linux-lts"


# --------------------------------------------------------------------------- #
# tiny helpers
# --------------------------------------------------------------------------- #
@dataclass
class Node:
    kind: str                 # dir | file | sym | dev
    mode: int
    data: bytes | None = None
    link: str | None = None
    rdev: tuple[int, int] | None = None


@dataclass
class BuildResult:
    kver: str = ""
    packages: dict[str, str] = field(default_factory=dict)
    modules: list[str] = field(default_factory=list)
    missing_pkgs: list[str] = field(default_factory=list)
    files: int = 0
    rootfs_bytes: int = 0


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def fetch(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_name(dest.name + ".part")
    curl = shutil.which("curl")
    if curl:
        cmd = [curl, "-fsSL", "--retry", "3", "--connect-timeout", "20", "-o", str(tmp), url]
        r = subprocess.run(cmd)
        if r.returncode != 0:
            raise RuntimeError(f"download failed: {url}")
    else:
        import urllib.request
        urllib.request.urlretrieve(url, tmp)
    tmp.replace(dest)
    return dest


def load_index(repo: str) -> dict[str, dict[str, str]]:
    tgz = fetch(f"{DEFAULT_MIRROR}/{RELEASE}/{repo}/{ARCH}/APKINDEX.tar.gz",
                CACHE / f"APKINDEX-{repo}.tar.gz")
    with tarfile.open(tgz, "r:gz") as tf:
        raw = tf.extractfile("APKINDEX").read().decode("utf-8", "replace")
    pkgs: dict[str, dict[str, str]] = {}
    for blk in raw.strip().split("\n\n"):
        d: dict[str, str] = {}
        for line in blk.splitlines():
            if len(line) > 2 and line[1] == ":":
                d[line[0]] = line[2:]
        if "P" in d:
            pkgs[d["P"]] = d
    return pkgs


def strip_constraint(tok: str) -> str:
    return re.split(r"[=<>~]", tok, 1)[0]


# Dependencies that must never be pulled in (huge / host-only):
#   linux-firmware*  -> 800+ MB of firmware for GPUs/Wi-Fi, not needed by the USB NIC drivers
#   initramfs-generator -> only used by Alpine's own mkinitfs, we build our own initramfs
SKIP_PKGS = {"initramfs-generator", "mkinitfs"}
SKIP_PREFIXES = ("linux-firmware",)


def resolve_packages(index: dict[str, dict[str, str]], roots: list[str]):
    provides: dict[str, str] = {}
    for name, p in index.items():
        provides.setdefault(name, name)
        for tok in p.get("p", "").split():
            provides.setdefault(strip_constraint(tok), name)

    def skipped(name: str) -> bool:
        return name in SKIP_PKGS or name.startswith(SKIP_PREFIXES)

    selected: dict[str, dict[str, str]] = {}
    missing: list[str] = []
    queue = list(roots)
    while queue:
        tok = queue.pop(0)
        if not tok or tok.startswith("!"):
            continue
        key = strip_constraint(tok)
        name = provides.get(key) or provides.get(key.lstrip("/"))
        if not name:
            missing.append(tok)
            continue
        if skipped(name) or name in selected:
            continue
        p = index[name]
        selected[name] = p
        for dep in p.get("D", "").split():
            queue.append(dep)
    return selected, missing


def apk_url(repo: str, name: str, version: str) -> str:
    return f"{DEFAULT_MIRROR}/{RELEASE}/{repo}/{ARCH}/{name}-{version}.apk"


# --------------------------------------------------------------------------- #
# package extraction into an in-memory manifest
# --------------------------------------------------------------------------- #
def norm_name(name: str) -> str:
    n = name
    while n.startswith("./"):
        n = n[2:]
    n = n.lstrip("/")
    return n


def extract_apk(apk: Path, manifest: dict[str, Node], counters: dict[str, int]) -> None:
    with tarfile.open(apk, "r:gz") as tf:
        for m in tf.getmembers():
            n = norm_name(m.name)
            if not n or n in (".",) or n.startswith(".SIGN") or "/.SIGN" in n:
                continue
            if n == "dev" or n.startswith("dev/"):
                continue  # /dev is provided by devtmpfs + static nodes
            if m.isdir():
                old = manifest.get(n)
                mode = 0o040000 | (m.mode & 0o7777)
                if old is None or old.kind != "dir":
                    manifest[n] = Node("dir", mode)
                else:
                    old.mode = mode
            elif m.issym():
                manifest[n] = Node("sym", 0o120000 | 0o777, link=m.linkname)
                counters["sym"] += 1
            elif m.islnk():
                manifest[n] = Node("file", 0o100000 | (m.mode & 0o7777),
                                   data=None, link=norm_name(m.linkname))
            elif m.isfile():
                f = tf.extractfile(m)
                manifest[n] = Node("file", 0o100000 | (m.mode & 0o7777), data=f.read() if f else b"")
                counters["file"] += 1


def resolve_hardlinks(manifest: dict[str, Node]) -> None:
    for _ in range(4):
        pending = [p for p, n in manifest.items() if n.kind == "file" and n.data is None]
        if not pending:
            return
        for p in pending:
            n = manifest[p]
            tgt = manifest.get(n.link or "")
            if tgt is None:
                manifest[p] = Node("file", n.mode, data=b"")
            elif tgt.kind == "file" and tgt.data is not None:
                manifest[p] = Node("file", n.mode, data=tgt.data)
            elif tgt.kind == "sym":
                manifest[p] = Node("sym", 0o120000 | 0o777, link=tgt.link)


# --------------------------------------------------------------------------- #
# kernel + modules
# --------------------------------------------------------------------------- #
def extract_kernel_image(apk: Path, out_image: Path) -> str:
    """Pull boot/vmlinuz-lts out of the linux-lts apk and return the kernel release string."""
    with tarfile.open(apk, "r:gz") as tf:
        names = tf.getnames()
        vmlinuz = next(n for n in names if n.endswith("boot/vmlinuz-lts"))
        cfg_name = next(n for n in names if re.search(r"boot/config-", n))
        data = tf.extractfile(vmlinuz).read()
        cfg = tf.extractfile(cfg_name).read()
        kver = cfg_name.rsplit("config-", 1)[1]

    if data[:2] == b"MZ" and data[4:8] == b"zimg":
        # EFI zboot wrapper: payload_offset/payload_size at 8/12, compression tag at 24
        payload_offset, payload_size = struct.unpack_from("<II", data, 8)
        comp = data[24:28].split(b"\x00", 1)[0].decode("ascii", "replace")
        payload = data[payload_offset:payload_offset + payload_size]
        if comp == "gzip":
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            image = d.decompress(payload) + d.flush()
        else:
            raise RuntimeError(f"unsupported zboot compression: {comp!r}")
    elif data[:2] == b"\x1f\x8b":
        image = gzip.decompress(data)
    else:
        image = data

    if len(image) < 0x40 or image[0x38:0x3c] != b"ARMd":
        raise RuntimeError("extracted kernel is not an arm64 Image (bad magic)")
    out_image.write_bytes(image)
    (OUT / f"config-{kver}").write_bytes(cfg)
    return kver


def parse_modules_dep(apk: Path):
    with tarfile.open(apk, "r:gz") as tf:
        names = tf.getnames()
        dep_name = next(n for n in names if n.endswith("modules.dep"))
        alias_name = next(n for n in names if n.endswith("modules.alias"))
        builtin_name = next(n for n in names if n.endswith("modules.builtin"))
        dep_txt = tf.extractfile(dep_name).read().decode("utf-8", "replace")
        alias_txt = tf.extractfile(alias_name).read().decode("utf-8", "replace")
        builtin_txt = tf.extractfile(builtin_name).read().decode("utf-8", "replace")

    dep_map: dict[str, list[str]] = {}
    order: list[str] = []
    for line in dep_txt.splitlines():
        if ":" not in line:
            continue
        lhs, rhs = line.split(":", 1)
        lhs = lhs.strip()
        deps = [x for x in rhs.split() if x]
        dep_map[lhs] = deps
        order.append(lhs)
    return dep_map, order, alias_txt, builtin_txt


def add_kernel_modules(apk: Path, kver: str, manifest: dict[str, Node], requested: list[str]) -> list[str]:
    dep_map, order, alias_txt, builtin_txt = parse_modules_dep(apk)
    by_name: dict[str, str] = {}
    for path in dep_map:
        base = path.rsplit("/", 1)[-1]
        base = re.sub(r"\.ko(\.gz)?$", "", base)
        by_name[base] = path

    selected: list[str] = []
    seen: set[str] = set()
    stack = [n for n in requested]
    missing = []
    while stack:
        name = stack.pop()
        path = by_name.get(name)
        if not path:
            missing.append(name)
            continue
        if path in seen:
            continue
        seen.add(path)
        selected.append(path)
        for dep in dep_map.get(path, []):
            stack.append(dep.rsplit("/", 1)[-1].split(".ko")[0])

    if missing:
        log(f"warning: modules not found in {KERNEL_PACKAGE}: {', '.join(sorted(set(missing)))}")

    # topological preload order (dependencies first)
    preload: list[str] = []
    done: set[str] = set()

    def visit(p: str) -> None:
        if p in done or p not in seen:
            return
        done.add(p)
        for d in dep_map.get(p, []):
            visit(d)
        preload.append(p)

    for p in order:
        if p in seen:
            visit(p)

    # extract + decompress selected modules
    selected_set = set(selected)
    tar_prefix = f"lib/modules/{kver}/"
    with tarfile.open(apk, "r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile() or not m.name.startswith(tar_prefix):
                continue
            rel_in_mod = m.name[len(tar_prefix):]
            if rel_in_mod not in selected_set:
                continue
            raw = tf.extractfile(m).read()
            ko = gzip.decompress(raw) if m.name.endswith(".gz") else raw
            rel = rel_in_mod[:-3] if rel_in_mod.endswith(".gz") else rel_in_mod
            manifest[f"lib/modules/{kver}/{rel}"] = Node("file", 0o100644, data=ko)

    # modules.dep (rewritten to uncompressed paths, only shipped modules)
    dep_lines = []
    for path in selected:
        deps = [d for d in dep_map.get(path, []) if d in selected_set]
        lhs = path[:-3] if path.endswith(".gz") else path
        rhs = " ".join(d[:-3] if d.endswith(".gz") else d for d in deps)
        dep_lines.append(f"{lhs}: {rhs}".rstrip())
    manifest[f"lib/modules/{kver}/modules.dep"] = Node(
        "file", 0o100644, data=("\n".join(dep_lines) + "\n").encode())
    manifest[f"lib/modules/{kver}/modules.builtin"] = Node("file", 0o100644, data=builtin_txt.encode())

    shipped_names = {p.rsplit("/", 1)[-1].split(".ko")[0] for p in selected}
    alias_lines = [ln for ln in alias_txt.splitlines()
                   if len(ln.split()) >= 3 and ln.split()[2] in shipped_names]
    manifest[f"lib/modules/{kver}/modules.alias"] = Node(
        "file", 0o100644, data=("\n".join(alias_lines) + "\n").encode())

    # preload list: paths relative to /lib/modules/<kver>/ without .gz
    preload_rel = [(p[:-3] if p.endswith(".gz") else p) for p in preload]
    manifest["etc/modules.boot"] = Node("file", 0o100644, data=("\n".join(preload_rel) + "\n").encode())
    return sorted(shipped_names)


# --------------------------------------------------------------------------- #
# overlay + cpio
# --------------------------------------------------------------------------- #
def add_overlay(manifest: dict[str, Node], overlay: Path) -> None:
    for p in sorted(overlay.rglob("*")):
        rel = p.relative_to(overlay).as_posix()
        if p.is_dir():
            manifest[rel] = Node("dir", 0o040755)
        else:
            mode = 0o755 if (rel == "init" or rel.startswith("usr/local/bin/") or rel.endswith(".sh")) else 0o644
            manifest[rel] = Node("file", 0o100000 | mode, data=p.read_bytes())


def ensure_parents(manifest: dict[str, Node]) -> None:
    for p in list(manifest):
        parts = p.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            if d not in manifest:
                manifest[d] = Node("dir", 0o040755)


def write_cpio_gz(manifest: dict[str, Node], out_path: Path) -> int:
    ensure_parents(manifest)

    # static device nodes (devtmpfs is mounted by /init, these cover early boot)
    manifest["dev"] = Node("dir", 0o040755)
    manifest["dev/console"] = Node("dev", 0o020600, rdev=(5, 1))
    manifest["dev/null"] = Node("dev", 0o020666, rdev=(1, 3))
    manifest["dev/ttyAMA0"] = Node("dev", 0o020600, rdev=(204, 64))

    def key(p: str):
        return (p.count("/"), p)

    buf = io.BytesIO()
    ino = 1
    mtime = 0

    def pad4(n: int) -> bytes:
        return b"\x00" * ((4 - (n % 4)) % 4)

    for path in sorted(manifest, key=key):
        node = manifest[path]
        name = path.encode("utf-8")
        if node.kind == "dir":
            mode, data, nlink, rdev = node.mode, b"", 2, (0, 0)
        elif node.kind == "sym":
            mode, data, nlink, rdev = node.mode, (node.link or "").encode("utf-8"), 1, (0, 0)
        elif node.kind == "dev":
            mode, data, nlink, rdev = node.mode, b"", 1, node.rdev or (0, 0)
        else:
            mode, data, nlink, rdev = node.mode, (node.data or b""), 1, (0, 0)

        fields = [
            ino, mode, 0, 0, nlink, mtime, len(data),
            0, 0, rdev[0], rdev[1], len(name) + 1, 0,
        ]
        hdr = b"070701" + b"".join(f"{v:08x}".encode() for v in fields)
        assert len(hdr) == 110
        buf.write(hdr)
        buf.write(name + b"\x00")
        buf.write(pad4(110 + len(name) + 1))
        buf.write(data)
        buf.write(pad4(len(data)))
        ino += 1

    # trailer
    trailer = b"TRAILER!!!"
    fields = [0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(trailer) + 1, 0]
    buf.write(b"070701" + b"".join(f"{v:08x}".encode() for v in fields))
    buf.write(trailer + b"\x00")
    buf.write(pad4(110 + len(trailer) + 1))

    raw = buf.getvalue()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(filename=str(out_path), mode="wb", fileobj=open(out_path, "wb"),
                       compresslevel=9, mtime=0) as gz:
        gz.write(raw)
    return len(raw)


# --------------------------------------------------------------------------- #
# ssh key + main
# --------------------------------------------------------------------------- #
def ensure_test_key() -> str | None:
    priv = OUT / "test_key"
    pub = OUT / "test_key.pub"
    if priv.exists() and pub.exists():
        return pub.read_text().strip()
    candidates = [shutil.which("ssh-keygen"),
                  r"C:\Windows\System32\OpenSSH\ssh-keygen.exe",
                  "/usr/bin/ssh-keygen"]
    for exe in candidates:
        if exe and Path(exe).exists():
            r = subprocess.run([exe, "-t", "ed25519", "-N", "", "-q", "-f", str(priv),
                                "-C", "netpulse-vm"], capture_output=True)
            if r.returncode == 0 and pub.exists():
                return pub.read_text().strip()
    log("warning: ssh-keygen unavailable; guest will only accept password login")
    return None


def main() -> int:
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-lldpd", action="store_true", help="drop lldpd from the package set")
    ap.add_argument("--kernel-image", help="use a prebuilt raw arm64 Image instead of Alpine's linux-lts")
    ap.add_argument("--kver", default="", help="kernel release string (required with --kernel-image)")
    ap.add_argument("--out", default=str(OUT), help="output directory (default: ./out)")
    args = ap.parse_args()

    OUT = Path(args.out).resolve()
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)

    log(f"mirror: {DEFAULT_MIRROR}/{RELEASE}")
    main_index = load_index("main")
    community_index = load_index("community")
    index = {**main_index, **community_index}
    log(f"index: {len(main_index)} main + {len(community_index)} community packages")

    wanted = [p for p in PACKAGES if not (args.skip_lldpd and p == "lldpd")]
    roots = list(wanted)
    custom_kernel = bool(args.kernel_image)
    if not custom_kernel:
        roots.append(KERNEL_PACKAGE)
    selected, missing = resolve_packages(index, roots)
    if missing:
        log(f"warning: unresolved dependencies: {sorted(set(missing))}")

    manifest: dict[str, Node] = {}
    counters = {"file": 0, "sym": 0}
    pkg_versions: dict[str, str] = {}
    total_dl = 0

    # --- download & extract packages -------------------------------------- #
    for name in sorted(selected):
        p = selected[name]
        version = p["V"]
        repo = "community" if name in community_index and name not in main_index else "main"
        if name == KERNEL_PACKAGE:
            continue
        dest = CACHE / "apk" / f"{name}-{version}.apk"
        fetch(apk_url(repo, name, version), dest)
        total_dl += dest.stat().st_size
        pkg_versions[name] = version
        extract_apk(dest, manifest, counters)
    resolve_hardlinks(manifest)
    log(f"extracted {len(pkg_versions)} packages ({total_dl / 1048576:.1f} MB downloaded), "
        f"{counters['file']} files, {counters['sym']} symlinks")

    # --- kernel + modules -------------------------------------------------- #
    shipped_modules: list[str] = []
    if custom_kernel:
        src_img = Path(args.kernel_image)
        if not src_img.exists():
            raise SystemExit(f"kernel image not found: {src_img}")
        img = src_img.read_bytes()
        if len(img) < 0x40 or img[0x38:0x3c] != b"ARMd":
            raise SystemExit(f"not an arm64 Image: {src_img}")
        (OUT / "Image").write_bytes(img)
        kver = args.kver or "custom"
        kpkg = {"V": "custom"}
        log(f"custom kernel: {src_img} ({len(img) / 1048576:.1f} MB), release {kver}")
        log("no kernel modules shipped (drivers are expected to be built into the Image)")
    else:
        kpkg = selected[KERNEL_PACKAGE]
        kapk = CACHE / "apk" / f"{KERNEL_PACKAGE}-{kpkg['V']}.apk"
        fetch(apk_url("main", KERNEL_PACKAGE, kpkg["V"]), kapk)
        log(f"kernel package: {KERNEL_PACKAGE}-{kpkg['V']}")
        kver = extract_kernel_image(kapk, OUT / "Image")
        log(f"kernel release: {kver}, Image: {(OUT / 'Image').stat().st_size / 1048576:.1f} MB")
        shipped_modules = add_kernel_modules(kapk, kver, manifest, KERNEL_MODULES)
        log(f"kernel modules shipped: {len(shipped_modules)}")

    # --- rootfs overlay ---------------------------------------------------- #
    pubkey = ensure_test_key()
    overlay = ROOT / "rootfs"
    add_overlay(manifest, overlay)
    if pubkey:
        manifest["root/.ssh"] = Node("dir", 0o040700)
        manifest["root/.ssh/authorized_keys"] = Node(
            "file", 0o100600, data=(pubkey + "\n").encode())
    manifest["etc/shadow"] = Node(
        "file", 0o100600,
        data=(f"root:{ROOT_SHADOW_HASH}:20000:0:99999:7:::\n"
              f"nobody:!::0:::::\n").encode())
    manifest["etc/hostname"] = Node("file", 0o100644, data=b"netpulse\n")

    # --- cpio -------------------------------------------------------------- #
    raw_size = write_cpio_gz(manifest, OUT / "rootfs.cpio.gz")
    gz_size = (OUT / "rootfs.cpio.gz").stat().st_size
    log(f"rootfs: {len(manifest)} entries, cpio {raw_size / 1048576:.1f} MB -> gz {gz_size / 1048576:.1f} MB")

    info = {
        "builtAt": None,
        "alpineRelease": RELEASE,
        "mirror": DEFAULT_MIRROR,
        "kernel": {"package": KERNEL_PACKAGE, "version": kpkg["V"], "release": kver},
        "rootfs": {"entries": len(manifest), "cpioBytes": raw_size, "gzBytes": gz_size},
        "packages": pkg_versions,
        "kernelModules": shipped_modules,
        "ssh": {"user": "root", "password": ROOT_PASSWORD,
                "key": "out/test_key" if pubkey else None},
    }
    (OUT / "vm-info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    log(f"done -> {OUT / 'Image'}, {OUT / 'rootfs.cpio.gz'}, {OUT / 'vm-info.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
