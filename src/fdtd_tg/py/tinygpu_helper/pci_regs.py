"""The PCI configuration-space header registers and bits the helper reads and writes, defined once (no
imports, so any module of the helper can use them): the boot overrides and bus_master_off_at_exit
(overrides.py), the quiesce (quiesce.py) and the card guard's vendor-ID check (access_guard.py).

Source: PCI Local Bus Specification, Revision 3.0, section 6.1 (Figure 6-1, the Type 00h configuration space
header: Vendor ID at offset 00h, Command at 04h, Status at 06h, Capabilities Pointer at 34h) and section
6.2.2 (Device Control: the Command register's bit 1 is Memory Space, bit 2 is Bus Master). The same values
are Linux's include/uapi/linux/pci_regs.h, which tinygrad 0.14.0's tinygrad/runtime/autogen/pci.py
reproduces (:11, :13, :16). tests/test_boot_overrides.py pins them.
"""

PCI_VENDOR_ID = 0x00  # Vendor ID, 2 bytes
PCI_COMMAND = 0x04  # Command, 2 bytes
PCI_STATUS = 0x06  # Status, 2 bytes
PCI_CAPABILITY_LIST = 0x34  # Capabilities Pointer (valid when Status has PCI_STATUS_CAP_LIST)

PCI_COMMAND_MEMORY_BIT = 1  # Memory Space Enable
PCI_COMMAND_MASTER_BIT = 2  # Bus Master Enable: the card may start DMA to host memory while it is set
PCI_COMMAND_MEMORY = 1 << PCI_COMMAND_MEMORY_BIT
PCI_COMMAND_MASTER = 1 << PCI_COMMAND_MASTER_BIT

PCI_STATUS_CAP_LIST_BIT = 4  # Capabilities List (section 6.2.3)
PCI_STATUS_CAP_LIST = 1 << PCI_STATUS_CAP_LIST_BIT

# What a 2-byte configuration read returns when no function answers (the card has left the bus): all ones
# (section 6.1: a read of a function that does not exist returns FFFFh in the Vendor ID).
CONFIG_ABSENT = 0xFFFF
