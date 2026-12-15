/*
 * qnxpy - QNX Neutrino message passing and resource managers for CPython.
 *
 * Every blocking kernel call runs with the GIL released, so other Python
 * threads keep running while a server is RECEIVE-blocked or a client is
 * REPLY-blocked. Signals (Ctrl-C) interrupt the call and raise as usual.
 *
 * Copyright (c) 2026 qnxpy contributors. SPDX-License-Identifier: Apache-2.0
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <structmember.h>

#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <devctl.h>
#include <sys/syspage.h>

#include "qnxpy_core.h"

#define QNXPY_VERSION "0.1.0"

static PyTypeObject ChannelType, MessageType, PulseType, ConnectionType, ResMgrType, RequestType;

static long long timeout_to_ns(PyObject *t, int *ok)
{
    *ok = 1;
    if (t == NULL || t == Py_None)
        return -1;
    double s = PyFloat_AsDouble(t);
    if (s == -1.0 && PyErr_Occurred()) { *ok = 0; return 0; }
    if (s < 0) s = 0;
    return (long long)(s * 1e9);
}

#define arm_timeout qp_arm_timeout

/* ------------------------------------------------------------------ */
/* Pulse                                                               */
/* ------------------------------------------------------------------ */
typedef struct { PyObject_HEAD int code; int value; int scoid; } PulseObject;

static PyMemberDef Pulse_members[] = {
    {"code",  Py_T_INT, offsetof(PulseObject, code),  Py_READONLY, "pulse code (0..127 for user pulses)"},
    {"value", Py_T_INT, offsetof(PulseObject, value), Py_READONLY, "32-bit pulse value"},
    {"scoid", Py_T_INT, offsetof(PulseObject, scoid), Py_READONLY, "server connection id of the sender"},
    {NULL}
};

static PyObject *Pulse_repr(PulseObject *p)
{ return PyUnicode_FromFormat("<qnxpy.Pulse code=%d value=%d>", p->code, p->value); }

static PyTypeObject PulseType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "qnxpy.Pulse", .tp_basicsize = sizeof(PulseObject),
    .tp_flags = Py_TPFLAGS_DEFAULT, .tp_members = Pulse_members,
    .tp_repr = (reprfunc)Pulse_repr,
    .tp_doc = "A pulse: a tiny non-blocking notification (code + 32-bit value).",
};

/* ------------------------------------------------------------------ */
/* Message (received, awaiting reply)                                  */
/* ------------------------------------------------------------------ */
struct ChannelObject;

typedef struct MessageObject {
    PyObject_HEAD
    int rcvid;
    int pid;
    int scoid;
    int replied;
    int gone;                                 /* sender unblocked/disconnected */
    PyObject *data;
    struct ChannelObject *ch;                 /* strong ref while outstanding */
    struct MessageObject *prev, *next;        /* channel's outstanding list */
} MessageObject;

typedef struct ChannelObject {
    PyObject_HEAD
    int chid;
    name_attach_t *att;
    PyObject *name;
    MessageObject *outstanding;               /* received, not yet answered */
} ChannelObject;

/* Mark a message answered and drop it from its channel's outstanding list. */
static void msg_settle(MessageObject *m)
{
    m->replied = 1;
    if (m->ch) {
        if (m->prev) m->prev->next = m->next; else m->ch->outstanding = m->next;
        if (m->next) m->next->prev = m->prev;
        m->prev = m->next = NULL;
        ChannelObject *ch = m->ch;
        m->ch = NULL;
        Py_DECREF((PyObject *)ch);
    }
}

static void Message_dealloc(MessageObject *m)
{
    if (!m->replied && m->rcvid > 0)
        MsgError(m->rcvid, EIO);     /* never leave a sender blocked forever */
    msg_settle(m);
    Py_XDECREF(m->data);
    Py_TYPE(m)->tp_free((PyObject *)m);
}

/* Nanoseconds since a ClockCycles() stamp: tells a timeout from a signal. */
static long long elapsed_ns(uint64_t t0)
{
    uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    return (long long)((double)(ClockCycles() - t0) * 1e9 / (double)cps);
}

static int check_unreplied(MessageObject *m)
{
    if (m->replied) {
        PyErr_SetString(PyExc_RuntimeError,
                        "message was already answered (or its sender was unblocked/disconnected)");
        return 0;
    }
    return 1;
}

/* MsgReply/MsgError result: True if delivered, False if the sender is gone. */
static PyObject *reply_result(int r, int err)
{
    if (r != -1) Py_RETURN_TRUE;
    if (err == ESRCH) Py_RETURN_FALSE;        /* client died, timed out or was signalled */
    errno = err;
    return PyErr_SetFromErrno(PyExc_OSError);
}

static PyObject *Message_reply(MessageObject *m, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"data", "status", NULL};
    Py_buffer b = {0};
    PyObject *st = Py_None;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "|y*O", kwl, &b, &st))
        return NULL;
    if (m->gone) { PyBuffer_Release(&b); Py_RETURN_FALSE; }
    if (!check_unreplied(m)) { PyBuffer_Release(&b); return NULL; }
    long status = st == Py_None ? (long)b.len : PyLong_AsLong(st);
    if (status == -1 && PyErr_Occurred()) { PyBuffer_Release(&b); return NULL; }
    int r, err = 0;
    PyObject *ch = (PyObject *)m->ch;      /* the channel must outlive the reply */
    Py_XINCREF(ch);
    msg_settle(m);
    Py_BEGIN_ALLOW_THREADS
    r = MsgReply(m->rcvid, status, b.buf, b.len);
    if (r == -1) err = errno;
    Py_END_ALLOW_THREADS
    Py_XDECREF(ch);
    PyBuffer_Release(&b);
    return reply_result(r, err);
}

