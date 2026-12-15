ifndef QCONFIG
QCONFIG=qconfig.mk
endif
include $(QCONFIG)
##################################################

#### Project Options
NAME = micropython
QNX_PROJECT_ROOT ?= $(PROJECT_ROOT)/../../../micropython
PREFIX ?= /usr/local
INSTALL_ROOT ?= $(INSTALL_ROOT_$(OS))
# Optional extra C modules, e.g. MICROPY_USER_C_MODULES=/path/to/qnxpy/micropython
MICROPY_USER_C_MODULES ?=

ALL_DEPENDENCIES = micropython_all
.PHONY: patch micropython_all install micropython_tests clean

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

ifneq (,$(MICROPY_USER_C_MODULES))
USER_C_MODULES_ARG = USER_C_MODULES=$(MICROPY_USER_C_MODULES)
endif

MP_ARGS = -C $(QNX_PROJECT_ROOT)/ports/unix VARIANT=qnx QNX_ARCH=$(QNX_ARCH) \
          BUILD=$(CURDIR)/build \
          CC=$(TOOL)-gcc LD=$(TOOL)-gcc STRIP=$(TOOL)-strip SIZE=$(TOOL)-size \
          $(USER_C_MODULES_ARG)

##################################################
#### Make Targets
# Apply the QNX patches once (skipped if already applied).
patch:
	@for p in $(PROJECT_ROOT)/patches/*.patch; do \
	  if git -C $(QNX_PROJECT_ROOT) apply --reverse --check $$p 2>/dev/null; then \
	    echo "already applied: $$(basename $$p)"; \
	  else git -C $(QNX_PROJECT_ROOT) apply $$p && echo "applied: $$(basename $$p)"; fi; \
	done

micropython_all: patch
	@echo "Building MicroPython for QNX $(QNX_ARCH)"
	$(MAKE) -C $(QNX_PROJECT_ROOT)/mpy-cross
	$(MAKE) $(MP_ARGS) -j $(firstword $(JLEVEL) 1)

install: micropython_all
	@mkdir -p $(INSTALL_ROOT)/$(CPUVARDIR)$(PREFIX)/bin
	install -m 755 build/micropython $(INSTALL_ROOT)/$(CPUVARDIR)$(PREFIX)/bin/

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
