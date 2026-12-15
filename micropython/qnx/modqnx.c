/*
 * MicroPython `qnx` module: QNX Neutrino message passing and resource
 * managers. Same C core (qnxpy_core.c) and same Python API shape as the
 * CPython `qnxpy` extension.
 *
 *   import qnx
 *   for req in qnx.ResMgr("/dev/sensor"):
 *       req.reply("21.5\n") if req.kind == "read" else req.reply()
 *
 * Blocking calls block only the calling thread (no GIL here; patch 0003
 * lets the GC scan it); Ctrl-C / signals interrupt them and raise
 * KeyboardInterrupt as usual.
 *
 * Copyright (c) 2026 qnxpy contributors. SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <devctl.h>
#include <sys/syspage.h>

#include "py/runtime.h"
#include "py/objstr.h"
#include "py/mperrno.h"
#include "py/stream.h"

#include "qnxpy_core.h"

/* Around blocking kernel calls: release the VM, and (unix port without a GIL)
 * let other threads' garbage collections scan this thread without
 * interrupting the kernel call with a signal. */
#if MICROPY_PY_THREAD && !MICROPY_PY_THREAD_GIL && !defined(MP_THREAD_UNIX_HAVE_BLOCKING)
#error "qnx module needs ports/micropython/patches/0003 (mp_thread_unix_blocking_enter) when threads have no GIL"
#endif
#if MICROPY_PY_THREAD && !MICROPY_PY_THREAD_GIL
#define BLOCK_ENTER() do { MP_THREAD_GIL_EXIT(); mp_thread_unix_blocking_enter(); } while (0)
#define BLOCK_EXIT()  do { mp_thread_unix_blocking_exit(); MP_THREAD_GIL_ENTER(); } while (0)
#else
#define BLOCK_ENTER() MP_THREAD_GIL_EXIT()
#define BLOCK_EXIT()  MP_THREAD_GIL_ENTER()
#endif

static long long to_ns(mp_obj_t t)
{
    if (t == mp_const_none)
        return -1;
    mp_float_t s = mp_obj_get_float(t);
    return s <= 0 ? 0 : (long long)(s * 1e9);
}

static MP_NORETURN void raise_errno(int e)
{
    if (e == ETIMEDOUT)
        mp_raise_type_arg(&mp_type_OSError, MP_OBJ_NEW_SMALL_INT(ETIMEDOUT));
    mp_raise_OSError(e);
}

/* ------------------------------------------------------------------ */
/* Pulse                                                               */
/* ------------------------------------------------------------------ */
typedef struct { mp_obj_base_t base; int code; int value; } qnx_pulse_obj_t;

static void pulse_print(const mp_print_t *p, mp_obj_t self_in, mp_print_kind_t k)
{
    qnx_pulse_obj_t *s = MP_OBJ_TO_PTR(self_in);
    mp_printf(p, "<Pulse code=%d value=%d>", s->code, s->value);
}

static void pulse_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest)
{
    qnx_pulse_obj_t *s = MP_OBJ_TO_PTR(self_in);
    if (dest[0] != MP_OBJ_NULL) return;
    if (attr == MP_QSTR_code) dest[0] = MP_OBJ_NEW_SMALL_INT(s->code);
    else if (attr == MP_QSTR_value) dest[0] = mp_obj_new_int(s->value);
}

static MP_DEFINE_CONST_OBJ_TYPE(qnx_pulse_type, MP_QSTR_Pulse, MP_TYPE_FLAG_NONE,
    print, pulse_print, attr, pulse_attr);

/* ------------------------------------------------------------------ */
/* Message                                                             */
/* ------------------------------------------------------------------ */
typedef struct {
    mp_obj_base_t base;
    int rcvid;
    int pid;
    int scoid;
    bool replied;
    mp_obj_t data;
} qnx_msg_obj_t;

static mp_obj_t reply_result(int r, int err)
{
    if (r != -1) return mp_const_true;
    if (err == ESRCH) return mp_const_false;      /* sender already gone */
    raise_errno(err);
}

static void msg_check(qnx_msg_obj_t *m)
{
    if (m->replied)
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("message already answered or expired"));
}