static PyObject *Message_error(MessageObject *m, PyObject *arg)
{
    int e = PyLong_AsLong(arg);
    if (e == -1 && PyErr_Occurred()) return NULL;
    if (m->gone) Py_RETURN_FALSE;
    if (!check_unreplied(m)) return NULL;
    PyObject *ch = (PyObject *)m->ch;
    Py_XINCREF(ch);
    msg_settle(m);
    int r = MsgError(m->rcvid, e);
    int err = r == -1 ? errno : 0;
    Py_XDECREF(ch);
    return reply_result(r, err);
}

static PyObject *Message_get_type(MessageObject *m, void *c)
{
    Py_ssize_t n = PyBytes_GET_SIZE(m->data);
    if (n < 2) Py_RETURN_NONE;
    uint16_t t;
    memcpy(&t, PyBytes_AS_STRING(m->data), 2);
    return PyLong_FromLong(t);
}

static PyObject *Message_repr(MessageObject *m)
{
    return PyUnicode_FromFormat("<qnxpy.Message from pid %d, %zd bytes%s>", m->pid,
                                PyBytes_GET_SIZE(m->data), m->replied ? ", replied" : "");
}

static PyMethodDef Message_methods[] = {
    {"reply", (PyCFunction)(void (*)(void))Message_reply, METH_VARARGS | METH_KEYWORDS,
     "reply(data=b'', status=None) -> bool\nUnblock the sender with `data`. MsgSend() returns `status`\n(default: len(data)). Returns False if the sender is already gone."},
    {"error", (PyCFunction)Message_error, METH_O,
     "error(errno) -> bool\nUnblock the sender with an error; its MsgSend() fails with that errno."},
    {NULL}
};
static PyMemberDef Message_members[] = {
    {"rcvid",   Py_T_INT, offsetof(MessageObject, rcvid),   Py_READONLY, "receive id"},
    {"pid",     Py_T_INT, offsetof(MessageObject, pid),     Py_READONLY, "sender process id"},
    {"data",    Py_T_OBJECT_EX, offsetof(MessageObject, data), Py_READONLY, "message bytes"},
    {"replied", Py_T_BOOL, offsetof(MessageObject, replied), Py_READONLY, "True once answered"},
    {NULL}
};
static PyGetSetDef Message_getset[] = {
    {"type", (getter)Message_get_type, NULL, "first 16 bits of the message (conventional type field)", NULL},
    {NULL}
};
static PyTypeObject MessageType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "qnxpy.Message", .tp_basicsize = sizeof(MessageObject),
    .tp_flags = Py_TPFLAGS_DEFAULT, .tp_dealloc = (destructor)Message_dealloc,
    .tp_methods = Message_methods, .tp_members = Message_members, .tp_getset = Message_getset,
    .tp_repr = (reprfunc)Message_repr,
    .tp_doc = "A received message. The sender is REPLY-blocked until you call reply() or error().\n"
              "If the object is garbage-collected unanswered, the sender gets EIO.",
};

/* ------------------------------------------------------------------ */
/* Channel                                                             */
/* ------------------------------------------------------------------ */
static int Channel_init(ChannelObject *c, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"name", NULL};
    const char *name = NULL;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "|z", kwl, &name))
        return -1;
    if (c->att || c->chid > 0 || c->name) { PyErr_SetString(PyExc_RuntimeError, "Channel already initialised"); return -1; }
    c->chid = -1;
    if (name) {
        Py_BEGIN_ALLOW_THREADS
        c->att = name_attach(NULL, name, 0);
        Py_END_ALLOW_THREADS
        if (!c->att) { PyErr_SetFromErrno(PyExc_OSError); return -1; }
        c->chid = c->att->chid;
        c->name = PyUnicode_FromString(name);
    } else {
        c->chid = ChannelCreate(_NTO_CHF_DISCONNECT | _NTO_CHF_UNBLOCK);
        if (c->chid == -1) { PyErr_SetFromErrno(PyExc_OSError); return -1; }
        c->name = Py_None; Py_INCREF(Py_None);
    }
    return 0;
}

static void channel_close(ChannelObject *c)
{
    /* Fail unanswered messages now: once the channel is gone their rcvids may
     * belong to another channel's senders. msg_settle drops each message's
     * reference to us, so keep ourselves alive while walking the list. */
    if (c->outstanding) {
        Py_INCREF((PyObject *)c);
        while (c->outstanding) {
            MessageObject *o = c->outstanding;
            MsgError(o->rcvid, EIO);
            o->gone = 1;
            msg_settle(o);
        }
        Py_DECREF((PyObject *)c);
    }
    if (c->att) { name_detach(c->att, 0); c->att = NULL; c->chid = -1; }
    else if (c->chid != -1) { ChannelDestroy(c->chid); c->chid = -1; }
}

static PyObject *Channel_new(PyTypeObject *t, PyObject *a, PyObject *k)
{
    ChannelObject *c = (ChannelObject *)t->tp_alloc(t, 0);
    if (c) c->chid = -1;                    /* never ChannelDestroy(0) on a failed __init__ */
    return (PyObject *)c;
}

static void Channel_dealloc(ChannelObject *c)
{
    channel_close(c);
    Py_XDECREF(c->name);
    Py_TYPE(c)->tp_free((PyObject *)c);
}

