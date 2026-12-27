import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge
from coverage.functional_coverage import cover

# osd_overlay pixel pipeline latency (OSD_LATENCY). Hold (hcount,vcount) past it.
OSD_LATENCY = 5

COLOR = {
    "NORMAL":   0x00CC44,
    "ABNORMAL": 0xFFAA00,
    "CRITICAL": 0xFF2222,
    "WHITE":    0xFFFFFF,
    "GRAY":     0x444444,
    "BLACK":    0x000000,
    "ACTIVE":   0x00AAFF,
    "DARK":     0x101820,
    "FRAME":    0x0088CC,
    "TEXT_BG":  0xF8F8F8,
    "WAVE_BG":  0x111111,
    "WAVE_GRID":0x222222,
    "EEG":      0x00FF88,
    "ECG":      0xFF4444,
    "EMG":      0x4488FF,
}

IDX = {"NORMAL": 1, "ABNORMAL": 2, "CRITICAL": 3, "WHITE": 4, "GRAY": 5,
       "ACTIVE": 6, "DARK": 7, "FRAME": 8, "TEXT_BG": 9, "WAVE_BG": 10,
       "WAVE_GRID": 11, "EEG": 12, "ECG": 13, "EMG": 14, "BLACK": 0}


async def _set_inputs(dut, **kwargs):
    for attr, val in kwargs.items():
        getattr(dut, attr).value = val


async def reset(dut):
    dut.rst_n.value = 0
    dut.de.value = 1
    dut.wave_pixel.value = COLOR["WAVE_BG"]
    dut.class_out.value = 0
    dut.triggered_sensors.value = 0
    dut.confidence.value = 0
    dut.ai_ready.value = 0
    dut.ai_error.value = 0
    dut.eeg_class.value = 0
    dut.ecg_class.value = 0
    dut.emg_class.value = 0
    dut.spo2_raw.value = 98
    dut.temp_raw.value = 72
    for _ in range(4):
        await RisingEdge(dut.pixel_clk)
    dut.rst_n.value = 1
    for _ in range(4):
        await RisingEdge(dut.pixel_clk)


async def rgb_at(dut, x, y):
    dut.hcount.value = x
    dut.vcount.value = y
    for _ in range(OSD_LATENCY + 2):
        await RisingEdge(dut.pixel_clk)
    return (int(dut.r_out.value) << 16) | (int(dut.g_out.value) << 8) | int(dut.b_out.value)


