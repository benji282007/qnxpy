/*
 * qnxpy_core.c - interpreter-independent resource-manager core.
 * See qnxpy_core.h for the contract.
 *
 * Copyright (c) 2026 qnxpy contributors. SPDX-License-Identifier: Apache-2.0
 */
#include "qnxpy_core.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <devctl.h>

#define QP_MAX_WRITE (1u << 20)   /* refuse single writes above 1 MiB */

struct qp_resmgr {
    iofunc_attr_t           attr;   /* MUST be first: ocb->attr points here */
    dispatch_t             *dpp;
    dispatch_context_t     *ctp;
    int                     id;
    resmgr_connect_funcs_t  cf;
    resmgr_io_funcs_t       iof;
    qp_request_t            cur;    /* the single in-flight request         */
    int                     have;   /* handler produced a request           */
    unsigned                gen;
    char                   *wbuf;
    size_t                  wcap;
    int                     open_count;
    int                     want_oc;
};

static qp_resmgr_t *rm_of(iofunc_ocb_t *ocb) { return (qp_resmgr_t *)ocb->attr; }

static int grow(qp_resmgr_t *rm, size_t n)
{
    if (n <= rm->wcap)
        return 0;
    char *nb = realloc(rm->wbuf, n);
    if (!nb)
        return -1;
    rm->wbuf = nb;
    rm->wcap = n;
    return 0;
}


static void post(qp_resmgr_t *rm, int kind, resmgr_context_t *ctp, iofunc_ocb_t *ocb, int pending)
{
    memset(&rm->cur, 0, sizeof rm->cur);
    rm->cur.kind    = kind;
    rm->cur.rcvid   = ctp->rcvid;
    rm->cur.pid     = ctp->info.pid;
    rm->cur.ocb     = ocb;
    rm->cur.offset  = ocb ? ocb->offset : 0;
    rm->cur.pending = pending;
    rm->cur.gen     = ++rm->gen;
    rm->have = 1;
}

static int h_open(resmgr_context_t *ctp, io_open_t *msg, RESMGR_HANDLE_T *handle, void *extra)
{
    int st = iofunc_open_default(ctp, msg, handle, extra);
    if (st == EOK) {
        qp_resmgr_t *rm = (qp_resmgr_t *)handle;
        rm->open_count++;
        if (rm->want_oc)
            post(rm, QP_REQ_OPEN, ctp, NULL, 0);
    }
    return st;
}

static int h_close(resmgr_context_t *ctp, void *reserved, RESMGR_OCB_T *ocb)
{
    qp_resmgr_t *rm = rm_of(ocb);
    rm->open_count--;
    if (rm->want_oc)
        post(rm, QP_REQ_CLOSE, ctp, NULL, 0);
    return iofunc_close_ocb_default(ctp, reserved, ocb);
}

static int h_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb)
{
    int st = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (st != EOK)
        return st;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;
    qp_resmgr_t *rm = rm_of(ocb);
    post(rm, QP_REQ_READ, ctp, ocb, 1);
    rm->cur.nbytes = _IO_READ_GET_NBYTES(msg);
    return _RESMGR_NOREPLY;        /* client stays blocked until we answer */
}

static int h_write(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb)
{
    int st = iofunc_write_verify(ctp, msg, ocb, NULL);
    if (st != EOK)
        return st;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;
    qp_resmgr_t *rm = rm_of(ocb);
    size_t n = _IO_WRITE_GET_NBYTES(msg);
    if (n > QP_MAX_WRITE)
        n = QP_MAX_WRITE;            /* deliver a short write instead of failing */
    if (grow(rm, n))
        return ENOMEM;
    if (n) {
        ssize_t got = resmgr_msgget(ctp, rm->wbuf, n, sizeof(msg->i));
        if (got < 0)
            return errno;
        n = (size_t)got;
    }
    post(rm, QP_REQ_WRITE, ctp, ocb, 1);
    rm->cur.data = rm->wbuf;
    rm->cur.len  = n;
    return _RESMGR_NOREPLY;
}

