/*
 * qnxmsg - a plain C client that knows nothing about Python.
 * It talks to any server registered with name_attach() - C or qnxpy.
 *
 *   qnxmsg NAME "text"          MsgSend text, print the reply
 *   qnxmsg -p NAME CODE VALUE   send a pulse
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

int main(int argc, char **argv)
{
    int pulse = argc > 1 && strcmp(argv[1], "-p") == 0;
    if ((pulse && argc != 5) || (!pulse && argc != 3)) {
        fprintf(stderr, "usage: %s NAME TEXT | %s -p NAME CODE VALUE\n", argv[0], argv[0]);
        return 2;
    }
    const char *name = argv[pulse ? 2 : 1];
    int coid = name_open(name, 0);
    if (coid == -1) { perror("name_open"); return 1; }
    if (pulse) {
        if (MsgSendPulse(coid, -1, atoi(argv[3]), atoi(argv[4])) == -1) { perror("MsgSendPulse"); return 1; }
        printf("pulse sent\n");
    } else {
        char reply[512];
        long n = MsgSend(coid, argv[2], strlen(argv[2]) + 1, reply, sizeof reply - 1);
        if (n == -1) { fprintf(stderr, "MsgSend: %s\n", strerror(errno)); return 1; }
        if (n > (long)sizeof reply - 1) n = sizeof reply - 1;
        reply[n] = 0;
        printf("reply (%ld bytes): %s\n", n, reply);
    }
    name_close(coid);
    return 0;
}