static PyObject *Channel_receive(ChannelObject *c, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"timeout", "bufsize", NULL};
    PyObject *to = Py_None;
    Py_ssize_t bufsize = 4096;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "|On", kwl, &to, &bufsize))
        return NULL;
    if (c->chid == -1) { PyErr_SetString(PyExc_ValueError, "channel is closed"); return NULL; }
    int ok; long long ns = timeout_to_ns(to, &ok);
    if (!ok) return NULL;
    if (bufsize < (Py_ssize_t)sizeof(struct _pulse)) bufsize = sizeof(struct _pulse);

    char *buf = PyMem_RawMalloc(bufsize);
    if (!buf) return PyErr_NoMemory();
    uint64_t t0 = ClockCycles();

    for (;;) {
        struct _msg_info info;
        int rcvid, err = 0;
        /* Internal pulses, filtered messages and signals loop back here:
         * arm only what is left of the caller's timeout. */
        long long left = ns;
        if (ns >= 0) { long long el = elapsed_ns(t0); left = el >= ns ? 0 : ns - el; }
        Py_BEGIN_ALLOW_THREADS
        arm_timeout(left, _NTO_TIMEOUT_RECEIVE);
        rcvid = MsgReceive(c->chid, buf, bufsize, &info);
        if (rcvid == -1) err = errno;
        Py_END_ALLOW_THREADS

        if (rcvid == -1) {
            if (err == ETIMEDOUT) { PyMem_RawFree(buf); Py_RETURN_NONE; }
            if (c->chid == -1) { PyMem_RawFree(buf); Py_RETURN_NONE; }   /* closed by another thread */
            if (err == EINTR) {
                if (PyErr_CheckSignals() < 0) { PyMem_RawFree(buf); return NULL; }
                continue;
            }
            PyMem_RawFree(buf);
            errno = err;
            return PyErr_SetFromErrno(PyExc_OSError);
        }

        if (rcvid == 0) {                       /* pulse */
            struct _pulse *p = (struct _pulse *)buf;
            if (p->code == _PULSE_CODE_UNBLOCK) {
                /* A REPLY-blocked sender hit its timeout or got a signal:
                 * release it with EINTR and settle its Message. */
                for (MessageObject *o = c->outstanding; o; o = o->next)
                    if (o->rcvid == p->value.sival_int) {
                        MsgError(o->rcvid, EINTR);
                        o->gone = 1;
                        msg_settle(o);
                        break;
                    }
                continue;
            }
            if (p->code == _PULSE_CODE_DISCONNECT) {
                /* Its rcvids may be reused: settle that client's messages first. */
                for (MessageObject *o = c->outstanding, *nx; o; o = nx) {
                    nx = o->next;
                    if (o->scoid == p->scoid) { o->gone = 1; msg_settle(o); }
                }
                ConnectDetach(p->scoid);
                continue;
            }
            if (p->code < 0) continue;          /* other kernel pulses: not for the user */
            PulseObject *po = PyObject_New(PulseObject, &PulseType);
            if (po) { po->code = p->code; po->value = p->value.sival_int; po->scoid = p->scoid; }
            PyMem_RawFree(buf);
            return (PyObject *)po;
        }

        /* name_open() sends an _IO_CONNECT first; accept it transparently.
         * Only on named channels, so user payloads are never misread. */
        if (c->att && info.msglen >= (ssize_t)sizeof(struct _io_connect)) {
            uint16_t t; memcpy(&t, buf, 2);
            if (t == _IO_CONNECT) { MsgReply(rcvid, EOK, NULL, 0); continue; }
            if (t > _IO_CONNECT && t <= _IO_MAX) { MsgError(rcvid, ENOSYS); continue; }
        }

        PyObject *data = PyBytes_FromStringAndSize(NULL, info.srcmsglen);
        if (!data) { MsgError(rcvid, ENOMEM); PyMem_RawFree(buf); return NULL; }
        size_t got = (size_t)info.msglen < (size_t)bufsize ? (size_t)info.msglen : (size_t)bufsize;
        memcpy(PyBytes_AS_STRING(data), buf, got);
        if ((size_t)info.srcmsglen > got) {
            ssize_t r = MsgRead(rcvid, PyBytes_AS_STRING(data) + got, info.srcmsglen - got, got);
            if (r < 0) { MsgError(rcvid, errno); Py_DECREF(data); PyMem_RawFree(buf); return PyErr_SetFromErrno(PyExc_OSError); }
        }
        PyMem_RawFree(buf);
        MessageObject *m = PyObject_New(MessageObject, &MessageType);
        if (!m) { MsgError(rcvid, ENOMEM); Py_DECREF(data); return NULL; }
        m->rcvid = rcvid; m->pid = info.pid; m->scoid = info.scoid; m->replied = 0; m->gone = 0; m->data = data;
        m->ch = c; Py_INCREF((PyObject *)c);
        m->prev = NULL; m->next = c->outstanding;
        if (c->outstanding) c->outstanding->prev = m;
        c->outstanding = m;
        return (PyObject *)m;
    }
}

static PyObject *Channel_close(ChannelObject *c, PyObject *u) { channel_close(c); Py_RETURN_NONE; }
static PyObject *Channel_enter(PyObject *s, PyObject *u) { Py_INCREF(s); return s; }
static PyObject *Channel_exit(ChannelObject *c, PyObject *a) { channel_close(c); Py_RETURN_FALSE; }
static PyObject *Channel_iter(PyObject *s) { Py_INCREF(s); return s; }
static PyObject *Channel_next(ChannelObject *c)
{
    if (c->chid == -1) return NULL;               /* StopIteration */
    PyObject *e = PyTuple_New(0);
    if (!e) return NULL;
    PyObject *r = Channel_receive(c, e, NULL);
    Py_DECREF(e);
    if (r == Py_None && c->chid == -1) { Py_DECREF(r); return NULL; }   /* closed -> StopIteration */
    return r;
}