static mp_obj_t msg_reply(size_t n_args, const mp_obj_t *args)
{
    qnx_msg_obj_t *m = MP_OBJ_TO_PTR(args[0]);
    msg_check(m);
    mp_buffer_info_t b = {0};
    if (n_args > 1)
        mp_get_buffer_raise(args[1], &b, MP_BUFFER_READ);
    long status = n_args > 2 && args[2] != mp_const_none ? mp_obj_get_int(args[2]) : (long)b.len;
    m->replied = true;
    int r = MsgReply(m->rcvid, status, b.buf, b.len);
    return reply_result(r, errno);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(msg_reply_obj, 1, 3, msg_reply);

static mp_obj_t msg_error(mp_obj_t self_in, mp_obj_t err)
{
    qnx_msg_obj_t *m = MP_OBJ_TO_PTR(self_in);
    msg_check(m);
    m->replied = true;
    int r = MsgError(m->rcvid, mp_obj_get_int(err));
    return reply_result(r, errno);
}
static MP_DEFINE_CONST_FUN_OBJ_2(msg_error_obj, msg_error);

static mp_obj_t msg_del(mp_obj_t self_in)
{
    qnx_msg_obj_t *m = MP_OBJ_TO_PTR(self_in);
    if (!m->replied) {             /* never leave a sender blocked forever */
        m->replied = true;
        MsgError(m->rcvid, EIO);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(msg_del_obj, msg_del);

static void msg_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest)
{
    qnx_msg_obj_t *m = MP_OBJ_TO_PTR(self_in);
    if (dest[0] != MP_OBJ_NULL) return;
    if (attr == MP_QSTR_data) dest[0] = m->data;
    else if (attr == MP_QSTR_pid) dest[0] = mp_obj_new_int(m->pid);
    else if (attr == MP_QSTR_rcvid) dest[0] = mp_obj_new_int(m->rcvid);
    else if (attr == MP_QSTR_replied) dest[0] = mp_obj_new_bool(m->replied);
    else dest[1] = MP_OBJ_SENTINEL;           /* continue to locals dict */
}

static const mp_rom_map_elem_t msg_locals[] = {
    { MP_ROM_QSTR(MP_QSTR_reply), MP_ROM_PTR(&msg_reply_obj) },
    { MP_ROM_QSTR(MP_QSTR_error), MP_ROM_PTR(&msg_error_obj) },
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&msg_del_obj) },
};
static MP_DEFINE_CONST_DICT(msg_locals_dict, msg_locals);

static MP_DEFINE_CONST_OBJ_TYPE(qnx_msg_type, MP_QSTR_Message, MP_TYPE_FLAG_NONE,
    attr, msg_attr, locals_dict, &msg_locals_dict);

/* ------------------------------------------------------------------ */
/* Channel                                                             */
/* ------------------------------------------------------------------ */
typedef struct {
    mp_obj_base_t base;
    int chid;
    name_attach_t *att;
    qnx_msg_obj_t *last;      /* most recent message; failed with EIO if unanswered at next receive */
} qnx_chan_obj_t;

static const mp_obj_type_t qnx_chan_type;

static mp_obj_t chan_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *args)
{
    mp_arg_check_num(n_args, n_kw, 0, 1, false);
    qnx_chan_obj_t *c = mp_obj_malloc_with_finaliser(qnx_chan_obj_t, type);
    c->att = NULL;
    c->chid = -1;
    c->last = NULL;
    if (n_args == 1 && args[0] != mp_const_none) {
        c->att = name_attach(NULL, mp_obj_str_get_str(args[0]), 0);
        if (!c->att) raise_errno(errno);
        c->chid = c->att->chid;
    } else {
        c->chid = ChannelCreate(_NTO_CHF_DISCONNECT | _NTO_CHF_UNBLOCK);
        if (c->chid == -1) raise_errno(errno);
    }
    return MP_OBJ_FROM_PTR(c);
}

static void chan_destroy(qnx_chan_obj_t *c)
{
    c->last = NULL;
    if (c->att) { name_detach(c->att, 0); c->att = NULL; c->chid = -1; }
    else if (c->chid != -1) { ChannelDestroy(c->chid); c->chid = -1; }
}