@cocotb.test()
async def test_osd_regions(dut):
    """Layout sau trim OSD (Phase 3): status banner rows 600..655
    (STATUS px<400, CONF 400..799, AI READY 800+),
    sensor cards rows 656..719 (SpO2 px<1024, Temp >=1024).
    Icon layer da bi go bo. The EEG/ECG/EMG da bi go bo."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)

    # Status banner background colour (STATUS zone, x<400) follows class_out.
    for cls, color in ((2, COLOR["CRITICAL"]), (1, COLOR["ABNORMAL"]), (0, COLOR["NORMAL"])):
        dut.class_out.value = cls
        assert await rgb_at(dut, 100, 610) == color, f"status class {cls}"
    cover("display.osd_class_regions")

    # Sensor card background: SpO2 abnormal (spo2_raw < 95) -> amber.
    dut.class_out.value = 0
    dut.spo2_raw.value = 90
    assert await rgb_at(dut, 900, 665) == COLOR["ABNORMAL"], "spo2 card abnormal"
    dut.spo2_raw.value = 98
    assert await rgb_at(dut, 900, 665) == COLOR["DARK"], "spo2 card normal"
    cover("display.osd_sensor_regions")

    # Confidence banner zone (px 400..799) follows confidence (HIGH->green, LOW->gray).
    dut.confidence.value = 2
    assert await rgb_at(dut, 500, 610) == COLOR["NORMAL"], "conf high"
    dut.confidence.value = 0
    assert await rgb_at(dut, 500, 610) == COLOR["GRAY"], "conf low gray"
    cover("display.osd_conf_vitals")


@cocotb.test()
async def test_osd_banner_text(dut):
    """Banner text zone (rows 612..643, 2x scale):
    STATUS (x<400), CONF (400..799), AI (800+)."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)

    # Banner text background color (non-text row y=610 tests bg; y=620 tests text zone bg)
    # STATUS zone text bg depends on class_out
    for cls, bg_color in ((2, COLOR["CRITICAL"]), (1, COLOR["ABNORMAL"]), (0, COLOR["NORMAL"])):
        dut.class_out.value = cls
        dut.confidence.value = 2
        # Sample background at a text row in STATUS zone — text_bg_idx = class_idx
        assert await rgb_at(dut, 8, 620) != COLOR["BLACK"], f"banner status text area cls={cls}"
    cover("display.osd_banner_status_text")

    # Confidence text zone (x=408, char_col_b=25, "C" char)
    for conf in (2, 1, 0):
        dut.confidence.value = conf
        dut.class_out.value = 0
        assert await rgb_at(dut, 408, 620) != COLOR["BLACK"], f"banner conf text conf={conf}"
    cover("display.osd_banner_conf_text")

    # AI state banner text zone (x=808, char_col_b=50) — test all 3 states
    for ai_ready, ai_error, state_name in (
            (0, 0, "BOOT"), (1, 0, "READY"), (0, 1, "ERROR")):
        dut.ai_ready.value = ai_ready
        dut.ai_error.value = ai_error
        dut.class_out.value = 0
        dut.confidence.value = 2
        assert await rgb_at(dut, 808, 620) != COLOR["BLACK"], f"banner AI {state_name}"
    cover("display.osd_banner_ai_states")

    # Background: AI banner zone always IDX_DARK
    dut.ai_ready.value = 0
    dut.ai_error.value = 0
    assert await rgb_at(dut, 900, 610) == COLOR["DARK"], "banner AI bg dark"


