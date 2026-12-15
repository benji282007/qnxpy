/*
 * qnxpy_core - interpreter-independent core for qnxpy.
 *
 * Plain C, no Python headers. The CPython extension (and any other
 * language binding, e.g. MicroPython) sits on top of this.
 *
 * The resource-manager part uses *deferred replies*: the C io_read/io_write
 * handlers never call into the interpreter. They record the request
 * (rcvid, ocb, size, offset, payload) and return _RESMGR_NOREPLY, so the
 * client stays REPLY-blocked until the binding decides what to answer.
 *
 * Copyright (c) 2026 qnxpy contributors. SPDX-License-Identifier: Apache-2.0
 */
#ifndef QNXPY_CORE_H
#define QNXPY_CORE_H

#include <stddef.h>
#include <sys/types.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct qp_resmgr qp_resmgr_t;

enum qp_req_kind {
    QP_REQ_NONE = 0,
    QP_REQ_READ,      /* client called read(); answer with bytes        */
    QP_REQ_WRITE,     /* client called write(); data is in req->data    */
    QP_REQ_OPEN,      /* informational: a client opened the path        */
    QP_REQ_CLOSE,     /* informational: a client closed its last fd     */
    QP_REQ_DEVCTL,    /* client called devctl(); dcmd + data, answer with ret + bytes */
};

typedef struct qp_request {
    int          kind;     /* enum qp_req_kind                           */
    int          rcvid;    /* who to reply to (READ/WRITE only)          */
    pid_t        pid;      /* client process id                          */
    size_t       nbytes;   /* READ: bytes asked for; DEVCTL: reply capacity */
    off_t        offset;   /* current file offset of the client's fd     */
    const void  *data;     /* WRITE/DEVCTL: payload (valid until next wait) */
    size_t       len;      /* WRITE/DEVCTL: payload length               */
    int          dcmd;     /* DEVCTL: the command code                   */
    void        *ocb;      /* internal                                   */
    int          pending;  /* 1 until replied/errored                    */
    unsigned     gen;      /* request generation; stale copies are refused */
} qp_request_t;

#define QP_RM_EVENTS  0x1   /* also report OPEN/CLOSE                          */
#define QP_RM_DEVCTL  0x2   /* deliver non-generic devctl() commands as DEVCTL */

/* Create a resource manager that owns `path` (e.g. "/dev/sensor").
 * mode is the permission bits (e.g. 0666); flags is QP_RM_*. Without
 * QP_RM_DEVCTL, devctl() gets the iofunc default answer. Returns NULL and
 * sets errno on failure. Needs PROCMGR_AID_PATHSPACE (root has it). */
qp_resmgr_t *qp_resmgr_create(const char *path, mode_t mode, int flags);

/* Block until the next request that needs the binding's attention.
 * Open/close/stat/etc. are handled internally by the iofunc layer.
 * Any previous request that was left unanswered is failed with EIO first.
 * Returns 0 and fills *req, or -1 with errno (EINTR on a signal,
 * ETIMEDOUT if timeout_ns >= 0 elapsed). Safe to call with the
 * interpreter lock released: it never calls back into the interpreter. */
int qp_resmgr_wait(qp_resmgr_t *rm, qp_request_t *req, long long timeout_ns);

/* Answer a READ. `content` is the *whole* current content of the file;
 * the core slices it at the fd's offset, caps it at nbytes and advances the
 * offset, so `cat` sees the content once and then EOF. */
int qp_req_reply_content(qp_resmgr_t *rm, qp_request_t *req, const void *content, size_t len);

/* Answer a READ with raw stream bytes (no slicing; offset advances by len). */
int qp_req_reply_stream(qp_resmgr_t *rm, qp_request_t *req, const void *buf, size_t len);

/* Answer a WRITE: tell the client `n` bytes were consumed. */
int qp_req_reply_written(qp_resmgr_t *rm, qp_request_t *req, size_t n);

/* Answer a DEVCTL: devctl() returns EOK, *dev_info_ptr = ret, and up to
 * nbytes of `buf` are copied back into the client's data buffer. */
int qp_req_reply_devctl(qp_resmgr_t *rm, qp_request_t *req, int ret, const void *buf, size_t len);

/* Fail a READ/WRITE/DEVCTL with an errno value. */
int qp_req_error(qp_resmgr_t *rm, qp_request_t *req, int err);

/* Number of currently open client file descriptors. */
int qp_resmgr_open_count(qp_resmgr_t *rm);

/* Arm a one-shot kernel timeout (TimerTimeout) for the next blocking call
 * of the given _NTO_TIMEOUT_* states. ns < 0 means no timeout. */
void qp_arm_timeout(long long ns, int which);

/* Detach the path and free everything. */
void qp_resmgr_destroy(qp_resmgr_t *rm);

#ifdef __cplusplus
}
#endif
#endif
