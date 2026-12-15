ifndef QCONFIG
QCONFIG=qconfig.mk
endif
include $(QCONFIG)
##################################################

#### Project Options
NAME = micropython
QNX_PROJECT_ROOT ?= $(PROJECT_ROOT)/../../../micropython
# Optional: build the `qnx` module (message passing + resource managers).
QNXPY_ROOT ?= $(PROJECT_ROOT)/../../../qnxpy
PREFIX ?= /usr/local

ALL_DEPENDENCIES = micropython_all
.PHONY: micropython_all install micropython_tests clean

include $(MKFILES_ROOT)/qtargets.mk
##################################################
#### Toolchain for the current CPU directory
ifneq (,$(findstring aarch64,$(CPUDIR)))
QNX_ARCH = aarch64le
TOOL = ntoaarch64
endif
ifneq (,$(findstring x86_64,$(CPUDIR)))
QNX_ARCH = x86_64
TOOL = ntox86_64
endif

ifneq (,$(wildcard $(QNXPY_ROOT)/micropython/qnx/micropython.mk))
USER_C_MODULES_ARG = USER_C_MODULES=$(QNXPY_ROOT)/micropython
endif

MP_ARGS = -C $(QNX_PROJECT_ROOT)/ports/unix VARIANT=qnx QNX_ARCH=$(QNX_ARCH) \
          BUILD=$(CURDIR)/build \
          CC=$(TOOL)-gcc LD=$(TOOL)-gcc STRIP=$(TOOL)-strip SIZE=$(TOOL)-size \
          $(USER_C_MODULES_ARG)

##################################################
#### Make Targets
micropython_all:
	@echo "Building MicroPython for QNX $(QNX_ARCH)"
	$(MAKE) -C $(QNX_PROJECT_ROOT)/mpy-cross
	$(MAKE) $(MP_ARGS) -j $(firstword $(JLEVEL) 1)

install: micropython_all
	@mkdir -p $(QNX_TARGET)/$(CPUVARDIR)$(PREFIX)/bin
	cp build/micropython $(QNX_TARGET)/$(CPUVARDIR)$(PREFIX)/bin/

# Stage the binary and the upstream test-suite for running on a target:
#   scp -r test_staging <user>@<target>:~/micropython
#   ssh <user>@<target> 'cd micropython/tests && MICROPY_MICROPYTHON=../micropython python3 run-tests.py'
micropython_tests: micropython_all
	@mkdir -p test_staging/tools test_staging/lib/micropython-lib/python-stdlib
	cp build/micropython test_staging/
	cp -r $(QNX_PROJECT_ROOT)/tests test_staging/
	cp $(QNX_PROJECT_ROOT)/tools/pyboard.py test_staging/tools/
	cp -r $(QNX_PROJECT_ROOT)/lib/micropython-lib/python-stdlib/unittest test_staging/lib/micropython-lib/python-stdlib/

clean:
	-rm -rf build test_staging
