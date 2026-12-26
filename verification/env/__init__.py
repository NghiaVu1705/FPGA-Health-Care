"""Reusable pyuvm verification library for the Biomedical HealthCare SoC.

Provides genuine IEEE 1800.2 / pyuvm 4.x verification components:
  - AMBA APB3 agent (active driver + passive protocol monitor)
  - Biomed APB3 Register Abstraction Layer (uvm_reg_block + explicit predictor + RAL sequences)
  - DDR3 native responder (constrained-random stalls & variable latency) + passive monitor
  - Serial peripheral agents (SPI, UART, I2C) with jitter, fault injection, and passive monitors
  - Passive SoC frame/state monitor
  - Passive-monitor transaction-sampled coverage collector (single + cross + transition bins)
  - Independent TLM scoreboards (bit-exact STFT + TinyCNN-v2, DDR3 CRC-32, APB3 CSRs, serial)
"""

from env.apb_agent import ApbAgent, ApbDriver, ApbMonitor, ApbSeqItem, ApbSequencer
from env.apb_ral import (
    ApbRegAdapter,
    ApbRegPredictor,
    BiomedReg,
    BiomedRegField,
    BiomedRegModel,
    ResetValueSeq,
    RoProtectionSeq,
    RwWalkBitSeq,
    WeightWindowCrcSeq,
)
from env.biomed_scoreboard import BiomedScoreboard, SerialScoreboard
from env.coverage_subscriber import (
    BiomedCoverageCollector,
    merge_uvm_coverage_files,
)
from env.ddr_agent import DdrAgent, DdrMonitor, DdrNativeResponder, DdrTxnItem
from env.serial_agents import (
    I2cAgent,
    I2cDriver,
    I2cMonitor,
    I2cObsItem,
    I2cSeqItem,
    I2cSequencer,
    SpiAgent,
    SpiDriver,
    SpiMonitor,
    SpiObsItem,
    SpiSeqItem,
    SpiSequencer,
    UartAgent,
    UartDriver,
    UartMonitor,
    UartObsItem,
    UartSeqItem,
    UartSequencer,
)
from env.soc_monitor import SocInferenceObs, SocMonitor, SocStateObs

__all__ = [
    "ApbAgent",
    "ApbDriver",
    "ApbMonitor",
    "ApbSeqItem",
    "ApbSequencer",
    "ApbRegAdapter",
    "ApbRegPredictor",
    "BiomedReg",
    "BiomedRegField",
    "BiomedRegModel",
    "ResetValueSeq",
    "RoProtectionSeq",
    "RwWalkBitSeq",
    "WeightWindowCrcSeq",
    "DdrAgent",
    "DdrMonitor",
    "DdrNativeResponder",
    "DdrTxnItem",
    "SpiAgent",
    "SpiDriver",
    "SpiMonitor",
    "SpiObsItem",
    "SpiSeqItem",
    "SpiSequencer",
    "UartAgent",
    "UartDriver",
    "UartMonitor",
    "UartObsItem",
    "UartSeqItem",
    "UartSequencer",
    "I2cAgent",
    "I2cDriver",
    "I2cMonitor",
    "I2cObsItem",
    "I2cSeqItem",
    "I2cSequencer",
    "SocInferenceObs",
    "SocMonitor",
    "SocStateObs",
    "BiomedCoverageCollector",
    "merge_uvm_coverage_files",
    "BiomedScoreboard",
    "SerialScoreboard",
]