@cocotb.test()
async def test_osd_cards_labels(dut):
    """Cards text rows (680..695): per-channel EEG/ECG/EMG class labels (x<768),
    SpO2 value (768..1023), Temp value (1024+)."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)

    # EEG label zone (x=4, char_col=0) with different classes
    for eeg_cls in (0, 2, 1, 3, 4, 5):
        dut.eeg_class.value = eeg_cls
        dut.ecg_class.value = 0
        dut.emg_class.value = 0
        assert await rgb_at(dut, 4, 688) != COLOR["BLACK"], f"EEG label cls={eeg_cls}"
    cover("display.osd_eeg_labels")

    # ECG label zone (x=260, char_col=32) with different classes
    for ecg_cls in (0, 4, 1, 2, 3, 5):
        dut.eeg_class.value = 0
        dut.ecg_class.value = ecg_cls
        dut.emg_class.value = 0
        assert await rgb_at(dut, 260, 688) != COLOR["BLACK"], f"ECG label cls={ecg_cls}"
    cover("display.osd_ecg_labels")

    # EMG label zone (x=516, char_col=64) with different classes
    for emg_cls in (0, 3, 1, 2, 4, 5):
        dut.eeg_class.value = 0
        dut.ecg_class.value = 0
        dut.emg_class.value = emg_cls
        assert await rgb_at(dut, 516, 688) != COLOR["BLACK"], f"EMG label cls={emg_cls}"
    cover("display.osd_emg_labels")

    # Verify honest PhysioNet per-channel label colors (plus ABSTAIN=7):
    # - EEG (HMC Sleep 0..4): Normal green; 7 (ABSTAIN) -> amber
    for eeg_cls, exp_idx in ((0, IDX["NORMAL"]), (2, IDX["NORMAL"]), (4, IDX["NORMAL"]), (7, IDX["ABNORMAL"])):
        dut.eeg_class.value = eeg_cls
        dut.ecg_class.value = 0
        dut.emg_class.value = 0
        assert await rgb_at(dut, 4, 688) != COLOR["BLACK"], f"EEG label cls={eeg_cls}"
        assert int(dut.eeg_cls_idx.value) == exp_idx, f"EEG cls={eeg_cls} color idx mismatch"
    cover("display.osd_per_channel_critical")

    # - ECG (250 Hz Rhythm): 0:NORM -> green, 1:AFIB AFL -> red (CRITICAL), 2..4 & 7:ABSTAIN -> amber
    for ecg_cls, exp_idx in ((0, IDX["NORMAL"]), (1, IDX["CRITICAL"]), (2, IDX["ABNORMAL"]), (7, IDX["ABNORMAL"])):
        dut.eeg_class.value = 0
        dut.ecg_class.value = ecg_cls
        dut.emg_class.value = 0
        assert await rgb_at(dut, 260, 688) != COLOR["BLACK"], f"ECG label cls={ecg_cls}"
        assert int(dut.ecg_cls_idx.value) == exp_idx, f"ECG cls={ecg_cls} color idx mismatch"

    # - EMG (GRABMyo): 0:REST -> green, 1..5 gestures -> cyan (ACTIVE), 7:ABSTAIN -> amber
    for emg_cls, exp_idx in ((0, IDX["NORMAL"]), (3, IDX["ACTIVE"]), (5, IDX["ACTIVE"]), (7, IDX["ABNORMAL"])):
        dut.eeg_class.value = 0
        dut.ecg_class.value = 0
        dut.emg_class.value = emg_cls
        assert await rgb_at(dut, 516, 688) != COLOR["BLACK"], f"EMG label cls={emg_cls}"
        assert int(dut.emg_cls_idx.value) == exp_idx, f"EMG cls={emg_cls} color idx mismatch"


@cocotb.test()
async def test_osd_cards_vitals(dut):
    """SpO2 and Temp card text with value + severity tag across ranges."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)

    # SpO2 card text (x=780, char_col=97..98 for "PO2:" text; x=830ish for value)
    for spo2 in (98, 95, 90, 85, 100, 70, 60):
        dut.spo2_raw.value = spo2
        dut.temp_raw.value = 72
        assert await rgb_at(dut, 780, 688) != COLOR["BLACK"], f"SpO2 card spo2={spo2}"
    cover("display.osd_spo2_card_text")

    # SpO2 >= 100 (clipping path in spo2_value_char)
    dut.spo2_raw.value = 100
    assert await rgb_at(dut, 780, 688) != COLOR["BLACK"], "SpO2 card 100%"
    dut.spo2_raw.value = 120
    assert await rgb_at(dut, 780, 688) != COLOR["BLACK"], "SpO2 card clipped"

    # Temp card text (x=1032, char_col=129)
    for temp in (72, 75, 78, 70, 65, 71, 80):
        dut.spo2_raw.value = 98
        dut.temp_raw.value = temp
        assert await rgb_at(dut, 1032, 688) != COLOR["BLACK"], f"Temp card temp_raw={temp}"
    cover("display.osd_temp_card_text")

    # Temp with LSB=0 and LSB=1 to hit both digit branches in temp_value_char
    dut.temp_raw.value = 72  # 36.0°C
    assert await rgb_at(dut, 1032, 688) != COLOR["BLACK"], "Temp .0"
    dut.temp_raw.value = 73  # 36.5°C
    assert await rgb_at(dut, 1032, 688) != COLOR["BLACK"], "Temp .5"


