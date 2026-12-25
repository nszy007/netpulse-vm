// np-phy — NetPulse guest-side USB NIC PHY probe (static helper running inside the QEMU guest).
//
// Uses usbfs control transfers via /dev/bus/usb (guest root), so it needs no libusb and no
// host Android USB APIs.  The App calls it over guest SSH after unbinding the guest NIC driver
// (to avoid concurrent register access) and rebinds the driver afterwards.
//
// Commands:
//   np-phy asix-info   -> "BMSR=%04X PHYID1=%04X PHYID2=%04X"
//   np-phy asix-vct    -> "VCT_DONE=1" + 4x "VCT_PAIR <idx> <regHex>"   (Marvell 88E151x VCT)
//   np-phy rtl-info    -> "STATUS=%04X"
//
// Build: aarch64-linux-gnu-gcc -static -O2 -Wall -o np-phy np-phy.c
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/usbdevice_fs.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

static int open_usb(unsigned vid, unsigned pid, int any_pid) {
    DIR *d = opendir("/sys/bus/usb/devices");
    if (!d) return -1;
    struct dirent *de;
    int fd = -1;
    while ((de = readdir(d))) {
        if (de->d_name[0] == '.') continue;
        char path[512], buf[64];
        int f, n;
        snprintf(path, sizeof path, "/sys/bus/usb/devices/%s/idVendor", de->d_name);
        f = open(path, O_RDONLY);
        if (f < 0) continue;
        n = (int)read(f, buf, sizeof(buf) - 1);
        close(f);
        if (n <= 0) continue;
        buf[n] = 0;
        if ((unsigned)strtoul(buf, NULL, 16) != vid) continue;

        if (!any_pid) {
            snprintf(path, sizeof path, "/sys/bus/usb/devices/%s/idProduct", de->d_name);
            f = open(path, O_RDONLY);
            if (f < 0) continue;
            n = (int)read(f, buf, sizeof(buf) - 1);
            close(f);
            if (n <= 0) continue;
            buf[n] = 0;
            if ((unsigned)strtoul(buf, NULL, 16) != pid) continue;
        }

        unsigned bus = 0, dev = 0;
        snprintf(path, sizeof path, "/sys/bus/usb/devices/%s/busnum", de->d_name);
        f = open(path, O_RDONLY);
        if (f >= 0) {
            n = (int)read(f, buf, sizeof(buf) - 1);
            close(f);
            if (n > 0) { buf[n] = 0; bus = (unsigned)strtoul(buf, NULL, 10); }
        }
        snprintf(path, sizeof path, "/sys/bus/usb/devices/%s/devnum", de->d_name);
        f = open(path, O_RDONLY);
        if (f >= 0) {
            n = (int)read(f, buf, sizeof(buf) - 1);
            close(f);
            if (n > 0) { buf[n] = 0; dev = (unsigned)strtoul(buf, NULL, 10); }
        }
        if (!bus || !dev) continue;

        char devpath[96];
        snprintf(devpath, sizeof devpath, "/dev/bus/usb/%03u/%03u", bus, dev);
        fd = open(devpath, O_RDWR);
        if (fd >= 0) break;
    }
    closedir(d);
    return fd;
}

static int ctrl(int fd, uint8_t rt, uint8_t req, uint16_t val, uint16_t idx,
                void *data, uint16_t len, unsigned timeout) {
    struct usbdevfs_ctrltransfer c;
    memset(&c, 0, sizeof c);
    c.bRequestType = rt;
    c.bRequest = req;
    c.wValue = val;
    c.wIndex = idx;
    c.wLength = len;
    c.timeout = timeout;
    c.data = data;
    return ioctl(fd, USBDEVFS_CONTROL, &c);
}

/* ASIX AX88179/A/B vendor PHY register access (bmRequest 0x02, wValue 0x0003 = PHY addr 3). */
static int asix_r16(int fd, uint16_t reg, uint16_t *out) {
    uint16_t v = 0;
    int r = ctrl(fd, 0xC0, 0x02, 0x0003, reg, &v, 2, 600);
    if (r != 2) return -1;
    *out = v;
    return 0;
}

static int asix_w16(int fd, uint16_t reg, uint16_t v) {
    int r = ctrl(fd, 0x40, 0x02, 0x0003, reg, &v, 2, 600);
    return r == 2 ? 0 : -1;
}

static int rtl_r16(int fd, uint16_t *out) {
    uint16_t v = 0;
    int r = ctrl(fd, 0xC0, 0x05, 0x6C00, 0x0100, &v, 2, 600);
    if (r < 1) return -1;
    *out = v;
    return 0;
}

static int cmd_asix_info(int fd) {
    uint16_t bmsr = 0, id1 = 0, id2 = 0;
    if (asix_r16(fd, 0x01, &bmsr) < 0 || asix_r16(fd, 0x02, &id1) < 0 ||
        asix_r16(fd, 0x03, &id2) < 0) {
        fprintf(stderr, "ERR=asix-info-read-failed errno=%d\n", errno);
        return 1;
    }
    printf("BMSR=%04X PHYID1=%04X PHYID2=%04X\n",
           (unsigned)bmsr, (unsigned)id1, (unsigned)id2);
    return 0;
}

static int cmd_asix_vct(int fd) {
    uint16_t orig_page = 0, v = 0;
    if (asix_r16(fd, 0x16, &orig_page) < 0) orig_page = 0;
    if (asix_w16(fd, 0x16, 7) < 0 || asix_w16(fd, 0x15, 0x8000) < 0) {
        fprintf(stderr, "ERR=vct-start-failed errno=%d\n", errno);
        return 1;
    }
    int done = 0;
    for (int i = 0; i < 15; i++) {
        usleep(100 * 1000);
        if (asix_r16(fd, 0x15, &v) < 0) break;
        if ((v & 0x8000) == 0) { done = 1; break; }
    }
    if (done) {
        for (int i = 0; i < 4; i++) {
            uint16_t pair = 0;
            if (asix_r16(fd, (uint16_t)(0x10 + i), &pair) == 0)
                printf("VCT_PAIR %d %04X\n", i, (unsigned)pair);
        }
    }
    asix_w16(fd, 0x16, orig_page);
    printf("VCT_DONE=%d\n", done);
    return done ? 0 : 1;
}

static int cmd_rtl_info(int fd) {
    uint16_t st = 0;
    if (rtl_r16(fd, &st) < 0) {
        fprintf(stderr, "ERR=rtl-info-read-failed errno=%d\n", errno);
        return 1;
    }
    printf("STATUS=%04X\n", (unsigned)st);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: np-phy asix-info|asix-vct|rtl-info\n");
        return 2;
    }
    const char *cmd = argv[1];
    int is_asix = strncmp(cmd, "asix", 4) == 0;
    int fd = is_asix ? open_usb(0x0b95, 0x1790, 0) : open_usb(0x0bda, 0, 1);
    if (fd < 0) {
        fprintf(stderr, "ERR=device-open-failed errno=%d\n", errno);
        return 1;
    }
    int rc;
    if (strcmp(cmd, "asix-info") == 0) rc = cmd_asix_info(fd);
    else if (strcmp(cmd, "asix-vct") == 0) rc = cmd_asix_vct(fd);
    else if (strcmp(cmd, "rtl-info") == 0) rc = cmd_rtl_info(fd);
    else {
        fprintf(stderr, "ERR=unknown-cmd\n");
        rc = 2;
    }
    close(fd);
    return rc;
}
