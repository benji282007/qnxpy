/*
 * qnxbench - MsgSend round-trip latency, for comparing C and Python servers.
 *
 *   qnxbench server NAME            C echo server (name_attach)
 *   qnxbench client NAME [N] [SIZE] N round trips of SIZE bytes; prints stats
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

static int cmp(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

static int server(const char *name)
{
    name_attach_t *att = name_attach(NULL, name, 0);
    if (!att) { perror("name_attach"); return 1; }
    static char buf[65536];
    printf("C server '%s' ready\n", name);
    fflush(stdout);
    for (;;) {
        struct _msg_info info;
        int rcvid = MsgReceive(att->chid, buf, sizeof buf, &info);
        if (rcvid == -1) { perror("MsgReceive"); return 1; }
        if (rcvid == 0) {
            struct _pulse *p = (struct _pulse *)buf;
            if (p->code == _PULSE_CODE_DISCONNECT) ConnectDetach(p->scoid);
            continue;
        }
        uint16_t t; memcpy(&t, buf, 2);
        if (t == _IO_CONNECT) { MsgReply(rcvid, EOK, NULL, 0); continue; }
        if (t > _IO_CONNECT && t <= _IO_MAX) { MsgError(rcvid, ENOSYS); continue; }
        MsgReply(rcvid, info.msglen, buf, info.msglen);
    }
}

static int client(const char *name, int n, int size)
{
    int coid = name_open(name, 0);
    if (coid == -1) { perror("name_open"); return 1; }
    char *out = calloc(1, size), *in = calloc(1, size);
    memset(out, 'x', size);
    uint64_t *t = calloc(n, sizeof *t);
    uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    for (int i = 0; i < 100; i++) MsgSend(coid, out, size, in, size);   /* warm-up */
    for (int i = 0; i < n; i++) {
        uint64_t a = ClockCycles();
        if (MsgSend(coid, out, size, in, size) == -1) { perror("MsgSend"); return 1; }
        t[i] = ClockCycles() - a;
    }
    qsort(t, n, sizeof *t, cmp);
    double us = 1e6 / (double)cps, sum = 0;
    for (int i = 0; i < n; i++) sum += t[i];
    printf("{\"n\": %d, \"size\": %d, \"p50_us\": %.1f, \"p99_us\": %.1f, \"mean_us\": %.1f, \"min_us\": %.1f}\n",
           n, size, t[n / 2] * us, t[(n * 99) / 100] * us, sum / n * us, t[0] * us);
    name_close(coid);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 3 && !strcmp(argv[1], "server")) return server(argv[2]);
    if (argc >= 3 && !strcmp(argv[1], "client"))
        return client(argv[2], argc > 3 ? atoi(argv[3]) : 5000, argc > 4 ? atoi(argv[4]) : 64);
    fprintf(stderr, "usage: qnxbench server NAME | qnxbench client NAME [N] [SIZE]\n");
    return 2;
}