static mp_obj_t chan_close(mp_obj_t self_in)
{
    qnx_chan_obj_t *c = MP_OBJ_TO_PTR(self_in);
    /* Fail an unanswered message now: after the channel is gone its rcvid
     * may belong to another channel's sender. */
    if (c->last && !c->last->replied) {
        c->last->replied = true;
        MsgError(c->last->rcvid, EIO);
    }
    chan_destroy(c);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(chan_close_obj, chan_close);

/* Finaliser: during a GC sweep `last` may already be freed, so don't touch it
 * (its own finaliser fails it with EIO). */
static mp_obj_t chan_del(mp_obj_t self_in)
{
    chan_destroy(MP_OBJ_TO_PTR(self_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(chan_del_obj, chan_del);

static mp_obj_t chan_receive_impl(qnx_chan_obj_t *c, long long ns)
{
    if (c->chid == -1) mp_raise_ValueError(MP_ERROR_TEXT("channel is closed"));
    /* One outstanding message at a time: never leave a sender blocked. */
    if (c->last && !c->last->replied) {
        c->last->replied = true;
        MsgError(c->last->rcvid, EIO);
    }
    c->last = NULL;
    union { struct _pulse p; char b[512]; } buf;
    uint64_t t0 = ClockCycles();
    uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    for (;;) {
        struct _msg_info info;
        long long left = ns;                     /* re-arm only the time left */
        if (ns >= 0) {
            long long el = (long long)((double)(ClockCycles() - t0) * 1e9 / (double)cps);
            left = el >= ns ? 0 : ns - el;
        }
        BLOCK_ENTER();
        qp_arm_timeout(left, _NTO_TIMEOUT_RECEIVE);
        int rcvid = MsgReceive(c->chid, &buf, sizeof buf, &info);
        int err = errno;
        BLOCK_EXIT();
        if (rcvid == -1) {
            if (err == ETIMEDOUT) return mp_const_none;
            if (err == EINTR) { mp_handle_pending(true); continue; }
            raise_errno(err);
        }
        if (rcvid == 0) {
            if (buf.p.code == _PULSE_CODE_UNBLOCK) {
                continue;     /* only possible for a message we already failed */
            }
            if (buf.p.code == _PULSE_CODE_DISCONNECT) { ConnectDetach(buf.p.scoid); continue; }
            if (buf.p.code < 0) continue;
            qnx_pulse_obj_t *p = mp_obj_malloc(qnx_pulse_obj_t, &qnx_pulse_type);
            p->code = buf.p.code;
            p->value = buf.p.value.sival_int;
            return MP_OBJ_FROM_PTR(p);
        }
        if (c->att && info.msglen >= (ssize_t)sizeof(struct _io_connect)) {
            uint16_t t; memcpy(&t, buf.b, 2);
            if (t == _IO_CONNECT) { MsgReply(rcvid, EOK, NULL, 0); continue; }
            if (t > _IO_CONNECT && t <= _IO_MAX) { MsgError(rcvid, ENOSYS); continue; }
        }
        size_t total = info.srcmsglen, got = (size_t)info.msglen < sizeof buf ? (size_t)info.msglen : sizeof buf;
        qnx_msg_obj_t *m;
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {               /* allocation may raise MemoryError */
            vstr_t v;
            vstr_init_len(&v, total);
            memcpy(v.buf, buf.b, got);
            if (total > got && MsgRead(rcvid, v.buf + got, total - got, got) < 0) {
                int e = errno;
                vstr_clear(&v);
                mp_raise_OSError(e);
            }
            mp_obj_t data = mp_obj_new_bytes_from_vstr(&v);   /* may raise: before m exists */
            m = mp_obj_malloc_with_finaliser(qnx_msg_obj_t, &qnx_msg_type);
            m->rcvid = rcvid;
            m->pid = info.pid;
            m->scoid = info.scoid;
            m->data = data;
            m->replied = false;                                /* armed: finaliser may now answer */
            nlr_pop();
        } else {
            MsgError(rcvid, ENOMEM);              /* don't strand the sender */
            nlr_jump(nlr.ret_val);
        }
        c->last = m;
        return MP_OBJ_FROM_PTR(m);
    }
}

static mp_obj_t chan_receive(size_t n_args, const mp_obj_t *args)
{
    return chan_receive_impl(MP_OBJ_TO_PTR(args[0]), to_ns(n_args > 1 ? args[1] : mp_const_none));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(chan_receive_obj, 1, 2, chan_receive);

static mp_obj_t chan_iternext(mp_obj_t self_in)
{
    qnx_chan_obj_t *c = MP_OBJ_TO_PTR(self_in);
    if (c->chid == -1) return MP_OBJ_STOP_ITERATION;
    return chan_receive_impl(c, -1);
}

static mp_obj_t ctx_exit(size_t n_args, const mp_obj_t *args)
{
    mp_obj_t dest[2];
    mp_load_method(args[0], MP_QSTR_close, dest);
    return mp_call_method_n_kw(0, 0, dest);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(ctx_exit_obj, 4, 4, ctx_exit);

static void chan_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest)
{
    qnx_chan_obj_t *c = MP_OBJ_TO_PTR(self_in);
    if (dest[0] == MP_OBJ_NULL && attr == MP_QSTR_chid) dest[0] = mp_obj_new_int(c->chid);
    else dest[1] = MP_OBJ_SENTINEL;
}

static const mp_rom_map_elem_t chan_locals[] = {
    { MP_ROM_QSTR(MP_QSTR_receive), MP_ROM_PTR(&chan_receive_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&chan_close_obj) },
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&chan_del_obj) },
    { MP_ROM_QSTR(MP_QSTR___enter__), MP_ROM_PTR(&mp_identity_obj) },
    { MP_ROM_QSTR(MP_QSTR___exit__), MP_ROM_PTR(&ctx_exit_obj) },
};
static MP_DEFINE_CONST_DICT(chan_locals_dict, chan_locals);

static MP_DEFINE_CONST_OBJ_TYPE(qnx_chan_type, MP_QSTR_Channel, MP_TYPE_FLAG_ITER_IS_ITERNEXT,
    make_new, chan_make_new, attr, chan_attr, iter, chan_iternext, locals_dict, &chan_locals_dict);

/* ------------------------------------------------------------------ */
/* Connection                                                          */
/* ------------------------------------------------------------------ */
typedef struct { mp_obj_base_t base; int coid; bool named; } qnx_conn_obj_t;
static const mp_obj_type_t qnx_conn_type;

static mp_obj_t conn_new(int coid, bool named)
{
    qnx_conn_obj_t *c = mp_obj_malloc_with_finaliser(qnx_conn_obj_t, &qnx_conn_type);
    c->coid = coid;
    c->named = named;
    return MP_OBJ_FROM_PTR(c);
}

static mp_obj_t conn_close(mp_obj_t self_in)
{
    qnx_conn_obj_t *c = MP_OBJ_TO_PTR(self_in);
    if (c->coid != -1) {
        if (c->named) name_close(c->coid); else ConnectDetach(c->coid);
        c->coid = -1;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(conn_close_obj, conn_close);

/* send(data, reply_size=4096, timeout=None) -> bytes */
static mp_obj_t conn_send(size_t n_args, const mp_obj_t *args)
{
    qnx_conn_obj_t *c = MP_OBJ_TO_PTR(args[0]);
    if (c->coid == -1) mp_raise_ValueError(MP_ERROR_TEXT("connection is closed"));
    mp_buffer_info_t b;
    mp_get_buffer_raise(args[1], &b, MP_BUFFER_READ);
    mp_int_t rsz_i = n_args > 2 ? mp_obj_get_int(args[2]) : 4096;
    if (rsz_i < 0) mp_raise_ValueError(MP_ERROR_TEXT("reply_size must be >= 0"));
    size_t rsz = rsz_i;
    long long ns = to_ns(n_args > 3 ? args[3] : mp_const_none);
    bool raw = n_args > 4 && mp_obj_is_true(args[4]);
    vstr_t v;
    vstr_init_len(&v, rsz);
    uint64_t t0 = ClockCycles();
    BLOCK_ENTER();
    qp_arm_timeout(ns, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY);
    long st = MsgSend(c->coid, b.buf, b.len, v.buf, rsz);
    int err = errno;
    BLOCK_EXIT();
    if (st == -1) {
        vstr_clear(&v);
        if (err == EINTR) mp_handle_pending(true);   /* Ctrl-C -> KeyboardInterrupt */
        if (err == EINTR && ns >= 0) {               /* timeout, or a signal? */
            uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
            double el = (double)(ClockCycles() - t0) * 1e9 / (double)cps;
            if (el >= ns - ns / 20) err = ETIMEDOUT;
        }
        raise_errno(err);                              /* never resend: the server may have it */
    }
    if (raw) {
        mp_obj_t t[2] = { mp_obj_new_int(st), mp_obj_new_bytes_from_vstr(&v) };
        return mp_obj_new_tuple(2, t);
    }
    v.len = st < 0 ? 0 : ((size_t)st < rsz ? (size_t)st : rsz);
    return mp_obj_new_bytes_from_vstr(&v);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(conn_send_obj, 2, 5, conn_send);

static mp_obj_t conn_pulse(size_t n_args, const mp_obj_t *args)
{
    qnx_conn_obj_t *c = MP_OBJ_TO_PTR(args[0]);
    int code = mp_obj_get_int(args[1]);
    int value = n_args > 2 ? mp_obj_get_int(args[2]) : 0;
    if (code < _PULSE_CODE_MINAVAIL || code > _PULSE_CODE_MAXAVAIL)
        mp_raise_ValueError(MP_ERROR_TEXT("pulse code must be 0..127"));
    if (MsgSendPulse(c->coid, -1, code, value) == -1)
        raise_errno(errno);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(conn_pulse_obj, 2, 3, conn_pulse);

static const mp_rom_map_elem_t conn_locals[] = {
    { MP_ROM_QSTR(MP_QSTR_send), MP_ROM_PTR(&conn_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_pulse), MP_ROM_PTR(&conn_pulse_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&conn_close_obj) },
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&conn_close_obj) },
    { MP_ROM_QSTR(MP_QSTR___enter__), MP_ROM_PTR(&mp_identity_obj) },
    { MP_ROM_QSTR(MP_QSTR___exit__), MP_ROM_PTR(&ctx_exit_obj) },
};
static MP_DEFINE_CONST_DICT(conn_locals_dict, conn_locals);

static MP_DEFINE_CONST_OBJ_TYPE(qnx_conn_type, MP_QSTR_Connection, MP_TYPE_FLAG_NONE,
    locals_dict, &conn_locals_dict);

static mp_obj_t qnx_open(mp_obj_t name)
{
    int coid = name_open(mp_obj_str_get_str(name), 0);
    if (coid == -1) raise_errno(errno);
    return conn_new(coid, true);
}
static MP_DEFINE_CONST_FUN_OBJ_1(qnx_open_obj, qnx_open);

static mp_obj_t qnx_connect(mp_obj_t pid, mp_obj_t chid)
{
    int coid = ConnectAttach(0, mp_obj_get_int(pid), mp_obj_get_int(chid), _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) raise_errno(errno);
    return conn_new(coid, false);
}
static MP_DEFINE_CONST_FUN_OBJ_2(qnx_connect_obj, qnx_connect);

/* ------------------------------------------------------------------ */
/* ResMgr + Request                                                    */
/* ------------------------------------------------------------------ */
typedef struct { mp_obj_base_t base; qp_resmgr_t *rm; } qnx_rm_obj_t;
typedef struct { mp_obj_base_t base; qnx_rm_obj_t *owner; qp_request_t req; mp_obj_t data; } qnx_req_obj_t;
static const mp_obj_type_t qnx_rm_type, qnx_req_type;

static mp_obj_t rm_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *args)
{
    enum { ARG_path, ARG_mode, ARG_events, ARG_devctl };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_path, MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL} },
        { MP_QSTR_mode, MP_ARG_INT, {.u_int = 0666} },
        { MP_QSTR_events, MP_ARG_BOOL, {.u_bool = false} },
        { MP_QSTR_devctl, MP_ARG_BOOL, {.u_bool = false} },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all_kw_array(n_args, n_kw, args, MP_ARRAY_SIZE(allowed), allowed, a);
    const char *path = mp_obj_str_get_str(a[ARG_path].u_obj);
    if (path[0] != '/') mp_raise_ValueError(MP_ERROR_TEXT("path must be absolute"));
    qnx_rm_obj_t *r = mp_obj_malloc_with_finaliser(qnx_rm_obj_t, type);
    r->rm = qp_resmgr_create(path, a[ARG_mode].u_int,
        (a[ARG_events].u_bool ? QP_RM_EVENTS : 0) | (a[ARG_devctl].u_bool ? QP_RM_DEVCTL : 0));
    if (!r->rm) raise_errno(errno);
    return MP_OBJ_FROM_PTR(r);
}

static mp_obj_t rm_close(mp_obj_t self_in)
{
    qnx_rm_obj_t *r = MP_OBJ_TO_PTR(self_in);
    if (r->rm) { qp_resmgr_destroy(r->rm); r->rm = NULL; }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(rm_close_obj, rm_close);

static mp_obj_t rm_wait_impl(qnx_rm_obj_t *r, long long ns)
{
    if (!r->rm) mp_raise_ValueError(MP_ERROR_TEXT("resource manager is closed"));
    qp_request_t req;
    for (;;) {
        BLOCK_ENTER();
        int rc = qp_resmgr_wait(r->rm, &req, ns);
        int err = errno;
        BLOCK_EXIT();
        if (rc == 0) break;
        if (err == ETIMEDOUT) return mp_const_none;
        if (err == EINTR) { mp_handle_pending(true); continue; }
        raise_errno(err);
    }
    qnx_req_obj_t *q = mp_obj_malloc(qnx_req_obj_t, &qnx_req_type);
    q->owner = r;
    q->req = req;
    q->data = (req.kind == QP_REQ_WRITE || req.kind == QP_REQ_DEVCTL)
              ? mp_obj_new_bytes(req.data, req.len) : mp_const_empty_bytes;
    return MP_OBJ_FROM_PTR(q);
}

static mp_obj_t rm_wait(size_t n_args, const mp_obj_t *args)
{
    return rm_wait_impl(MP_OBJ_TO_PTR(args[0]), to_ns(n_args > 1 ? args[1] : mp_const_none));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rm_wait_obj, 1, 2, rm_wait);

static mp_obj_t rm_iternext(mp_obj_t self_in)
{
    qnx_rm_obj_t *r = MP_OBJ_TO_PTR(self_in);
    if (!r->rm) return MP_OBJ_STOP_ITERATION;
    return rm_wait_impl(r, -1);
}

static void rm_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest)
{
    qnx_rm_obj_t *r = MP_OBJ_TO_PTR(self_in);
    if (dest[0] == MP_OBJ_NULL && attr == MP_QSTR_open_count)
        dest[0] = MP_OBJ_NEW_SMALL_INT(r->rm ? qp_resmgr_open_count(r->rm) : 0);
    else dest[1] = MP_OBJ_SENTINEL;
}

static const mp_rom_map_elem_t rm_locals[] = {
    { MP_ROM_QSTR(MP_QSTR_wait), MP_ROM_PTR(&rm_wait_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&rm_close_obj) },
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&rm_close_obj) },
    { MP_ROM_QSTR(MP_QSTR___enter__), MP_ROM_PTR(&mp_identity_obj) },
    { MP_ROM_QSTR(MP_QSTR___exit__), MP_ROM_PTR(&ctx_exit_obj) },
};
static MP_DEFINE_CONST_DICT(rm_locals_dict, rm_locals);