static PyMethodDef Channel_methods[] = {
    {"receive", (PyCFunction)(void (*)(void))Channel_receive, METH_VARARGS | METH_KEYWORDS,
     "receive(timeout=None, bufsize=4096) -> Message | Pulse | None\n"
     "Block (GIL released) until a message or pulse arrives. Returns None on timeout\n"
     "or if another thread closes the channel (a `for m in ch` loop then just ends)."},
    {"close", (PyCFunction)Channel_close, METH_NOARGS, "Destroy the channel (or detach the name)."},
    {"__enter__", Channel_enter, METH_NOARGS, NULL},
    {"__exit__", (PyCFunction)Channel_exit, METH_VARARGS, NULL},
    {NULL}
};
static PyMemberDef Channel_members[] = {
    {"chid", Py_T_INT, offsetof(ChannelObject, chid), Py_READONLY, "channel id"},
    {"name", Py_T_OBJECT_EX, offsetof(ChannelObject, name), Py_READONLY, "attached name, or None"},
    {NULL}
};
static PyTypeObject ChannelType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "qnxpy.Channel", .tp_basicsize = sizeof(ChannelObject),
    .tp_flags = Py_TPFLAGS_DEFAULT, .tp_new = Channel_new,
    .tp_init = (initproc)Channel_init, .tp_dealloc = (destructor)Channel_dealloc,
    .tp_methods = Channel_methods, .tp_members = Channel_members,
    .tp_iter = Channel_iter, .tp_iternext = (iternextfunc)Channel_next,
    .tp_doc = "Channel(name=None)\n\nA QNX channel. With `name`, it is registered via name_attach() so\n"
              "C clients can find it with name_open(name). Iterate to receive forever.",
};

/* ------------------------------------------------------------------ */
/* Connection                                                          */
/* ------------------------------------------------------------------ */
typedef struct { PyObject_HEAD int coid; int named; } ConnectionObject;

static void conn_close(ConnectionObject *c)
{
    if (c->coid != -1) {
        if (c->named) name_close(c->coid); else ConnectDetach(c->coid);
        c->coid = -1;
    }
}
static void Connection_dealloc(ConnectionObject *c) { conn_close(c); Py_TYPE(c)->tp_free((PyObject *)c); }

static PyObject *Connection_send(ConnectionObject *c, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"data", "reply_size", "timeout", "raw", NULL};
    Py_buffer b;
    Py_ssize_t rsz = 4096;
    PyObject *to = Py_None;
    int raw = 0;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "y*|nOp", kwl, &b, &rsz, &to, &raw))
        return NULL;
    if (rsz < 0) { PyBuffer_Release(&b); PyErr_SetString(PyExc_ValueError, "reply_size must be >= 0"); return NULL; }
    if (c->coid == -1) { PyBuffer_Release(&b); PyErr_SetString(PyExc_ValueError, "connection is closed"); return NULL; }
    int ok; long long ns = timeout_to_ns(to, &ok);
    if (!ok) { PyBuffer_Release(&b); return NULL; }
    PyObject *out = PyBytes_FromStringAndSize(NULL, rsz);
    if (!out) { PyBuffer_Release(&b); return NULL; }
    long st; int err = 0;
    uint64_t t0 = ClockCycles();
    Py_BEGIN_ALLOW_THREADS
    arm_timeout(ns, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY);
    st = MsgSend(c->coid, b.buf, b.len, PyBytes_AS_STRING(out), rsz);
    if (st == -1) err = errno;
    Py_END_ALLOW_THREADS
    PyBuffer_Release(&b);
    if (st == -1) {
        Py_DECREF(out);
        if (err == EINTR && PyErr_CheckSignals() < 0) return NULL;
        /* With a timeout armed, a server that honours the unblock pulse
         * answers EINTR: report that as the timeout it is. */
        if (err == EINTR && ns >= 0 && elapsed_ns(t0) >= ns - ns / 20) err = ETIMEDOUT;
        errno = err;
        return PyErr_SetFromErrno(err == ETIMEDOUT ? PyExc_TimeoutError : PyExc_OSError);
    }
    if (raw) {                                /* C servers usually reply EOK + data */
        PyObject *t = Py_BuildValue("(lN)", st, out);
        return t;
    }
    Py_ssize_t n = st < 0 ? 0 : (st < rsz ? st : rsz);
    if (n < rsz && _PyBytes_Resize(&out, n) < 0) return NULL;
    return out;
}

static PyObject *Connection_pulse(ConnectionObject *c, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"code", "value", "priority", NULL};
    int code, value = 0, prio = -1;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "i|ii", kwl, &code, &value, &prio))
        return NULL;
    if (code < _PULSE_CODE_MINAVAIL || code > _PULSE_CODE_MAXAVAIL) {
        PyErr_Format(PyExc_ValueError, "pulse code must be %d..%d", _PULSE_CODE_MINAVAIL, _PULSE_CODE_MAXAVAIL);
        return NULL;
    }
    if (MsgSendPulse(c->coid, prio, code, value) == -1)
        return PyErr_SetFromErrno(PyExc_OSError);
    Py_RETURN_NONE;
}

static PyObject *Connection_close(ConnectionObject *c, PyObject *u) { conn_close(c); Py_RETURN_NONE; }
static PyObject *Connection_exit(ConnectionObject *c, PyObject *a) { conn_close(c); Py_RETURN_FALSE; }

static PyMethodDef Connection_methods[] = {
    {"send", (PyCFunction)(void (*)(void))Connection_send, METH_VARARGS | METH_KEYWORDS,
     "send(data, reply_size=4096, timeout=None, raw=False) -> bytes | (status, bytes)\n"
     "MsgSend(): block (GIL released) until the server replies. Returns the reply,\n"
     "truncated to the server's status value (qnxpy servers reply with status=len).\n"
     "raw=True returns (status, full reply buffer) - use it for C servers that reply EOK."},
    {"pulse", (PyCFunction)(void (*)(void))Connection_pulse, METH_VARARGS | METH_KEYWORDS,
     "pulse(code, value=0, priority=-1)\nSend a non-blocking pulse (code 0..127)."},
    {"close", (PyCFunction)Connection_close, METH_NOARGS, "Close the connection."},
    {"__enter__", Channel_enter, METH_NOARGS, NULL},
    {"__exit__", (PyCFunction)Connection_exit, METH_VARARGS, NULL},
    {NULL}
};
static PyMemberDef Connection_members[] = {
    {"coid", Py_T_INT, offsetof(ConnectionObject, coid), Py_READONLY, "connection id"},
    {NULL}
};
static PyTypeObject ConnectionType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "qnxpy.Connection", .tp_basicsize = sizeof(ConnectionObject),
    .tp_flags = Py_TPFLAGS_DEFAULT, .tp_dealloc = (destructor)Connection_dealloc,
    .tp_methods = Connection_methods, .tp_members = Connection_members,
    .tp_doc = "A client connection to a channel. Create with qnxpy.connect() or qnxpy.open().",
};

