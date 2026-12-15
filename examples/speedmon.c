/*
 * speedmon - a small "production" C monitor for a CAN-style vehicle-speed
 * signal, the kind of plausibility and timeout check an ECU runs. It knows
 * nothing about Python; test_speedmon.py tests it against a mocked CAN device.
 *
 *   speedmon [device [frames]]          (defaults: /dev/can0, 5 frames)
 *
 * At start it sets the bus bitrate with devctl(DCMD_CAN_SET_BITRATE); then it
 * reads `frames` frames. Each read() returns one struct can_frame (SocketCAN
 * layout). Frame 0x0F0 carries the speed: little-endian uint16 in 0.01 km/h.
 *
 *   exit 0  every frame on time and plausible; prints "speed 50.00 km/h" lines
 *   exit 4  the bitrate devctl was refused
 *   exit 6  DTC: implausible speed (> 300 km/h, or a jump > 40 km/h in one frame)
 *   exit 7  DTC: speed signal timeout (a frame arrived > 100 ms after the previous)
 *   exit 8  bus error (read failed, e.g. EIO when the controller is bus-off)
 * Every DTC prints "SAFE_STATE" on stdout: the vehicle function would degrade.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define DCMD_CAN_SET_BITRATE __DIOT(_DCMD_MISC, 0x43, uint32_t)
#define SPEED_ID 0x0F0
#define TIMEOUT_MS 100.0

struct can_frame {                       /* same layout as Linux SocketCAN */
    uint32_t can_id;
    uint8_t len, pad[3];
    uint8_t data[8];
};

static double now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

static int dtc(int code, const char *what, double v)
{
    printf("DTC %s (%.2f) SAFE_STATE\n", what, v);
    return code;
}

int main(int argc, char **argv)
{
    const char *dev = argc > 1 ? argv[1] : "/dev/can0";
    int frames = argc > 2 ? atoi(argv[2]) : 5;
    int fd = open(dev, O_RDWR);
    if (fd == -1) { fprintf(stderr, "open %s: %s\n", dev, strerror(errno)); return 2; }

    uint32_t bitrate = 500000;
    int rc = devctl(fd, DCMD_CAN_SET_BITRATE, &bitrate, sizeof bitrate, NULL);
    if (rc != EOK) { fprintf(stderr, "set bitrate: %s\n", strerror(rc)); return 4; }

    double last = now_ms(), prev_speed = -1;
    for (int i = 0; i < frames; i++) {
        struct can_frame f;
        ssize_t n = read(fd, &f, sizeof f);
        double t = now_ms();
        if (n != (ssize_t)sizeof f) {
            fprintf(stderr, "read %s: %s\n", dev, n < 0 ? strerror(errno) : "short frame");
            printf("BUS_ERROR SAFE_STATE\n");
            return 8;
        }
        if (t - last > TIMEOUT_MS)
            return dtc(7, "speed signal timeout, ms", t - last);
        last = t;
        if (f.can_id != SPEED_ID || f.len < 2)
            continue;                    /* not our signal */
        double speed = (f.data[0] | f.data[1] << 8) / 100.0;
        if (speed > 300.0 || (prev_speed >= 0 && fabs(speed - prev_speed) > 40.0))
            return dtc(6, "implausible speed, km/h", speed);
        prev_speed = speed;
        printf("speed %.2f km/h\n", speed);
    }
    close(fd);
    return 0;
}
