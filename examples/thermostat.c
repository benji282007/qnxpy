/*
 * thermostat - a tiny "production" C program that reads a temperature
 * device. It knows nothing about Python; tests mock its device with qnxpy.
 *
 *   thermostat [device]      prints HEAT_ON below 19.0, HEAT_OFF above 21.0
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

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
    printf("%.1f %s\n", t, t < 19.0 ? "HEAT_ON" : t > 21.0 ? "HEAT_OFF" : "HOLD");
    return 0;
}