static PyObject *new_conn(int coid, int named)
{
    ConnectionObject *c = PyObject_New(ConnectionObject, &ConnectionType);
    if (!c) { if (named) name_close(coid); else ConnectDetach(coid); return NULL; }
    c->coid = coid; c->named = named;
    return (PyObject *)c;
}

static PyObject *mod_connect(PyObject *m, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"pid", "chid", "nd", NULL};
    int pid, chid, nd = 0;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "ii|i", kwl, &pid, &chid, &nd))
        return NULL;
    int coid = ConnectAttach(nd, pid, chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) return PyErr_SetFromErrno(PyExc_OSError);
    return new_conn(coid, 0);
}

static PyObject *mod_open(PyObject *m, PyObject *args)
{
    const char *name;
    if (!PyArg_ParseTuple(args, "s", &name)) return NULL;
    int coid;
    Py_BEGIN_ALLOW_THREADS
    coid = name_open(name, 0);
    Py_END_ALLOW_THREADS
    if (coid == -1) return PyErr_SetFromErrnoWithFilename(PyExc_OSError, name);
    return new_conn(coid, 1);
}

/* ------------------------------------------------------------------ */
/* ResMgr + Request                                                    */
/* ------------------------------------------------------------------ */
typedef struct {
    PyObject_HEAD
    qp_resmgr_t *rm;
    PyObject *path;
    int busy;          /* a thread is inside wait(); core is single-threaded */
} ResMgrObject;

typedef struct {
    PyObject_HEAD
    ResMgrObject *owner;
    qp_request_t req;
    PyObject *data;
} RequestObject;

static int ResMgr_init(ResMgrObject *r, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"path", "mode", "events", "devctl", NULL};
    const char *path;
    int mode = 0666, events = 0, dc = 0;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "s|ipp", kwl, &path, &mode, &events, &dc))
        return -1;
    if (r->rm) { PyErr_SetString(PyExc_RuntimeError, "ResMgr already initialised"); return -1; }
    if (path[0] != '/') { PyErr_SetString(PyExc_ValueError, "path must be absolute, e.g. '/dev/sensor'"); return -1; }
    Py_BEGIN_ALLOW_THREADS
    r->rm = qp_resmgr_create(path, mode, (events ? QP_RM_EVENTS : 0) | (dc ? QP_RM_DEVCTL : 0));
    Py_END_ALLOW_THREADS
    if (!r->rm) {
        int e = errno;
        errno = e;
        PyErr_SetFromErrnoWithFilename(PyExc_OSError, path);
        if (e == EPERM)
            PyErr_SetString(PyExc_PermissionError,
                            "resmgr_attach failed: needs the PROCMGR_AID_PATHSPACE ability (run as root)");
        return -1;
    }
    r->path = PyUnicode_FromString(path);
    return 0;
}

static void ResMgr_dealloc(ResMgrObject *r)
{
    qp_resmgr_destroy(r->rm);
    Py_XDECREF(r->path);
    Py_TYPE(r)->tp_free((PyObject *)r);
}

static PyObject *ResMgr_wait(ResMgrObject *r, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"timeout", NULL};
    PyObject *to = Py_None;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "|O", kwl, &to)) return NULL;
    if (!r->rm) { PyErr_SetString(PyExc_ValueError, "resource manager is closed"); return NULL; }
    if (r->busy) { PyErr_SetString(PyExc_RuntimeError, "ResMgr.wait() is already running in another thread"); return NULL; }
    int ok; long long ns = timeout_to_ns(to, &ok);
    if (!ok) return NULL;
    qp_request_t req;
    for (;;) {
        int rc, err = 0;
        r->busy = 1;
        Py_BEGIN_ALLOW_THREADS
        rc = qp_resmgr_wait(r->rm, &req, ns);
        if (rc) err = errno;
        Py_END_ALLOW_THREADS
        r->busy = 0;
        if (rc == 0) break;
        if (err == ETIMEDOUT) Py_RETURN_NONE;
        if (err == EINTR) { if (PyErr_CheckSignals() < 0) return NULL; continue; }
        errno = err;
        return PyErr_SetFromErrno(PyExc_OSError);
    }
    RequestObject *q = PyObject_New(RequestObject, &RequestType);
    if (!q) return NULL;
    q->req = req;
    q->owner = r; Py_INCREF(r);
    q->data = (req.kind == QP_REQ_WRITE || req.kind == QP_REQ_DEVCTL)
              ? PyBytes_FromStringAndSize(req.data, req.len) : PyBytes_FromStringAndSize("", 0);
    if (!q->data) { Py_DECREF(q); return NULL; }
    return (PyObject *)q;
}

static int resmgr_close(ResMgrObject *r)
{
    if (r->rm && r->busy) {
        PyErr_SetString(PyExc_RuntimeError,
                        "ResMgr.close(): another thread is inside wait(); stop that loop first");
        return -1;
    }
    if (r->rm) { qp_resmgr_destroy(r->rm); r->rm = NULL; }
    return 0;
}
static PyObject *ResMgr_close(ResMgrObject *r, PyObject *u) { if (resmgr_close(r)) return NULL; Py_RETURN_NONE; }
static PyObject *ResMgr_exit(ResMgrObject *r, PyObject *a) { if (resmgr_close(r)) return NULL; Py_RETURN_FALSE; }
static PyObject *ResMgr_next(ResMgrObject *r)
{
    if (!r->rm) return NULL;
    PyObject *e = PyTuple_New(0);
    if (!e) return NULL;
    PyObject *q = ResMgr_wait(r, e, NULL);
    Py_DECREF(e);
    return q;
}
static PyObject *ResMgr_get_open_count(ResMgrObject *r, void *c)
{ return PyLong_FromLong(r->rm ? qp_resmgr_open_count(r->rm) : 0); }