@cocotb.test()
async def test_osd_frame_and_wave(dut):
    """HUD frame borders and waveform passthrough."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)

    # Top border at y=600 (within OSD_TOP+2)
    assert await rgb_at(dut, 200, 600) == COLOR["FRAME"], "top border"
    cover("display.osd_frame")

    # Band separator at y=654 (BANNER_BOT-2)
    assert await rgb_at(dut, 200, 654) == COLOR["FRAME"], "band sep"

    # Banner divider at x=400
    assert await rgb_at(dut, 400, 610) == COLOR["FRAME"], "banner div 400"
    assert await rgb_at(dut, 800, 610) == COLOR["FRAME"], "banner div 800"

    # Cards divider at x=1024, y=670
    assert await rgb_at(dut, 1024, 670) == COLOR["FRAME"], "cards div"

    # Wave passthrough: set de=1, vcount<600, wave_pixel = specific color
    dut.spo2_raw.value = 98
    dut.temp_raw.value = 72
    # EEG wave pixel
    dut.wave_pixel.value = COLOR["EEG"]
    assert await rgb_at(dut, 100, 100) == COLOR["EEG"], "wave eeg passthrough"
    cover("display.osd_wave_eeg")

    # ECG wave pixel
    dut.wave_pixel.value = COLOR["ECG"]
    assert await rgb_at(dut, 100, 100) == COLOR["ECG"], "wave ecg passthrough"

    # EMG wave pixel
    dut.wave_pixel.value = COLOR["EMG"]
    assert await rgb_at(dut, 100, 100) == COLOR["EMG"], "wave emg passthrough"
    cover("display.osd_wave_ecg_emg")

    # Wave grid passthrough
    dut.wave_pixel.value = COLOR["WAVE_GRID"]
    assert await rgb_at(dut, 100, 100) == COLOR["WAVE_GRID"], "wave grid passthrough"

    # Wave bg passthrough
    dut.wave_pixel.value = COLOR["WAVE_BG"]
    assert await rgb_at(dut, 100, 100) == COLOR["WAVE_BG"], "wave bg passthrough"

    # Unknown wave pixel (default fallback to WAVE_BG)
    dut.wave_pixel.value = 0xAAAAAA
    assert await rgb_at(dut, 100, 100) == COLOR["WAVE_BG"], "wave unknown passthrough"
    cover("display.osd_wave_default")

    # de=0 should output black
    dut.de.value = 0
    assert await rgb_at(dut, 100, 100) == COLOR["BLACK"], "de=0 black"
    dut.de.value = 1
    cover("display.osd_de_blank")


@cocotb.test()
async def test_osd_vitals_thresholds(dut):
    """Vitals card background coloring via threshold_proc: Normal/Abnormal/Critical."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)

    # SpO2 card background at y=665 (non-text cards row), x=900 (SpO2 zone)
    # Spo2 thresholds: <90 Critical, <95 Abnormal, >=95 Normal
    # Critical
    dut.spo2_raw.value = 85
    dut.temp_raw.value = 72
    assert await rgb_at(dut, 900, 665) == COLOR["CRITICAL"], "spo2 card critical bg"
    cover("display.osd_spo2_critical")

    # Abnormal
    dut.spo2_raw.value = 92
    assert await rgb_at(dut, 900, 665) == COLOR["ABNORMAL"], "spo2 card abnormal bg"

    # Normal
    dut.spo2_raw.value = 98
    assert await rgb_at(dut, 900, 665) == COLOR["DARK"], "spo2 card normal bg"

    # Temp card background at y=665 (non-text cards row), x=1050 (Temp zone)
    # Temp thresholds: >78 or <70 Critical, >75 or <72 Abnormal, 72-75 Normal
    dut.spo2_raw.value = 98

    # Critical (temp > 78)
    dut.temp_raw.value = 80
    assert await rgb_at(dut, 1050, 665) == COLOR["CRITICAL"], "temp card critical bg high"

    # Critical (temp < 70)
    dut.temp_raw.value = 65
    assert await rgb_at(dut, 1050, 665) == COLOR["CRITICAL"], "temp card critical bg low"
    cover("display.osd_temp_critical")

    # Abnormal (temp > 75)
    dut.temp_raw.value = 77
    assert await rgb_at(dut, 1050, 665) == COLOR["ABNORMAL"], "temp card abnormal bg high"

    # Abnormal (temp < 72)
    dut.temp_raw.value = 71
    assert await rgb_at(dut, 1050, 665) == COLOR["ABNORMAL"], "temp card abnormal bg low"

    # Normal
    dut.temp_raw.value = 73
    assert await rgb_at(dut, 1050, 665) == COLOR["DARK"], "temp card normal bg"
    cover("display.osd_temp_normal")


