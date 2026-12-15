/*
 * sensor_c.c - the same /dev/sensor as examples/sensor.py, written directly
 * against the QNX resource-manager C API. For comparison only.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>

static resmgr_connect_funcs_t connect_funcs;
static resmgr_io_funcs_t io_funcs;
static iofunc_attr_t attr;
static double temp = 21.5, target = 21.5;

static int io_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb)
{
    int status = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (status != EOK)
        return status;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;

    if (ocb->offset == 0)
        temp += (target - temp) * 0.5;
    char buf[32];
    int len = snprintf(buf, sizeof buf, "%.2f\n", temp);

    size_t nbytes = 0;
    if (ocb->offset < len) {
        nbytes = len - ocb->offset;
        if (nbytes > _IO_READ_GET_NBYTES(msg))
            nbytes = _IO_READ_GET_NBYTES(msg);
    }
    _IO_SET_READ_NBYTES(ctp, nbytes);
    if (nbytes) {
        SETIOV(ctp->iov, buf + ocb->offset, nbytes);
        ocb->offset += nbytes;
        ocb->attr->flags |= IOFUNC_ATTR_ATIME;
        return _RESMGR_NPARTS(1);
    }
    return _RESMGR_NPARTS(0);
}

static int io_write(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb)
{
    int status = iofunc_write_verify(ctp, msg, ocb, NULL);
    if (status != EOK)
        return status;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;

    size_t nbytes = _IO_WRITE_GET_NBYTES(msg);
    char buf[64];
    if (nbytes >= sizeof buf)
        return EINVAL;
    if ((status = resmgr_msgget(ctp, buf, nbytes, sizeof(msg->i))) == -1)
        return errno;
    buf[status] = '\0';                /* status = bytes actually copied */

    /* Like Python's float() here: surrounding whitespace is fine; nan, inf, hex,
     * trailing garbage and implausible values are EINVAL (so is an empty write). */
    char *end;
    double v = strtod(buf, &end);
    if (end == buf || end[strspn(end, " \t\r\n")] || strpbrk(buf, "xX") || !isfinite(v) || v < -50 || v > 150)
        return EINVAL;
    target = v;

    _IO_SET_WRITE_NBYTES(ctp, nbytes);
    ocb->attr->flags |= IOFUNC_ATTR_MTIME | IOFUNC_ATTR_CTIME;
    return EOK;
}

int main(void)
{
    dispatch_t *dpp = dispatch_create_channel(-1, DISPATCH_FLAG_NOLOCK);
    if (!dpp) {
        perror("dispatch_create_channel");
        return EXIT_FAILURE;
    }
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs, _RESMGR_IO_NFUNCS, &io_funcs);
    io_funcs.read = io_read;
    io_funcs.write = io_write;
    iofunc_attr_init(&attr, S_IFCHR | 0666, NULL, NULL);

    resmgr_attr_t rattr;
    memset(&rattr, 0, sizeof rattr);
    rattr.nparts_max = 1;
    rattr.msg_max_size = 2048;

    if (resmgr_attach(dpp, &rattr, "/dev/sensor", _FTYPE_ANY, 0,
                      &connect_funcs, &io_funcs, &attr) == -1) {
        perror("resmgr_attach");
        return EXIT_FAILURE;
    }

    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    for (;;) {
        if ((ctp = dispatch_block(ctp)) == NULL) {
            perror("dispatch_block");
            return EXIT_FAILURE;
        }
        dispatch_handler(ctp);
    }
}