static PyMethodDef ResMgr_methods[] = {
    {"wait", (PyCFunction)(void (*)(void))ResMgr_wait, METH_VARARGS | METH_KEYWORDS,
     "wait(timeout=None) -> Request | None\nBlock (GIL released) for the next read/write. None on timeout."},
    {"close", (PyCFunction)ResMgr_close, METH_NOARGS, "Detach the path."},
    {"__enter__", Channel_enter, METH_NOARGS, NULL},
    {"__exit__", (PyCFunction)ResMgr_exit, METH_VARARGS, NULL},
    {NULL}
};
static PyMemberDef ResMgr_members[] = {
    {"path", Py_T_OBJECT_EX, offsetof(ResMgrObject, path), Py_READONLY, "registered path"},
    {NULL}
};
static PyGetSetDef ResMgr_getset[] = {
    {"open_count", (getter)ResMgr_get_open_count, NULL, "number of open client fds", NULL},
    {NULL}
};
static PyTypeObject ResMgrType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "qnxpy.ResMgr", .tp_basicsize = sizeof(ResMgrObject),
    .tp_flags = Py_TPFLAGS_DEFAULT, .tp_new = PyType_GenericNew,
    .tp_init = (initproc)ResMgr_init, .tp_dealloc = (destructor)ResMgr_dealloc,
    .tp_methods = ResMgr_methods, .tp_members = ResMgr_members, .tp_getset = ResMgr_getset,
    .tp_iter = Channel_iter, .tp_iternext = (iternextfunc)ResMgr_next,
    .tp_doc = "ResMgr(path, mode=0o666, events=False)\n\n"
              "Own a pathname (e.g. '/dev/sensor'). open/close/stat/lseek are handled in C;\n"
              "read() and write() calls arrive here as Request objects. The client stays blocked\n"
              "until you answer, so `for req in ResMgr(...)` is the whole driver loop.\n"
              "With events=True you also get informational 'open' and 'close' requests.",
};

/* Request */
static void Request_dealloc(RequestObject *q)
{
    if (q->owner && q->owner->rm && !q->owner->busy && q->req.pending)
        qp_req_error(q->owner->rm, &q->req, EIO);
    Py_XDECREF(q->owner);
    Py_XDECREF(q->data);
    Py_TYPE(q)->tp_free((PyObject *)q);
}

static qp_resmgr_t *req_rm(RequestObject *q)
{
    if (!q->owner || !q->owner->rm) { PyErr_SetString(PyExc_ValueError, "resource manager is closed"); return NULL; }
    if (q->req.pending && q->owner->busy) {
        PyErr_SetString(PyExc_RuntimeError, "request expired: answer it before waiting for the next one");
        return NULL;
    }
    if (!q->req.pending) {
        PyErr_SetString(PyExc_RuntimeError,
            q->req.kind == QP_REQ_OPEN || q->req.kind == QP_REQ_CLOSE
                ? "open/close events are informational and need no reply"
                : "request was already answered (or expired: answer before waiting for the next one)");
        return NULL;
    }
    return q->owner->rm;
}

static PyObject *req_done(RequestObject *q, int rc)
{
    q->req.pending = 0;
    if (rc == -1) {
        if (errno == EINVAL) {
            PyErr_SetString(PyExc_RuntimeError, "request expired: answer it before waiting for the next one");
            return NULL;
        }
        if (errno == ERANGE) {
            q->req.pending = 1;                 /* still answerable */
            PyErr_SetString(PyExc_ValueError, "a write must accept at least 1 byte (use error() to refuse it)");
            return NULL;
        }
        if (errno == ESRCH) Py_RETURN_FALSE;    /* client already gone */
        return PyErr_SetFromErrno(PyExc_OSError);
    }
    Py_RETURN_NONE;
}

static PyObject *Request_reply(RequestObject *q, PyObject *args, PyObject *kw)
{
    PyObject *o = NULL;
    int ret = 0;
    static char *kwl[] = {"data", "ret", NULL};
    if (!PyArg_ParseTupleAndKeywords(args, kw, "|Oi", kwl, &o, &ret)) return NULL;

    /* Convert arguments first: __index__/__buffer__ may run Python code (and
     * switch threads), so the request is checked only right before replying. */
    if (q->req.kind == QP_REQ_WRITE) {
        Py_ssize_t n = q->req.len;
        if (o && o != Py_None) {
            n = PyLong_AsSsize_t(o);
            if (n == -1 && PyErr_Occurred()) {
                PyErr_SetString(PyExc_TypeError, "for a write, reply() takes the number of bytes consumed (default: all)");
                return NULL;
            }
        }
        qp_resmgr_t *rm = req_rm(q);
        if (!rm) return NULL;
        return req_done(q, qp_req_reply_written(rm, &q->req, n < 0 ? 0 : (size_t)n));
    }

    Py_buffer b = {0};
    PyObject *enc = NULL;
    if (o && PyUnicode_Check(o)) { o = enc = PyUnicode_AsUTF8String(o); if (!o) return NULL; }
    if (o && o != Py_None && PyObject_GetBuffer(o, &b, PyBUF_SIMPLE) < 0) { Py_XDECREF(enc); return NULL; }
    PyObject *res = NULL;
    qp_resmgr_t *rm = req_rm(q);
    if (rm) {
        int rc = q->req.kind == QP_REQ_DEVCTL
               ? qp_req_reply_devctl(rm, &q->req, ret, b.buf, b.buf ? (size_t)b.len : 0)
               : qp_req_reply_content(rm, &q->req, b.buf, b.buf ? (size_t)b.len : 0);
        res = req_done(q, rc);
    }
    if (b.buf) PyBuffer_Release(&b);
    Py_XDECREF(enc);
    return res;
}

