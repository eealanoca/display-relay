KVER ?= $(shell uname -r)
KSRC ?= /lib/modules/$(KVER)/build
kernel_build_dir = '$(subst ','"'"',$(KSRC))'

.PHONY: all modules clean
all: modules

# Kbuild expects M= to be a whitespace-free path. Keep its intermediates
# outside the checkout and copy the module back only after a successful build.
modules:
	+@set -eu; \
	if [ ! -f $(kernel_build_dir)/Makefile ]; then \
		printf '%s\n' 'Kernel headers for the selected release were not found.' >&2; \
		exit 1; \
	fi; \
	stage=$$(mktemp -d /tmp/ms912x-build.XXXXXXXX); \
	trap 'rm -rf -- "$$stage"' EXIT; \
	cp -- Kbuild ms912x_*.c ms912x*.h "$$stage/"; \
	$(MAKE) -C $(kernel_build_dir) M="$$stage" modules; \
	install -m 0644 "$$stage/ms912x.ko" ./ms912x.ko

clean:
	rm -f -- ms912x.ko