static MP_DEFINE_CONST_OBJ_TYPE(qnx_rm_type, MP_QSTR_ResMgr, MP_TYPE_FLAG_ITER_IS_ITERNEXT,
    make_new, rm_make_new, attr, rm_attr, iter, rm_iternext, locals_dict, &rm_locals_dict);

static qp_resmgr_t *req_rm(qnx_req_obj_t *q)
{
    if (!q->owner->rm) mp_raise_ValueError(MP_ERROR_TEXT("resource manager is closed"));
    if (!q->req.pending) mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("request needs no reply or was already answered"));
    return q->owner->rm;
}

static void req_done(qnx_req_obj_t *q, int rc)
{
    q->req.pending = 0;
    if (rc == -1) {
        if (errno == ESRCH)
            return;                              /* client already gone */
        if (errno == ERANGE) {
            q->req.pending = 1;
            mp_raise_ValueError(MP_ERROR_TEXT("a write must accept at least 1 byte"));
        }
        if (errno == EINVAL)
            mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("request expired: answer it before waiting for the next one"));
        raise_errno(errno);
    }
}

/* read: reply(content)  write: reply(n=None)  devctl: reply(data=b'', ret=0) */
static mp_obj_t req_reply(size_t n_args, const mp_obj_t *args)
{
    qnx_req_obj_t *q = MP_OBJ_TO_PTR(args[0]);
    qp_resmgr_t *rm = req_rm(q);
    if (q->req.kind == QP_REQ_DEVCTL) {
        mp_buffer_info_t b = {0};
        if (n_args > 1 && args[1] != mp_const_none)
            mp_get_buffer_raise(args[1], &b, MP_BUFFER_READ);
        int ret = n_args > 2 ? mp_obj_get_int(args[2]) : 0;
        req_done(q, qp_req_reply_devctl(rm, &q->req, ret, b.buf, b.len));
    } else if (q->req.kind == QP_REQ_WRITE) {
        size_t n = n_args > 1 && args[1] != mp_const_none ? (size_t)mp_obj_get_int(args[1]) : q->req.len;
        req_done(q, qp_req_reply_written(rm, &q->req, n));
    } else {
        mp_buffer_info_t b = {0};
        if (n_args > 1)
            mp_get_buffer_raise(args[1], &b, MP_BUFFER_READ);   /* str and bytes both work */
        req_done(q, qp_req_reply_content(rm, &q->req, b.buf, b.len));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(req_reply_obj, 1, 3, req_reply);

static mp_obj_t req_reply_stream(mp_obj_t self_in, mp_obj_t data)
{
    qnx_req_obj_t *q = MP_OBJ_TO_PTR(self_in);
    qp_resmgr_t *rm = req_rm(q);
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    req_done(q, qp_req_reply_stream(rm, &q->req, b.buf, b.len));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(req_reply_stream_obj, req_reply_stream);

static mp_obj_t req_error(mp_obj_t self_in, mp_obj_t err)
{
    qnx_req_obj_t *q = MP_OBJ_TO_PTR(self_in);
    qp_resmgr_t *rm = req_rm(q);
    req_done(q, qp_req_error(rm, &q->req, mp_obj_get_int(err)));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(req_error_obj, req_error);

static void req_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest)
{
    qnx_req_obj_t *q = MP_OBJ_TO_PTR(self_in);
    if (dest[0] != MP_OBJ_NULL) return;
    switch (attr) {
    case MP_QSTR_kind: {
        static const qstr k[] = {MP_QSTR_none, MP_QSTR_read, MP_QSTR_write, MP_QSTR_open, MP_QSTR_close, MP_QSTR_devctl};
        dest[0] = MP_OBJ_NEW_QSTR(k[q->req.kind]);
        break;
    }
    case MP_QSTR_data: dest[0] = q->data; break;
    case MP_QSTR_text: {
        mp_buffer_info_t b;
        mp_get_buffer_raise(q->data, &b, MP_BUFFER_READ);
        dest[0] = mp_obj_new_str((const char *)b.buf, b.len);
        break;
    }
    case MP_QSTR_pid: dest[0] = mp_obj_new_int(q->req.pid); break;
    case MP_QSTR_nbytes: dest[0] = mp_obj_new_int_from_uint(q->req.nbytes); break;
    case MP_QSTR_dcmd: dest[0] = mp_obj_new_int_from_uint((unsigned)q->req.dcmd); break;
    case MP_QSTR_offset: dest[0] = mp_obj_new_int_from_ll(q->req.offset); break;
    case MP_QSTR_pending: dest[0] = mp_obj_new_bool(q->req.pending); break;
    default: dest[1] = MP_OBJ_SENTINEL;
    }
}

static const mp_rom_map_elem_t req_locals[] = {
    { MP_ROM_QSTR(MP_QSTR_reply), MP_ROM_PTR(&req_reply_obj) },
    { MP_ROM_QSTR(MP_QSTR_reply_stream), MP_ROM_PTR(&req_reply_stream_obj) },
    { MP_ROM_QSTR(MP_QSTR_error), MP_ROM_PTR(&req_error_obj) },
};
static MP_DEFINE_CONST_DICT(req_locals_dict, req_locals);

static MP_DEFINE_CONST_OBJ_TYPE(qnx_req_type, MP_QSTR_Request, MP_TYPE_FLAG_NONE,
    attr, req_attr, locals_dict, &req_locals_dict);

/* devctl(fd, dcmd, data=b'', size=None) -> (dev_info, bytes) */
static mp_obj_t qnx_devctl(size_t n_args, const mp_obj_t *args)
{
    int fd = mp_obj_get_int(args[0]);
    unsigned dcmd = (unsigned)mp_obj_get_int_truncated(args[1]);
    mp_buffer_info_t b = {0};
    if (n_args > 2 && args[2] != mp_const_none)
        mp_get_buffer_raise(args[2], &b, MP_BUFFER_READ);
    size_t n = b.len;
    if (n_args > 3 && args[3] != mp_const_none && (size_t)mp_obj_get_int(args[3]) > n)
        n = mp_obj_get_int(args[3]);
    vstr_t v;
    vstr_init_len(&v, n);
    memset(v.buf, 0, n);
    if (b.len) memcpy(v.buf, b.buf, b.len);
    int info = 0;
    BLOCK_ENTER();
    int rc = devctl(fd, (int)dcmd, n ? v.buf : NULL, n, &info);
    BLOCK_EXIT();
    if (rc != EOK) {
        vstr_clear(&v);
        if (rc == EINTR) mp_handle_pending(true);
        raise_errno(rc);
    }
    mp_obj_t t[2] = { mp_obj_new_int(info), mp_obj_new_bytes_from_vstr(&v) };
    return mp_obj_new_tuple(2, t);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(qnx_devctl_obj, 2, 4, qnx_devctl);

/* ------------------------------------------------------------------ */
static const mp_rom_map_elem_t qnx_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_qnx) },
    { MP_ROM_QSTR(MP_QSTR_Channel), MP_ROM_PTR(&qnx_chan_type) },
    { MP_ROM_QSTR(MP_QSTR_Message), MP_ROM_PTR(&qnx_msg_type) },
    { MP_ROM_QSTR(MP_QSTR_Pulse), MP_ROM_PTR(&qnx_pulse_type) },
    { MP_ROM_QSTR(MP_QSTR_Connection), MP_ROM_PTR(&qnx_conn_type) },
    { MP_ROM_QSTR(MP_QSTR_ResMgr), MP_ROM_PTR(&qnx_rm_type) },
    { MP_ROM_QSTR(MP_QSTR_Request), MP_ROM_PTR(&qnx_req_type) },
    { MP_ROM_QSTR(MP_QSTR_open), MP_ROM_PTR(&qnx_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&qnx_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_devctl), MP_ROM_PTR(&qnx_devctl_obj) },
    { MP_ROM_QSTR(MP_QSTR_DEVDIR_NONE), MP_ROM_INT(0) },
    { MP_ROM_QSTR(MP_QSTR_DEVDIR_TO), MP_ROM_INT(0x80000000u) },
    { MP_ROM_QSTR(MP_QSTR_DEVDIR_FROM), MP_ROM_INT(0x40000000) },
    { MP_ROM_QSTR(MP_QSTR_DEVDIR_TOFROM), MP_ROM_INT(0xC0000000u) },
};
static MP_DEFINE_CONST_DICT(qnx_module_globals, qnx_module_globals_table);

const mp_obj_module_t qnx_user_cmodule = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&qnx_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_qnx, qnx_user_cmodule);