static PyObject *Request_reply_stream(RequestObject *q, PyObject *args)
{
    Py_buffer b;
    if (!PyArg_ParseTuple(args, "y*", &b)) return NULL;
    qp_resmgr_t *rm = req_rm(q);             /* after conversion, see reply() */
    if (!rm) { PyBuffer_Release(&b); return NULL; }
    int rc = qp_req_reply_stream(rm, &q->req, b.buf, b.len);
    PyBuffer_Release(&b);
    return req_done(q, rc);
}

static PyObject *Request_error(RequestObject *q, PyObject *arg)
{
    int e = PyLong_AsLong(arg);
    if (e == -1 && PyErr_Occurred()) return NULL;
    qp_resmgr_t *rm = req_rm(q);
    if (!rm) return NULL;
    return req_done(q, qp_req_error(rm, &q->req, e));
}

static const char *kind_name(int k)
{
    switch (k) {
    case QP_REQ_READ: return "read";
    case QP_REQ_WRITE: return "write";
    case QP_REQ_OPEN: return "open";
    case QP_REQ_CLOSE: return "close";
    case QP_REQ_DEVCTL: return "devctl";
    default: return "none";
    }
}
static PyObject *Request_get_kind(RequestObject *q, void *c) { return PyUnicode_FromString(kind_name(q->req.kind)); }
static PyObject *Request_get_pid(RequestObject *q, void *c) { return PyLong_FromLong(q->req.pid); }
static PyObject *Request_get_nbytes(RequestObject *q, void *c) { return PyLong_FromSize_t(q->req.nbytes); }
static PyObject *Request_get_dcmd(RequestObject *q, void *c) { return PyLong_FromUnsignedLong((unsigned)q->req.dcmd); }
static PyObject *Request_get_offset(RequestObject *q, void *c) { return PyLong_FromLongLong(q->req.offset); }
static PyObject *Request_get_pending(RequestObject *q, void *c)
{
    /* Expired requests (a newer one was taken) are no longer pending. */
    int live = q->req.pending && q->owner && q->owner->rm && !q->owner->busy;
    return PyBool_FromLong(live);
}
static PyObject *Request_get_text(RequestObject *q, void *c)
{ return PyUnicode_DecodeUTF8(PyBytes_AS_STRING(q->data), PyBytes_GET_SIZE(q->data), "replace"); }
static PyObject *Request_repr(RequestObject *q)
{
    return PyUnicode_FromFormat("<qnxpy.Request %s from pid %d>", kind_name(q->req.kind), (int)q->req.pid);
}

static PyMethodDef Request_methods[] = {
    {"reply", (PyCFunction)(void (*)(void))Request_reply, METH_VARARGS | METH_KEYWORDS,
     "read:   reply(content) - `content` (bytes or str) is the whole current file content;\n"
     "        qnxpy slices it at the client's offset, so `cat` prints it once and stops.\n"
     "write:  reply(n=None) - acknowledge n bytes (default: all of them).\n"
     "devctl: reply(data=b'', ret=0) - devctl() returns EOK, *dev_info = ret,\n"
     "        data is copied back to the client (capped at req.nbytes)."},
    {"reply_stream", (PyCFunction)Request_reply_stream, METH_VARARGS,
     "reply_stream(chunk) - answer a read with raw bytes (no slicing), e.g. for endless streams."},
    {"error", (PyCFunction)Request_error, METH_O, "error(errno) - fail the client's read()/write()."},
    {NULL}
};
static PyMemberDef Request_members[] = {
    {"data", Py_T_OBJECT_EX, offsetof(RequestObject, data), Py_READONLY, "bytes written by the client (write only)"},
    {NULL}
};
static PyGetSetDef Request_getset[] = {
    {"kind", (getter)Request_get_kind, NULL, "'read', 'write', 'devctl', 'open' or 'close'", NULL},
    {"pid", (getter)Request_get_pid, NULL, "client process id", NULL},
    {"nbytes", (getter)Request_get_nbytes, NULL, "bytes requested (read) / reply capacity (devctl)", NULL},
    {"dcmd", (getter)Request_get_dcmd, NULL, "devctl command code (devctl)", NULL},
    {"offset", (getter)Request_get_offset, NULL, "client's current file offset", NULL},
    {"pending", (getter)Request_get_pending, NULL, "True until answered", NULL},
    {"text", (getter)Request_get_text, NULL, "data decoded as UTF-8", NULL},
    {NULL}
};
static PyTypeObject RequestType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "qnxpy.Request", .tp_basicsize = sizeof(RequestObject),
    .tp_flags = Py_TPFLAGS_DEFAULT, .tp_dealloc = (destructor)Request_dealloc,
    .tp_methods = Request_methods, .tp_members = Request_members, .tp_getset = Request_getset,
    .tp_repr = (reprfunc)Request_repr,
    .tp_doc = "A client read() or write() waiting for your answer. Answer it before the next wait();\n"
              "an unanswered request fails with EIO so no client is ever stuck.",
};

/* ------------------------------------------------------------------ */
/* module                                                              */
/* ------------------------------------------------------------------ */
static PyObject *mod_set_priority(PyObject *m, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"priority", "policy", NULL};
    int prio, policy = SCHED_RR;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "i|i", kwl, &prio, &policy)) return NULL;
    struct sched_param sp = { .sched_priority = prio };
    int e = pthread_setschedparam(pthread_self(), policy, &sp);
    if (e) { errno = e; return PyErr_SetFromErrno(PyExc_OSError); }
    Py_RETURN_NONE;
}

