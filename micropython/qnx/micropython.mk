# MicroPython user C module: `import qnx`
#   make -C ports/unix VARIANT=qnx USER_C_MODULES=/path/to/qnxpy/micropython
QNX_MOD_DIR := $(USERMOD_DIR)
SRC_USERMOD_C += $(QNX_MOD_DIR)/modqnx.c $(QNX_MOD_DIR)/qnxpy_core_mp.c
CFLAGS_USERMOD += -I$(QNX_MOD_DIR)/../../src -Wno-missing-field-initializers