static int h_devctl(resmgr_context_t *ctp, io_devctl_t *msg, RESMGR_OCB_T *ocb)
{
    /* Generic commands (DCMD_ALL_GETFLAGS, ...) keep their iofunc meaning. */
    int st = iofunc_devctl_default(ctp, msg, ocb);
    if (st != (int)_RESMGR_DEFAULT)
        return st;
    /* The fd's open mode gates the data direction, as for read()/write(). */
    unsigned dir = (unsigned)msg->i.dcmd & DEVDIR_TOFROM;
    if ((dir & DEVDIR_TO) && !(ocb->ioflag & _IO_FLAG_WR))
        return EBADF;
    if ((dir & DEVDIR_FROM) && !(ocb->ioflag & _IO_FLAG_RD))
        return EBADF;
    qp_resmgr_t *rm = rm_of(ocb);
    /* Input exists only for DEVDIR_TO commands: size it from what was sent. */
    size_t sent = (size_t)ctp->info.srcmsglen > sizeof(msg->i) ? (size_t)ctp->info.srcmsglen - sizeof(msg->i) : 0;
    size_t in = (dir & DEVDIR_TO) ? (sent < msg->i.nbytes ? sent : msg->i.nbytes) : 0;
    if (in > QP_MAX_WRITE)
        return E2BIG;
    if (grow(rm, in ? in : 1))
        return ENOMEM;
    if (in) {
        ssize_t got = resmgr_msgget(ctp, rm->wbuf, in, sizeof(msg->i));
        if (got < 0)
            return errno;
        in = (size_t)got;
    }
    size_t cap = (size_t)ctp->info.dstmsglen > sizeof(msg->o) ? ctp->info.dstmsglen - sizeof(msg->o) : 0;
    post(rm, QP_REQ_DEVCTL, ctp, ocb, 1);
    rm->cur.dcmd   = msg->i.dcmd;
    rm->cur.data   = rm->wbuf;
    rm->cur.len    = in;
    rm->cur.nbytes = cap;
    return _RESMGR_NOREPLY;
}

void qp_arm_timeout(long long ns, int which)
{
    if (ns < 0)
        return;
    struct sigevent ev;
    uint64_t t = ns > 0 ? (uint64_t)ns : 1;
    SIGEV_UNBLOCK_INIT(&ev);
    TimerTimeout(CLOCK_MONOTONIC, which, &ev, &t, NULL);
}

/* A REPLY-blocked client got a signal or its timeout fired. The kernel
 * tells us with an unblock pulse; since we deferred the reply, answer it now
 * with EINTR so the client's read()/write() returns instead of hanging. */
static int h_unblock(resmgr_context_t *ctp, io_pulse_t *msg, RESMGR_OCB_T *ocb)
{
    qp_resmgr_t *rm = rm_of(ocb);
    if (rm->cur.pending && rm->cur.rcvid == msg->value.sival_int) {
        rm->cur.pending = 0;
        MsgError(rm->cur.rcvid, EINTR);
        return _RESMGR_NOREPLY;
    }
    return iofunc_unblock_default(ctp, msg, ocb);
}

qp_resmgr_t *qp_resmgr_create(const char *path, mode_t mode, int flags)
{
    qp_resmgr_t *rm = calloc(1, sizeof *rm);
    if (!rm)
        return NULL;
    rm->id = -1;
    rm->want_oc = (flags & QP_RM_EVENTS) != 0;

    rm->dpp = dispatch_create_channel(-1, DISPATCH_FLAG_NOLOCK);
    if (!rm->dpp)
        goto fail;

    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &rm->cf, _RESMGR_IO_NFUNCS, &rm->iof);
    rm->cf.open      = h_open;
    rm->iof.read     = h_read;
    rm->iof.write    = h_write;
    rm->iof.close_ocb = h_close;
    rm->iof.unblock  = h_unblock;
    if (flags & QP_RM_DEVCTL)
        rm->iof.devctl = h_devctl;
    iofunc_attr_init(&rm->attr, S_IFCHR | (mode & 07777), NULL, NULL);

    resmgr_attr_t ra;
    memset(&ra, 0, sizeof ra);
    ra.nparts_max   = 1;
    ra.msg_max_size = 4096;

    rm->id = resmgr_attach(rm->dpp, &ra, path, _FTYPE_ANY, _RESMGR_FLAG_SELF, &rm->cf, &rm->iof, &rm->attr);
    if (rm->id == -1)
        goto fail;
    rm->ctp = dispatch_context_alloc(rm->dpp);
    if (!rm->ctp)
        goto fail;
    return rm;

fail: {
        int e = errno;
        qp_resmgr_destroy(rm);
        errno = e;
        return NULL;
    }
}

static int stale(qp_resmgr_t *rm, const qp_request_t *req)
{
    return !rm->cur.pending || req->gen != rm->cur.gen ||
           (req->kind != QP_REQ_READ && req->kind != QP_REQ_WRITE && req->kind != QP_REQ_DEVCTL);
}

