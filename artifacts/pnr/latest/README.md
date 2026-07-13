# Gowin release build evidence

Final build of `top_shared_ai` for `GW5AST-LV138PG484AC1/I0` (device
version B), generated on 2026-07-13 with Gowin IDE V1.9.11.03 Education and
`place_option 1`.

## Sign-off summary

- Flow: synthesis, placement, routing, STA, bitstream, and power analysis PASS.
- STA: 271,744 paths / 160,728 endpoints; 0 setup and 0 hold violations.
- TNS: 0.000 ns for every constrained setup and hold domain.
- Worst setup slack: +2.004 ns; worst hold slack: +0.140 ns.
- `sys_clk`: 50.000 MHz constraint, 55.569 MHz reported Fmax.
- `clk_pixel`: 73.333 MHz constraint, 107.730 MHz reported Fmax.
- `clk_ddr_phy`: 100.000 MHz constraint, 127.171 MHz reported Fmax.
- Logic: 52,268 / 138,240 (38%); registers: 48,222 / 139,095 (35%).
- CLS: 51,462 / 69,120 (75%); BSRAM: 98 / 340 (29%).
- DSP: 229 / 298 (77%); PLL: 3 / 12 (25%).
- Estimated power: 785.530 mW total (689.414 mW dynamic, 96.115 mW
  quiescent), based on Gowin's default vectorless toggle assumptions.

`PR1014` for vendor DDR signal `clk_d` and unused primitive-output warnings are
retained in the transient tool log. The routed STA report has no violated
endpoint and all domain TNS values are zero. Board-level DDR calibration,
signal integrity, and measured power still require physical hardware tests.

## SHA-256

```text
7cc49410a5af61fea27c8bc6ac05af25a75a3a59ec4d1c2ebddf5d2320b74ecc  healthcare.fs
d396728defc0daa546e44e815a8d2b70a0439220d5ede63f5025b00b74643627  healthcare.power.html
0ff99bc216769c612f0247d6894c55132e2fb3996e1ffefd83522c39cb492b33  healthcare.rpt.txt
ffdceb5fffe06bf8472d14bde33fe06f97b1dc4da1e7274c370f695492f06e19  healthcare.timing_paths
ad4fec68930105e5a525de5cca72457d1fb86b6bd0e877f128a1c7fe4e36553b  healthcare.tr
dd080164fa7dae887019dc1f773d397dd4d4a692177ce070f44bc6fe2ea23c9c  healthcare_syn.rpt.html
73099afca30931fe446fc2e1cca3008336d04afba3c3dae51632d041c56bd8fe  healthcare_syn_resource.html
```