static PyObject *mod_get_priority(PyObject *m, PyObject *u)
{
    int policy; struct sched_param sp;
    int e = pthread_getschedparam(pthread_self(), &policy, &sp);
    if (e) { errno = e; return PyErr_SetFromErrno(PyExc_OSError); }
    return Py_BuildValue("(ii)", sp.sched_priority, policy);
}

static PyObject *mod_clock_ns(PyObject *m, PyObject *u)
{
    return PyLong_FromUnsignedLongLong(ClockCycles());
}

static PyObject *mod_devctl(PyObject *m, PyObject *args, PyObject *kw)
{
    static char *kwl[] = {"fd", "dcmd", "data", "size", NULL};
    int fd; unsigned int dcmd; Py_buffer b = {0}; Py_ssize_t size = -1;
    if (!PyArg_ParseTupleAndKeywords(args, kw, "iI|y*n", kwl, &fd, &dcmd, &b, &size)) return NULL;
    Py_ssize_t n = b.buf ? b.len : 0;
    if (size > n) n = size;
    PyObject *out = PyBytes_FromStringAndSize(NULL, n);
    if (!out) { if (b.buf) PyBuffer_Release(&b); return NULL; }
    char *p = PyBytes_AS_STRING(out);
    memset(p, 0, n);
    if (b.buf) { memcpy(p, b.buf, b.len); PyBuffer_Release(&b); }
    int info = 0, rc;
    Py_BEGIN_ALLOW_THREADS
    rc = devctl(fd, (int)dcmd, n ? p : NULL, n, &info);
    Py_END_ALLOW_THREADS
    if (rc != EOK) {
        Py_DECREF(out);
        if (rc == EINTR && PyErr_CheckSignals() < 0) return NULL;
        errno = rc;
        return PyErr_SetFromErrno(PyExc_OSError);
    }
    return Py_BuildValue("(iN)", info, out);
}

static PyMethodDef mod_methods[] = {
    {"devctl", (PyCFunction)(void (*)(void))mod_devctl, METH_VARARGS | METH_KEYWORDS,
     "devctl(fd, dcmd, data=b'', size=None) -> (dev_info, bytes)\n"
     "Call devctl() on an open fd. The buffer is max(len(data), size) bytes; whatever\n"
     "the driver copies back is returned. Raises OSError with the driver's errno."},
    {"connect", (PyCFunction)(void (*)(void))mod_connect, METH_VARARGS | METH_KEYWORDS,
     "connect(pid, chid, nd=0) -> Connection\nConnectAttach() to a channel by pid/chid."},
    {"open", mod_open, METH_VARARGS,
     "open(name) -> Connection\nname_open(): connect to a channel registered with Channel(name=...)\n"
     "or with name_attach() in C."},
    {"set_priority", (PyCFunction)(void (*)(void))mod_set_priority, METH_VARARGS | METH_KEYWORDS,
     "set_priority(priority, policy=SCHED_RR)\nSet the calling thread's real-time priority."},
    {"get_priority", mod_get_priority, METH_NOARGS, "get_priority() -> (priority, policy)"},
    {"clock_cycles", mod_clock_ns, METH_NOARGS, "ClockCycles(): free-running cycle counter."},
    {NULL}
};

static struct PyModuleDef qnxpy_module = {
    PyModuleDef_HEAD_INIT, "qnxpy",
    "QNX Neutrino message passing and resource managers from Python.\n\n"
    "  Channel(name=None)       receive messages and pulses\n"
    "  open(name) / connect()   send messages and pulses (MsgSend / MsgSendPulse)\n"
    "  ResMgr('/dev/x')         own a path; answer read()/write() from Python\n",
    -1, mod_methods,
};

PyMODINIT_FUNC PyInit_qnxpy(void)
{
    PyTypeObject *types[] = {&PulseType, &MessageType, &ChannelType, &ConnectionType, &ResMgrType, &RequestType};
    for (size_t i = 0; i < sizeof types / sizeof *types; i++)
        if (PyType_Ready(types[i]) < 0) return NULL;
    PyObject *m = PyModule_Create(&qnxpy_module);
    if (!m) return NULL;
    PyModule_AddObjectRef(m, "Channel", (PyObject *)&ChannelType);
    PyModule_AddObjectRef(m, "Message", (PyObject *)&MessageType);
    PyModule_AddObjectRef(m, "Pulse", (PyObject *)&PulseType);
    PyModule_AddObjectRef(m, "Connection", (PyObject *)&ConnectionType);
    PyModule_AddObjectRef(m, "ResMgr", (PyObject *)&ResMgrType);
    PyModule_AddObjectRef(m, "Request", (PyObject *)&RequestType);
    PyModule_AddStringConstant(m, "__version__", QNXPY_VERSION);
    PyModule_AddIntConstant(m, "SCHED_FIFO", SCHED_FIFO);
    PyModule_AddIntConstant(m, "DEVDIR_NONE", DEVDIR_NONE);
    PyModule_AddIntConstant(m, "DEVDIR_TO", DEVDIR_TO);
    PyModule_AddIntConstant(m, "DEVDIR_FROM", DEVDIR_FROM);
    PyModule_AddIntConstant(m, "DEVDIR_TOFROM", DEVDIR_TOFROM);
    PyModule_AddIntConstant(m, "SCHED_RR", SCHED_RR);
    PyModule_AddIntConstant(m, "SCHED_OTHER", SCHED_OTHER);
    PyModule_AddIntConstant(m, "PULSE_CODE_MIN", _PULSE_CODE_MINAVAIL);
    PyModule_AddIntConstant(m, "PULSE_CODE_MAX", _PULSE_CODE_MAXAVAIL);
    return m;
}