int qp_resmgr_wait(qp_resmgr_t *rm, qp_request_t *req, long long timeout_ns)
{
    /* Never leave a client blocked forever: an unanswered request fails. */
    if (rm->cur.pending)
        qp_req_error(rm, &rm->cur, EIO);

    struct timespec t0;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    rm->have = 0;
    while (!rm->have) {
        /* dispatch_block() makes other kernel calls before it receives, which
         * would consume a TimerTimeout(); the dispatch layer's own timeout
         * applies to the receive itself. */
        if (timeout_ns >= 0) {
            struct timespec now;
            clock_gettime(CLOCK_MONOTONIC, &now);
            long long el = (now.tv_sec - t0.tv_sec) * 1000000000LL + (now.tv_nsec - t0.tv_nsec);
            long long left = el >= timeout_ns ? 1 : timeout_ns - el;
            struct timespec rel = { (time_t)(left / 1000000000LL), (long)(left % 1000000000LL) };
            dispatch_timeout(rm->dpp, &rel);
        } else {
            dispatch_timeout(rm->dpp, NULL);
        }
        dispatch_context_t *c = dispatch_block(rm->ctp);
        if (c == NULL)
            return -1;               /* errno: EINTR / ETIMEDOUT */
        rm->ctp = c;
        if (c->resmgr_context.rcvid == -1) {
            /* The receive itself failed: a timeout only if the deadline has
             * passed, otherwise pass the real error through. */
            int e = errno;
            if (timeout_ns >= 0) {
                struct timespec now;
                clock_gettime(CLOCK_MONOTONIC, &now);
                if ((now.tv_sec - t0.tv_sec) * 1000000000LL + (now.tv_nsec - t0.tv_nsec) >= timeout_ns)
                    e = ETIMEDOUT;
            }
            errno = e ? e : EIO;
            return -1;
        }
        dispatch_handler(rm->ctp);
        if (!rm->have && timeout_ns >= 0) {
            struct timespec now;
            clock_gettime(CLOCK_MONOTONIC, &now);
            if ((now.tv_sec - t0.tv_sec) * 1000000000LL + (now.tv_nsec - t0.tv_nsec) >= timeout_ns) {
                errno = ETIMEDOUT;
                return -1;
            }
        }
    }
    *req = rm->cur;
    return 0;
}

static int reply_read(qp_resmgr_t *rm, const qp_request_t *req, const void *buf, size_t len, int content)
{
    if (stale(rm, req) || req->kind != QP_REQ_READ) { errno = EINVAL; return -1; }
    iofunc_ocb_t *ocb = rm->cur.ocb;
    const char *p = buf;
    size_t n;
    if (content) {
        rm->attr.nbytes = len;           /* so `ls -l` shows a sensible size */
        off_t off = ocb->offset;
        n = (off >= 0 && (size_t)off < len) ? len - (size_t)off : 0;
        p += n ? off : 0;
    } else {
        n = len;
    }
    if (n > rm->cur.nbytes)
        n = rm->cur.nbytes;
    rm->cur.pending = 0;
    ocb->offset += n;
    rm->attr.flags |= IOFUNC_ATTR_ATIME | IOFUNC_ATTR_DIRTY_TIME;
    return MsgReply(rm->cur.rcvid, (long)n, p, n);
}

int qp_req_reply_content(qp_resmgr_t *rm, qp_request_t *req, const void *c, size_t len)
{ return reply_read(rm, req, c, len, 1); }

int qp_req_reply_stream(qp_resmgr_t *rm, qp_request_t *req, const void *b, size_t len)
{ return reply_read(rm, req, b, len, 0); }

int qp_req_reply_written(qp_resmgr_t *rm, qp_request_t *req, size_t n)
{
    if (stale(rm, req) || req->kind != QP_REQ_WRITE) { errno = EINVAL; return -1; }
    if (n > rm->cur.len)
        n = rm->cur.len;
    if (n == 0 && rm->cur.len > 0) { errno = ERANGE; return -1; }  /* a 0 ack makes writers spin */
    iofunc_ocb_t *ocb = rm->cur.ocb;
    rm->cur.pending = 0;
    ocb->offset += n;
    rm->attr.flags |= IOFUNC_ATTR_MTIME | IOFUNC_ATTR_CTIME | IOFUNC_ATTR_DIRTY_TIME;
    return MsgReply(rm->cur.rcvid, (long)n, NULL, 0);
}

int qp_req_reply_devctl(qp_resmgr_t *rm, qp_request_t *req, int ret, const void *buf, size_t len)
{
    if (stale(rm, req) || req->kind != QP_REQ_DEVCTL) { errno = EINVAL; return -1; }
    if (len > rm->cur.nbytes)
        len = rm->cur.nbytes;
    struct _io_devctl_reply o;
    memset(&o, 0, sizeof o);
    o.ret_val = ret;
    o.nbytes  = len;
    iov_t iov[2];
    SETIOV(&iov[0], &o, sizeof o);
    SETIOV(&iov[1], (void *)buf, len);
    rm->cur.pending = 0;
    return MsgReplyv(rm->cur.rcvid, EOK, iov, len ? 2 : 1);
}

int qp_req_error(qp_resmgr_t *rm, qp_request_t *req, int err)
{
    if (stale(rm, req)) { errno = EINVAL; return -1; }
    rm->cur.pending = 0;
    return MsgError(rm->cur.rcvid, err);
}

int qp_resmgr_open_count(qp_resmgr_t *rm) { return rm->open_count; }

void qp_resmgr_destroy(qp_resmgr_t *rm)
{
    if (!rm)
        return;
    if (rm->cur.pending)
        qp_req_error(rm, &rm->cur, EIO);
    if (rm->id != -1)
        resmgr_detach(rm->dpp, rm->id, _RESMGR_DETACH_ALL);
    if (rm->ctp)
        dispatch_context_free(rm->ctp);
    if (rm->dpp)
        dispatch_destroy(rm->dpp);
    free(rm->wbuf);
    free(rm);
}