@cocotb.test()
async def test_osd_coverage_sweep(dut):
    """Comprehensive sweep to exercise all character-function case branches.
    Hits all character positions in banner status, conf, AI zones;
    cards EEG/ECG/EMG label, SpO2, Temp text; severity tags;
    and digit_tens/digit_ones across value ranges."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)

    # ── Banner text: sweep all char positions in STATUS (idx 0..15) with all class_out ──
    for cls in (0, 1, 2):
        dut.class_out.value = cls
        dut.confidence.value = 2
        dut.ai_ready.value = 0
        dut.ai_error.value = 0
        for ci in range(16):
            x = ci * 16
            await rgb_at(dut, x, 620)
    cover("display.osd_status_char_sweep")

    # ── Banner text: sweep CONF zone (char_col_b=25..34, idx 0..9) with all conf ──
    for conf in (0, 1, 2):
        dut.class_out.value = 0
        dut.confidence.value = conf
        for ci in range(10):
            x = 400 + ci * 16
            await rgb_at(dut, x, 620)
    cover("display.osd_conf_char_sweep")

    # ── Banner text: sweep AI zone (char_col_b=50..57, idx 0..7) with all 3 states ──
    for ai_ready, ai_error in ((0, 0), (1, 0), (0, 1)):
        dut.ai_ready.value = ai_ready
        dut.ai_error.value = ai_error
        dut.class_out.value = 0
        dut.confidence.value = 2
        for ci in range(8):
            x = 800 + ci * 16
            await rgb_at(dut, x, 620)
    cover("display.osd_ai_char_sweep")

    # ── Cards text: sweep EEG/ECG/EMG label zone (char_col=0..95, idx 0..12 for chan_label_char) ──
    # EEG label with different classes to hit class_name8 branches
    dut.ai_ready.value = 0
    dut.ai_error.value = 0
    dut.spo2_raw.value = 98
    dut.temp_raw.value = 72
    for eeg_cls in (0, 1, 2, 3, 4, 5):
        dut.eeg_class.value = eeg_cls
        dut.ecg_class.value = 0
        dut.emg_class.value = 0
        for ci in range(13):
            x = ci * 8
            await rgb_at(dut, x, 688)
    cover("display.osd_eeg_label_sweep")

    # ECG label with different classes
    for ecg_cls in (0, 1, 2, 3, 4, 5):
        dut.eeg_class.value = 0
        dut.ecg_class.value = ecg_cls
        dut.emg_class.value = 0
        for ci in range(13):
            x = 256 + ci * 8
            await rgb_at(dut, x, 688)
    cover("display.osd_ecg_label_sweep")

    # EMG label with different classes
    for emg_cls in (0, 1, 2, 3, 4, 5):
        dut.eeg_class.value = 0
        dut.ecg_class.value = 0
        dut.emg_class.value = emg_cls
        for ci in range(13):
            x = 512 + ci * 8
            await rgb_at(dut, x, 688)
    cover("display.osd_emg_label_sweep")

    # ── SpO2 card: sweep all character positions (char_col=96..105, idx 0..9) ──
    # Plus char_col=106..111 for sev_tag_char with different severity levels
    dut.eeg_class.value = 0
    dut.ecg_class.value = 0
    dut.emg_class.value = 0

    for spo2_raw, spo2_cls_expected in ((98, 0), (92, 1), (85, 2)):
        dut.spo2_raw.value = spo2_raw
        dut.temp_raw.value = 72
        # Value characters at char_col 96..105
        for ci in range(10):
            x = 768 + ci * 8
            await rgb_at(dut, x, 688)
    cover("display.osd_spo2_char_sweep")

    # SpO2 severity tag at char_col 106..111 (idx 0..5 for sev_tag_char)
    for spo2_raw in (98, 92, 85):
        dut.spo2_raw.value = spo2_raw
        for ci in range(6):
            x = 848 + ci * 8
            await rgb_at(dut, x, 688)

    # SpO2 >= 100 (clipping branch and >=100 digit path)
    dut.spo2_raw.value = 100
    dut.temp_raw.value = 72
    for ci in range(10):
        x = 768 + ci * 8
        await rgb_at(dut, x, 688)

    # ── Temp card: sweep all character positions (char_col=128..139, idx 0..11) ──
    # Plus severity tag at char_col=141..145
    dut.spo2_raw.value = 98
    for temp_raw, temp_cls_expected in ((73, 0), (77, 1), (80, 2)):
        dut.temp_raw.value = temp_raw
        for ci in range(12):
            x = 1024 + ci * 8
            await rgb_at(dut, x, 688)
    cover("display.osd_temp_char_sweep")

    # Temp severity tag at char_col 141..145
    for temp_raw in (73, 77, 80):
        dut.temp_raw.value = temp_raw
        for ci in range(5):
            x = 1128 + ci * 8
            await rgb_at(dut, x, 688)

    # Temp with different LSB to hit both .0/.5 branches
    for temp_raw in (72, 73):
        dut.temp_raw.value = temp_raw
        await rgb_at(dut, 1072, 688)  # digit_tens char_col=134
        await rgb_at(dut, 1080, 688)  # digit_ones char_col=135
    cover("display.osd_temp_lsb")

    # ── Drive SpO2 digit_tens/digit_ones through all 0..9 branches ──
    dut.temp_raw.value = 72
    for spo2_spans in (5, 15, 25, 35, 45, 55, 65, 75, 85, 95, 99):
        dut.spo2_raw.value = spo2_spans
        await rgb_at(dut, 816, 688)  # SpO2 tens digit (char_col=102)
        await rgb_at(dut, 824, 688)  # SpO2 ones digit (char_col=103)
    cover("display.osd_digit_sweep")

    # Wave passthrough default (unknown color -> WAVE_BG)
    dut.wave_pixel.value = 0xABCDEF
    await rgb_at(dut, 200, 300)

    # ── Hit the gap char_ascii = " " positions ──
    # SpO2 gap: char_col 112..127 (after severity tag, x=896..1023)
    dut.spo2_raw.value = 98
    dut.temp_raw.value = 72
    await rgb_at(dut, 920, 688)  # char_col=115, SpO2 zone gap
    # Temp gap: char_col 146..159 (after severity tag, x=1168..1271)
    await rgb_at(dut, 1200, 688)  # char_col=150, Temp zone gap
    cover("display.osd_gap_spaces")


@cocotb.test()
async def test_osd_abstain_labels_and_health_state(dut):
    """Exercise honest OOD ABSTAIN (class=7) labels and health_state=8 (ABSTAIN) across OSD."""
    cocotb.start_soon(Clock(dut.pixel_clk, 10, unit="ns").start())
    await reset(dut)
    dut.decision_valid.value = 1
    dut.source_valid.value = 0x1F
    dut.ai_ready.value = 1
    dut.ai_error.value = 0

    # Health state 8 (ABSTAIN) banner sweep
    dut.health_state.value = 8
    for ci in range(16):
        await rgb_at(dut, ci * 16, 620)
    assert await rgb_at(dut, 100, 610) in (COLOR["NORMAL"], COLOR["ABNORMAL"], COLOR["GRAY"])

    # Per-channel ABSTAIN (7) and UNAVAIL (6) label sweeps across EEG, ECG, EMG cards
    for cls_val in (6, 7):
        dut.eeg_class.value = cls_val
        dut.ecg_class.value = cls_val
        dut.emg_class.value = cls_val
        for base_x in (0, 256, 512):
            for ci in range(13):
                await rgb_at(dut, base_x + ci * 8, 688)

