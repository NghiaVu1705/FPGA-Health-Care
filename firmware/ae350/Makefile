# Makefile for Gowin RiscV_AE350_SOC Bare-Metal RV32IMAC Firmware + Host Co-Sim Shared Lib
#
# Outputs in build/:
#   ae350_healthcare.elf  - RV32IMAC ELF linked at ITCM 0x80000000 / DTCM 0x00000000
#   ae350_healthcare.bin  - Flat binary image
#   ae350_healthcare.dis  - Disassembly
#   ae350_healthcare.map  - Linker map
#   itcm0..itcm3          - Gowin gw_itcm.v 4-lane hex initialization files (round-trip verified)
#   libae350_fw.dylib     - Host shared library (-DHOST_SIM) for pytest / cocotb APB3 co-sim

BUILD_DIR := build
TARGET    := ae350_healthcare

# Auto-detect installed RV32IMAC toolchain (Homebrew riscv64-elf-gcc, Ubuntu riscv64-unknown-elf-gcc, or Arduino riscv32-esp-elf-gcc)
RV_PREFIX ?= $(shell \
	if command -v riscv64-elf-gcc >/dev/null 2>&1; then echo riscv64-elf-; \
	elif command -v riscv64-unknown-elf-gcc >/dev/null 2>&1; then echo riscv64-unknown-elf-; \
	elif [ -x "$(HOME)/Library/Arduino15/packages/esp32/tools/esp-rv32/2601/bin/riscv32-esp-elf-gcc" ]; then \
		echo "$(HOME)/Library/Arduino15/packages/esp32/tools/esp-rv32/2601/bin/riscv32-esp-elf-"; \
	elif command -v riscv32-unknown-elf-gcc >/dev/null 2>&1; then echo riscv32-unknown-elf-; \
	else echo MISSING_RISCV_TOOLCHAIN-; fi)

CC      := $(RV_PREFIX)gcc
OBJCOPY := $(RV_PREFIX)objcopy
OBJDUMP := $(RV_PREFIX)objdump
SIZE    := $(RV_PREFIX)size
HOST_CC ?= clang
PYTHON  ?= python3

RV_CFLAGS  := -march=rv32imac_zicsr -mabi=ilp32 -mcmodel=medlow -ffreestanding -nostdlib \
              -Os -Wall -Wextra -Werror -fno-builtin -ffunction-sections -fdata-sections -std=c99
RV_LDFLAGS := -march=rv32imac_zicsr -mabi=ilp32 -nostdlib -T link.ld -Wl,--gc-sections \
              -Wl,-Map=$(BUILD_DIR)/$(TARGET).map

HOST_CFLAGS  := -DHOST_SIM -fPIC -O2 -Wall -Wextra -Werror -std=c99
UNAME_S      := $(shell uname -s)
ifeq ($(UNAME_S),Darwin)
  HOST_SHARED_EXT := dylib
  HOST_LDFLAGS    := -dynamiclib
else
  HOST_SHARED_EXT := so
  HOST_LDFLAGS    := -shared
endif

C_SRCS := uart.c gpio.c wdt.c fusion.c coproc.c telemetry.c cli.c main.c
RV_OBJS := $(BUILD_DIR)/start.o $(patsubst %.c,$(BUILD_DIR)/%.o,$(C_SRCS))
HOST_OBJS := $(patsubst %.c,$(BUILD_DIR)/%.host.o,$(C_SRCS)) $(BUILD_DIR)/hal_mmio_host.host.o
HOST_LIB  := $(BUILD_DIR)/libae350_fw.$(HOST_SHARED_EXT)

.PHONY: all rv32 host clean

all: rv32 host

rv32: $(BUILD_DIR)/itcm0 $(BUILD_DIR)/$(TARGET).dis

host: $(HOST_LIB)

$(BUILD_DIR):
	@mkdir -p $(BUILD_DIR)

$(BUILD_DIR)/start.o: start.S | $(BUILD_DIR)
	$(CC) $(RV_CFLAGS) -c $< -o $@

$(BUILD_DIR)/%.o: %.c apb_regs.h ae350_periph.h hal_mmio.h fusion.h coproc.h coproc_weights.h telemetry.h cli.h app.h | $(BUILD_DIR)
	$(CC) $(RV_CFLAGS) -c $< -o $@

$(BUILD_DIR)/$(TARGET).elf: $(RV_OBJS) link.ld
	$(CC) $(RV_LDFLAGS) $(RV_OBJS) -o $@
	$(SIZE) $@

$(BUILD_DIR)/$(TARGET).bin: $(BUILD_DIR)/$(TARGET).elf
	$(OBJCOPY) -O binary $< $@

$(BUILD_DIR)/$(TARGET).dis: $(BUILD_DIR)/$(TARGET).elf
	$(OBJDUMP) -d -S $< > $@

$(BUILD_DIR)/itcm0: $(BUILD_DIR)/$(TARGET).bin elf2itcm.py
	$(PYTHON) elf2itcm.py $< $(BUILD_DIR)

$(BUILD_DIR)/%.host.o: %.c apb_regs.h ae350_periph.h hal_mmio.h fusion.h coproc.h coproc_weights.h telemetry.h cli.h app.h | $(BUILD_DIR)
	$(HOST_CC) $(HOST_CFLAGS) -c $< -o $@

$(HOST_LIB): $(HOST_OBJS)
	$(HOST_CC) $(HOST_LDFLAGS) $(HOST_OBJS) -o $@

clean:
	rm -rf $(BUILD_DIR)
