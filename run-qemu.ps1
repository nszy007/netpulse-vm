# Launch the NetPulse minimal guest VM on Windows (QEMU TCG, headless, SSH forwarded).
# Usage: .\run-qemu.ps1 [-SshPort 2222] [-Cpus 2] [-Mem 512] [-Share DIR] [-NoUsb] [-SelfTest]
param(
    [int]$SshPort = 2222,
    [int]$Cpus = 2,
    [int]$Mem = 512,
    [string]$Share = "",
    [switch]$NoUsb,
    [switch]$SelfTest
)

$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Dist = if ($env:VM_DIST) { $env:VM_DIST } else { $Here }

$Qemu = $env:QEMU
if (-not $Qemu) {
    $cmd = Get-Command "qemu-system-aarch64.exe" -ErrorAction SilentlyContinue
    if ($cmd) { $Qemu = $cmd.Source }
    elseif (Test-Path "C:\msys64\ucrt64\bin\qemu-system-aarch64.exe") { $Qemu = "C:\msys64\ucrt64\bin\qemu-system-aarch64.exe" }
    else { throw "qemu-system-aarch64.exe not found (set `$env:QEMU or install QEMU)" }
}

$append = "console=ttyAMA0 loglevel=4 net.ifnames=0 rdinit=/init"
if ($SelfTest) { $append += " np.selftest=1" }

$argsList = @(
    "-M", "virt", "-cpu", "max,sve=off", "-smp", "$Cpus", "-m", "$Mem", "-no-reboot",
    "-kernel", (Join-Path $Dist "Image"),
    "-initrd", (Join-Path $Dist "rootfs.cpio.gz"),
    "-append", $append,
    "-netdev", "user,id=net0,hostfwd=tcp:127.0.0.1:$SshPort-:22",
    "-device", "virtio-net-pci,netdev=net0,romfile=",
    "-device", "virtio-rng-pci",
    "-qmp", "unix:$(Join-Path $Dist 'qmp.sock'),server=on,wait=off"
)
if (-not $NoUsb) { $argsList += @("-device", "qemu-xhci,id=usbhc0,p2=8,p3=8") }
if ($Share) {
    $argsList += @("-fsdev", "local,id=fsdev0,security_model=none,path=$Share",
                   "-device", "virtio-9p-pci,fsdev=fsdev0,mount_tag=hostshare")
}

Write-Host "SSH: ssh -p $SshPort root@127.0.0.1   (password: netpulse)"
& $Qemu @argsList -nographic
