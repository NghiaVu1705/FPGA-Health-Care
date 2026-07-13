# Security, Safety, and Known Limitations

This repository is a research FPGA prototype, not a certified medical device.
Its outputs must not be used for diagnosis, treatment, or patient triage without
an independently validated clinical system and an appropriate regulatory process.

## Data and model scope

- Reported classification metrics use balanced, procedurally generated signals.
  They demonstrate the deployment pipeline, not clinical generalization.
- The benchmark does not model patient-level leakage, demographic variation,
  electrode placement, motion artifacts, sensor dropout, or hospital workflows.
- A future clinical study must use patient-disjoint public or approved datasets,
  report confidence intervals and subgroup metrics, and define a safe fallback.

## Integrity and authenticity

- CRC32 detects accidental corruption of the boot weight image; it is not a
  cryptographic signature and does not prevent malicious replacement.
- A production design needs authenticated boot, signed model images, rollback
  protection, protected update keys, and a documented recovery path.
- UART, SPI, and I2C ingress are not authenticated. Treat connected peripherals
  and external pins as trusted only in this prototype.

## Hardware boundaries

- The I2C block is a slave-side ingress bridge; it is not a complete sensor bus
  master or a driver for a particular SpO2/temperature device.
- Gowin DDR3, PLL, and DVI/TMDS blocks are vendor IP. Open-source simulation uses
  behavioral boundary models; final implementation evidence comes from Gowin P&R.
- Per-channel FIFO overflow is sticky and propagated to the displayed error state.
  Software or an operator must reset the system after investigating an overflow.
- Formal results are bounded checks over the documented assumptions, not proofs of
  the complete top-level design or analog/sensor behavior.

## Responsible reuse

The MIT license applies to project-owned source. Vendor IP remains subject to its
original license. Any downstream medical or safety-critical use is responsible
for requirements traceability, hazard analysis, verification independence,
cybersecurity review, and regulatory compliance.
