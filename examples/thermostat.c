/*
 * thermostat - a tiny "production" C program that reads a temperature
 * device and drives a heater relay with devctl(), like a real QNX driver
 * client. It knows nothing about Python; tests mock both devices with qnxpy.
 *
 *   thermostat [sensor [heater]]
 *     prints HEAT_ON below 19.0, HEAT_OFF above 21.0, else HOLD; if a heater
 *     device is given, also switches it with DCMD_HEATER_SET (exit 4 on error)
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* The heater driver's API: one int in, 0 = off, 1 = on. */
#define DCMD_HEATER_SET __DIOT(_DCMD_MISC, 0x42, int)

int main(int argc, char **argv)
{
    const char *dev = argc > 1 ? argv[1] : "/dev/sensor";
    int fd = open(dev, O_RDONLY);
    if (fd == -1) { fprintf(stderr, "open %s: %s\n", dev, strerror(errno)); return 2; }
    char buf[32];
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) { fprintf(stderr, "read %s: %s\n", dev, n ? strerror(errno) : "empty"); return 3; }
    buf[n] = '\0';
    double t = atof(buf);
    const char *action = t < 19.0 ? "HEAT_ON" : t > 21.0 ? "HEAT_OFF" : "HOLD";
    printf("%.1f %s\n", t, action);

    if (argc > 2 && strcmp(action, "HOLD") != 0) {
        int hfd = open(argv[2], O_RDWR);
        if (hfd == -1) { fprintf(stderr, "open %s: %s\n", argv[2], strerror(errno)); return 4; }
        int on = action[5] == 'O' && action[6] == 'N';
        int rc = devctl(hfd, DCMD_HEATER_SET, &on, sizeof on, NULL);
        close(hfd);
        if (rc != EOK) { fprintf(stderr, "heater: %s\n", strerror(rc)); return 4; }
    }
    return 0;
}
