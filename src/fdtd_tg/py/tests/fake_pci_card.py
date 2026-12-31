"""A stand-in for a GB20x card as the helper's close sees it: tinygrad's NVDev with its chip name and a PCI
device whose configuration space answers read_config and write_config. Written from the PCI Local Bus
Specification 3.0, section 6.2.2 (not from the helper's pci_regs): the Command register is the 2 bytes at
offset 0x04, Bus Master Enable is its bit 2 and Memory Space its bit 1; Status is the 2 bytes at 0x06. A card
that has left the bus reads all ones. Shared by test_power_page.py and exit_backstop_child.py."""

import types

COMMAND, STATUS = 0x04, 0x06  # PCI 3.0, 6.2.2: Command and Status, 2 bytes each
BUS_MASTER_ENABLE = 1 << 2  # PCI 3.0, 6.2.2, Command bit 2
MEMORY_SPACE = 1 << 1  # PCI 3.0, 6.2.2, Command bit 1
ALL_ONES = 0xFFFF  # a 2-byte read of a function that does not answer


class ConfigSpace:
    """The card's PCI configuration space: Command starts with memory space and bus mastering on, Status with
    the capabilities list bit (0x0010). `ignores_writes`: a Command write does not take (bus mastering stays
    on); `gone`: every read is all ones and writes are dropped (the card left the bus)."""

    def __init__(self, ignores_writes=False, gone=False):
        """A card in the state the words say."""
        self.regs = {COMMAND: MEMORY_SPACE | BUS_MASTER_ENABLE, STATUS: 0x0010}
        self.ignores_writes, self.gone = ignores_writes, gone

    def read_config(self, offset, size):
        """The register at `offset` (`size` 2 only), or all ones for a card that is gone."""
        assert size == 2, size
        return ALL_ONES if self.gone else self.regs[offset]

    def write_config(self, offset, value, size):
        """Writes the register unless the card ignores writes or is gone."""
        assert size == 2, size
        if not (self.gone or self.ignores_writes):
            self.regs[offset] = value & 0xFFFF

    def bus_master_on(self):
        """Whether Command's Bus Master Enable bit is set."""
        return bool(self.regs[COMMAND] & BUS_MASTER_ENABLE)


def nvdev(pci, chip="GB203"):
    """tinygrad's NVDev as overrides.bm_off_at_exit_close reads it: its chip name and its PCI device."""
    return types.SimpleNamespace(chip_name=chip, pci_dev=pci)
