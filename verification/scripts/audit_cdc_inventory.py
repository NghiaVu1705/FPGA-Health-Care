#!/usr/bin/env python3
"""Audit the reviewed final-top CDC/RDC contracts; never synthesize a waiver.

This is a source-structure inventory, NOT an elaborator, CDC analysis engine,
metastability proof or STA report. Logical widths are not netlist object counts.
Run again on a frozen release; compare source hashes and review changed RTL.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

TOP = 'rtl/top/healthcare_soc_top.v'
CDC = 'rtl/common/cdc_bus_handshake.v'
WAVE = 'rtl/display/waveform_display.v'
DDR = 'rtl/common/ddr_native_cdc_adapter.v'
RESET = 'rtl/common/reset_sync.v'
SPI = 'rtl/peripherals/spi_slave.v'
UART = 'rtl/peripherals/uart_rx.v'
I2C = 'rtl/peripherals/i2c_slave.v'
CORE = 'rtl/soc/biomed_ai_subsystem.v'
OSD = 'rtl/display/osd_overlay.v'
SDC = 'fpga/constraints/tang_mega_138k_pro.sdc'
FILES = [TOP, CDC, WAVE, DDR, RESET, SPI, UART, I2C, CORE, OSD,
         'rtl/peripherals/uart_top.v', SDC]
RUN = 'output/rtl_completion_20260910/'


def compact(s):
    return re.sub(r'\s+', '', re.sub(r'//[^\n]*|/\*.*?\*/', '', s, flags=re.S))


def instance_ports(source, name):
    """Balanced named-port extraction; handles nested expressions/array indices.

    Intentionally only accepts the reviewed named-port instantiation style.
    This does not evaluate Verilog parameters or resolve generated hierarchy.
    """
    s = re.sub(r'//[^\n]*|/\*.*?\*/', '', source, flags=re.S)
    # Resolve simulation-stub conditional module headers to the deployment branch
    # so balanced-paren extraction handles `ifdef USE_GOWIN_IP_STUBS ... `else ... `endif.
    s = re.sub(r'`ifdef\s+USE_GOWIN_IP_STUBS\b.*?`else\b(.*?)`endif\b', r'\1', s, flags=re.S)
    m = re.search(r'(?<![\w$])' + re.escape(name) + r'\s*\(', s)
    if not m:
        raise ValueError('missing instance ' + name)
    i, depth = m.end(), 1
    body_start = i
    while i < len(s) and depth:
        depth += (s[i] == '(') - (s[i] == ')')
        i += 1
    if depth:
        raise ValueError('unterminated instance ' + name)
    body = compact(s[body_start:i-1])
    ports, i = {}, 0
    while i < len(body):
        m = re.match(r'\.(\w+)\(', body[i:])
        if not m:
            raise ValueError('unsupported port syntax at ' + name)
        key, start = m.group(1), i + m.end()
        i, depth = start, 1
        while i < len(body) and depth:
            depth += (body[i] == '(') - (body[i] == ')')
            i += 1
        if depth or key in ports:
            raise ValueError('invalid/duplicate port at ' + name)
        ports[key] = body[start:i-1]
        if i < len(body):
            if body[i] != ',':
                raise ValueError('invalid separator at ' + name)
            i += 1
    return ports


def check_contracts(sources):
    checks = []

    def check(name, okay, detail):
        checks.append(dict(id=name, status='PASS' if okay else 'FAIL', detail=detail))

    def contains(name, file, expressions):
        s = compact(sources.get(file, ''))
        missing = [e for e in expressions if compact(e) not in s]
        check(name, not missing, {'file': file, 'missing': missing})

    def binding(name, file, inst, expected):
        try:
            actual = instance_ports(sources[file], inst)
            mismatch = {k: {'expected': compact(v), 'actual': actual.get(k)}
                        for k, v in expected.items() if actual.get(k) != compact(v)}
            check(name, not mismatch, {'instance': inst, 'mismatch': mismatch})
        except (KeyError, ValueError) as exc:
            check(name, False, str(exc))

    for inst, clk, rst_expr, out in [
        ('u_rst_sys', 'sys_clk', 'pll_sys_lock & rst_n', 'sys_rst_n'),
        ('u_rst_pix', 'pixel_clk', 'pll_hdmi_lock & rst_n', 'pixel_rst_n'),
    ]:
        binding(inst, TOP, inst, {'clk': clk, 'rst_async_n': rst_expr, 'rst_sync_n': out})
    contains('reset_release_chain', RESET, ['sync_ff <= {sync_ff[STAGES-2:0],1\'b1}',
                                         'assign rst_sync_n = sync_ff[STAGES-1]'])
    binding('display_clock_reset_payload', TOP, 'u_cdc_decision', {
        'src_clk': 'sys_clk', 'src_rst_n': 'sys_rst_n', 'dst_clk': 'pixel_clk',
        'dst_rst_n': 'pixel_rst_n', 'src_data': 'decision_bundle_src', 'dst_data': 'decision_bundle_pix'})
    contains('display_atomic_frame', TOP, [
        'DISPLAY_PAYLOAD_WIDTH = 4+1+5+5+5+1+1+1+3+16+18+32+32+128+1',
        'decision_bundle_src={display_sequence,display_published}',
        'display_published<=display_sample',
        'if (vs && !display_vs_previous) display_frame_bundle<=decision_bundle_pix',
        '(display_refresh_count == 10\'d1) || osd_sw_commit_d'])
    contains('osd_fresh_mask', TOP, ['osd_source_fresh=source_valid_pix & ~source_stale_pix & ~source_error_pix'])
    binding('osd_same_frame_fields', TOP, 'u_osd', {'health_state': 'health_state_pix',
        'decision_valid': 'decision_valid_pix', 'source_valid': 'osd_source_fresh', 'ai_ready': 'ai_ready_osd'})
    contains('osd_metadata_target', TOP, ['osd_overlay #(.REQUIRE_METADATA(1),.ENABLE_CUSTOM_BANNER(1)) u_osd'])
    contains('cdc_cancel_ack_hold', CDC, [
        'link_rst_n=src_rst_n && dst_rst_n', 'src_release <= {src_release[0],1\'b1}',
        'dst_release <= {dst_release[0],1\'b1}', 'ack_sync <= {ack_sync[0],dst_ack}',
        'req_sync <= {req_sync[0],src_toggle}', 'src_busy=src_toggle != ack_sync[1]',
        'src_data_r <= src_update ? src_data : pending_data',
        'dst_data_storage <= src_data_r', 'dst_ack <= req_sync[1]', 'pending_data <= src_data'])
    binding('wave_target_ports', TOP, 'u_wave', {'sys_clk': 'sys_clk', 'rst_n': 'sys_rst_n',
        'pixel_clk': 'pixel_clk', 'pixel_rst_n': 'pixel_rst_n', 'flush': 'mode_flush_pulse',
        'acquisition_epoch': 'mode_epoch', 'display_epoch': 'mode_epoch_pix',
        'eeg_valid': 'eeg_wr_req && !mode_flush_pulse',
        'ecg_valid': 'ecg_wr_req && !mode_flush_pulse',
        'emg_valid': 'emg_wr_req && !mode_flush_pulse',
        'waveform_drop_count': 'waveform_drop_count'})
    contains('wave_metadata_target', TOP, ['waveform_display #(.REQUIRE_METADATA(1)) u_wave'])
    contains('wave_coherent_descriptor', WAVE, [
        'descriptor_src={capture_generation,wave_epoch,eeg_initialized,ecg_initialized,emg_initialized,eeg_wr_ptr,ecg_wr_ptr,emg_wr_ptr}',
        'cdc_bus_handshake #(.WIDTH(133)) u_descriptor', 'cdc_bus_handshake #(.WIDTH(32)) u_generation_ack',
        'capture_ready=acknowledged_generation==capture_generation', 'capture_generation<=1',
        'descriptor_epoch_match=epoch_pix==display_epoch', 'refresh_count==0 || !capture_ready'])
    contains('wave_write_gate_counts', WAVE, ['flush || acquisition_epoch != wave_epoch',
        'eeg_valid && capture_ready', 'ecg_valid && capture_ready', 'emg_valid && capture_ready',
        'eeg_read_age=11\'d2046-hcount[10:0]',
        'ecg_read_age=11\'d2046-hcount[10:0]',
        'emg_read_age=11\'d2046-hcount[10:0]',
        'eeg_read_initialized=descriptor_epoch_match && {1\'b0,eeg_read_age}<eeg_descriptor_count',
        'initialized_s1<=initialized_s0;initialized_s2<=initialized_s1',
        "waveform_drop_count<=32'hffffffff"])
    binding('wave_mailbox_forward', WAVE, 'u_descriptor', {'src_clk': 'sys_clk', 'src_rst_n': 'rst_n',
        'dst_clk': 'pixel_clk', 'dst_rst_n': 'pixel_rst_n', 'dst_data': 'descriptor_pix'})
    binding('wave_mailbox_return', WAVE, 'u_generation_ack', {'src_clk': 'pixel_clk',
        'src_rst_n': 'pixel_rst_n', 'dst_clk': 'sys_clk', 'dst_rst_n': 'rst_n',
        'src_update': 'descriptor_update_pix', 'dst_data': 'acknowledged_generation'})
    binding('ddr_bridge_domains', TOP, 'u_ddr_bridge', {'sys_clk': 'sys_clk', 'rst_n': 'sys_rst_n',
        'ui_clk': 'ddr_clk_out', 'ui_rst_n': 'ddr_ui_rst_n', 'ui_calib_complete': 'ddr_init_calib_complete'})
    binding('ddr_ui_reset', TOP, 'u_rst_ddr_ui', {'clk': 'ddr_clk_out',
        'rst_async_n': 'sys_rst_n && !ddr_rst_native', 'rst_sync_n': 'ddr_ui_rst_n'})
    binding('ddr_vendor_boundary', TOP, 'u_ddr3', {'clk': 'sys_clk', 'memory_clk': 'ddr_mem_clk',
        'rst_n': 'sys_rst_n', 'clk_out': 'ddr_clk_out', 'ddr_rst': 'ddr_rst_native'})
    contains('ddr_req_ack_status', DDR, ['ack_sync<={ack_sync[0],ack_toggle}',
        'req_sync<={req_sync[0],req_toggle}', 'error_sync<={error_sync[0],ui_fault}',
        'sys_fault_sync<={sys_fault_sync[0],sys_fault}',
        'ui_calib_r<=ui_calib_complete&&ui_rst_n&&ui_release[1]',
        'calib_sync<={calib_sync[0],ui_calib_r}',
        'cmd_ui<=cmd_hold;addr_ui<=addr_hold>>ADDR_SHIFT;data_ui<=data_hold;mask_ui<=mask_hold',
        's_rd_data_valid<=1;s_rd_data_end<=response_end',
        'armed&&(!ui_rst_n||!ui_calib_complete)', 'sys_timer==TIMEOUT_CYCLES-1'])
    contains('spi_input_sync', SPI, ['sck_d0<=spi_sck;sck_d1<=sck_d0',
        'mosi_d0<=spi_mosi;mosi_d1<=mosi_d0', 'cs_d0<=spi_cs_n;cs_d1<=cs_d0'])
    contains('uart_input_sync', UART, ['rx_d0<=rx_pin;rx_d1<=rx_d0;rx_d2<=rx_d1',
                                      'rx_negedge=rx_d2 & ~rx_d1'])
    contains('i2c_input_sync', I2C, ['scl_d0<=scl;scl_d1<=scl_d0', 'sda_d0<=sda;sda_d1<=sda_d0'])
    contains('button_sync', TOP, ['btn_sync<={btn_sync[0],case_next_n}'])
    binding('related_dvi_clocks', TOP, 'dvi_tx_i', {'I_rst_n': 'pixel_rst_n',
        'I_serial_clk': 'serial_clk', 'I_rgb_clk': 'pixel_clk'})
    contains('core_functional_reset', CORE, [
        'pipe_run_stft <= pipe_active_next',
        'pipe_run_cnn <= pipe_active_next',
        '.rst_n(pipe_run_stft)',
        '.rst_n(pipe_run_cnn)'])
    contains('core_biotfm_single_clock_contract', CORE, [
        'EEG_CRITICAL_CLASS=8\'hFF',
        'ECG_CRITICAL_CLASS=8\'d1',
        'EMG_CRITICAL_CLASS=8\'hFF',
        'apb_is_wgt_win=apb_off[15]',
        'apb_is_raw_win=(apb_off[15:13]==3\'b010)',
        'ddr3_weight_prefetcher#(.BEATS(832),.ADDR_W(15))u_weight_prefetch',
        '16\'h0224:csr_rd_mux={last_raw_mav_r,last_spec_ac_q4_r}',
        '16\'h0228:csr_rd_mux={12\'d0,last_margin_r,last_rail_cnt_r}',
        '16\'h0230:csr_rd_mux=last_fc1_r[31:0]',
        '16\'h025C:csr_rd_mux=last_fc1_r[383:352]',
        '16\'h0260:csr_rd_mux={24\'d0,last_tile_mode_r}'])
    contains('top_boot_v5_contract', TOP, [
        'WEIGHT_IMAGE_BYTES=81920',
        '.EXPECTED_VERSION(5)',
        '.CNN_TILE_BYTES(26624)'])
    binding('core_global_reset_alias', TOP, 'u_shared_ai', {'sys_clk': 'sys_clk', 'rst_n': 'shared_ai_rst_n_r'})
    contains('core_reset_alias', TOP, ['wire shared_ai_rst_n_r = sys_rst_n'])
    # Enforce zero blanket clock-group/clock-level waivers in SDC; every
    # declared exception must be object-scoped (-from/-to/-through get_regs/get_pins).
    sdc_lines = [line.strip() for line in sources[SDC].splitlines()
                 if re.match(r'^\s*(set_false_path|set_clock_groups|set_multicycle_path|set_max_delay|set_min_delay)\b', line)]
    bad_exc = [line for line in sdc_lines
               if line.startswith('set_clock_groups')
               or 'get_clocks' in line
               or not any(tok in line for tok in ('get_regs', 'get_pins'))]
    check('no_blanket_exceptions:' + SDC, not bad_exc, bad_exc)
    return checks


def catalog():
    rows = []

    def add(id, kind, src, dst, endpoints, bits, reset, limit):
        rate = ('Producer may update each source edge; launched transfers limited by ACK round-trip; pending-latest coalesces.'
                if id.startswith(('DISPLAY_', 'WAVE_DESC_', 'WAVE_GENERATION_')) else
                'One outstanding request with ready backpressure; watchdog bounds stalled transaction.'
                if id.startswith('DDR_') and kind in ('reqack', 'bundle') else
                'Three nominal channels256/500/1000 samples per second; replay/test bursts may differ; no arbitrary collision-rate safety claim.'
                if id == 'WAVE_RAM' else
                'Asynchronous event/level or related-clock boundary; board/protocol/profile rate must be verified, no source-derived MTBF claim.')
        rows.append(dict(id=id, classification=kind, source_domain=src, destination_domain=dst,
            rtl_endpoints=endpoints, expected_rtl_bits=bits, reset_contract=reset,
            rate_contract=rate, limitation=limit, sta_status='STA_PENDING', resolved_from_count=None,
            resolved_to_count=None, matched_path_count=None, waiver=False))

    for id, path, first, src in [('SPI_SCK', 'u_spi', 'sck_d0', 'spi_sck'),
        ('SPI_MOSI', 'u_spi', 'mosi_d0', 'spi_mosi'), ('SPI_CS', 'u_spi', 'cs_d0', 'spi_cs_n'),
        ('UART_RX', 'u_uart/u_rx', 'rx_d0', 'uart_rx_emg'), ('I2C_SCL', 'u_i2c', 'scl_d0', 'i2c_scl'),
        ('I2C_SDA', 'u_i2c', 'sda_d0', 'i2c_sda'), ('BUTTON', '', 'btn_sync[0]', 'case_next_n')]:
        add(id, 'single-bit', 'external pin', 'sys_clk', [src, (path+'/' if path else '')+first], 1,
            'sys_rst_n async assertion, sys local release',
            'Two sampling FFs; extra edge-history FF is not a third metastability stage claim. Protocol timing/pin input delays and synchronizer placement pending.')
    for id, inst, src, dst, width in [('DISPLAY', 'u_cdc_decision', 'sys_clk', 'pixel_clk', 285),
        ('WAVE_DESC', 'u_wave/g_metadata/u_descriptor', 'sys_clk', 'pixel_clk', 133),
        ('WAVE_GENERATION', 'u_wave/g_metadata/u_generation_ack', 'pixel_clk', 'sys_clk', 32)]:
        reset = 'Either reset cancels both halves asynchronously; two local-edge release; producer refresh required.'
        add(id+'_REQ', 'reqack', src, dst, [inst+'/src_toggle', inst+'/req_sync[0]'], 1, reset,
            'First-stage only candidate exception; stage0->stage1 remains locally timed.')
        add(id+'_ACK', 'reqack', dst, src, [inst+'/dst_ack', inst+'/ack_sync[0]'], 1, reset,
            'No launch/update spacing assumption; pending-latest coalesces, not lossless.')
        add(id+'_BUNDLE', 'bundle', src, dst, [inst+'/src_data_r[*]', inst+'/dst_data[*]'], width, reset,
            'Held until return ACK; payload max delay/skew to capture needs routed STA; no asynchronous blanket waiver.')
        add(id+'_RESET', 'globalreset', 'sys_rst_n AND pixel_rst_n', src+' + '+dst,
            [inst+'/link_rst_n', inst+'/src_release[*]', inst+'/dst_release[*]'], 1, reset,
            'Shared cancellation/reset-tree and recovery/removal analysis pending; no analog MTBF claim.')
    add('WAVE_RAM', 'dual-clock RAM bundle', 'sys_clk', 'pixel_clk',
        ['u_wave/{eeg,ecg,emg}_buf[0:2047]', 'u_wave/{eeg,ecg,emg}_val'], 3*8,
        'RAM retained. Count/epoch/generation descriptors cancel; source reset empties count, pixel reset requires fresh receipt/ACK.',
        'Three memories x2048x8, logical read width24. Streaming overwrite/cross-port same-address collision is NOT vendor-proven; no frame-frozen waveform guarantee.')
    add('WAVE_GRAY_COMPAT', 'Gray (compatibility only)', 'sys_clk', 'pixel_clk',
        ['u_wave/{eeg,ecg,emg}_wr_ptr_gray[*]', 'u_wave/{eeg,ecg,emg}_wr_ptr_gray_pix0[*]'], 33,
        'REQUIRE_METADATA=0 legacy only; independent reset/history validity unsupported.',
        'Target REQUIRE_METADATA=1 selects mailbox descriptor; Gray datapath should prune. Exact pruned count STA_PENDING, not asserted zero.')
    add('DDR_REQ', 'reqack', 'sys_clk', 'ddr_clk_out', ['u_ddr_bridge/req_toggle', 'u_ddr_bridge/req_sync[0]'], 1,
        'sys_rst_n resets clients/controller/both halves; ui_rst_n alone quarantines after armed.',
        'One outstanding transaction with backpressure; no coalescing.')
    add('DDR_ACK', 'reqack', 'ddr_clk_out', 'sys_clk', ['u_ddr_bridge/ack_toggle', 'u_ddr_bridge/ack_sync[0]'], 1,
        'Same global cancellation; local UI reset does not recycle toggles.', 'ACK only after native write acceptance or read response.')
    add('DDR_REQUEST_BUNDLE', 'bundle', 'sys_clk', 'ddr_clk_out',
        ['u_ddr_bridge/{cmd_hold,addr_hold,data_hold,mask_hold}', 'u_ddr_bridge/{cmd_ui,addr_ui,data_ui,mask_ui}'], 320,
        'Global reset clears held request; UI-local reset/lost calibration -> sticky fault.',
        '3+29+256+32 logical bits before constant/translation optimization; stable data timing pending.')
    add('DDR_RESPONSE_BUNDLE', 'bundle', 'ddr_clk_out', 'sys_clk',
        ['u_ddr_bridge/{response_hold,response_end}', 'u_ddr_bridge/{s_rd_data,s_rd_data_end}'], 257,
        'Global reset cancels; stale ID-less native response after local reset quarantined.',
        '256+1 held bits, source consumes after synchronized ACK; response not overwritten before next request.')
    for id, src, dst, a, b in [('DDR_CALIB','ddr_clk_out','sys_clk','ui_calib_r','calib_sync[0]'),
        ('DDR_UI_FAULT','ddr_clk_out','sys_clk','ui_fault','error_sync[0]'),
        ('DDR_SYS_FAULT','sys_clk','ddr_clk_out','sys_fault','sys_fault_sync[0]')]:
        add(id, 'single-bit', src, dst, ['u_ddr_bridge/'+a,'u_ddr_bridge/'+b], 1,
            'sys_rst_n; release2 each local clock.', 'Two FFs; calibration is a qualified level, not an event count. UI pause handled by sys watchdog.')
    for id, src, dst, end in [('SYS_RESET','rst_n AND PLL locks','sys_clk','u_rst_sys'),
        ('PIX_RESET','rst_n AND PLL locks','pixel_clk','u_rst_pix'),
        ('DDR_UI_RESET','sys_rst_n AND !ddr_rst_native','ddr_clk_out','u_rst_ddr_ui'),
        ('DDR_BRIDGE_RESET','sys_rst_n','sys_clk + ddr_clk_out','u_ddr_bridge/{sys_release,ui_release}')]:
        add(id, 'globalreset', src, dst, [end], 1, 'Asynchronous assertion; local two-stage release.',
            'PLL lock/reset fanout and recovery/removal must resolve in netlist. UI reset polarity currently simulation profile assumption.')
    add('DVI_VENDOR', 'related-clock bundle/reset', 'pixel_clk', 'serial_clk',
        ['dvi_tx_i/{I_rgb_r,I_rgb_g,I_rgb_b,I_rgb_hs,I_rgb_vs,I_rgb_de,I_rst_n}'], 27,
        'pixel_rst_n supplied to vendor serializer.',
        'Encrypted IP; 27 input data/control bits are not claimed serializer CDC endpoint counts. Preserve related clocks; inspect vendor reset/5x timing, no stub signoff.')
    add('DDR_PHY_VENDOR', 'vendor clock/reset boundary', 'sys_clk + ddr_mem_clk + PLL/PHY', 'ddr_clk_out + DDR pins',
        ['u_ddr_pll/{lock,reset}', 'u_ddr3/{pll_stop,pll_lock,rst_n,memory_clk,clk_out,ddr_rst}'], None,
        'DDR PLL reset = ~rst_n | ddr_pll_stop; controller rst_n=sys_rst_n.',
        'Encrypted/profile-dependent PLL-stop, calibration, PHY and memory reset CDC/RDC. Must inspect generated IP and resolved timing; no source-level internals claim.')
    add('CORE_PIPE_RESET', 'same-clock functional reset (RDC)', 'sys_clk FSM', 'sys_clk CNN/STFT',
        ['u_shared_ai/pipe_run_stft', 'u_shared_ai/pipe_run_cnn'], 2, 'rst_n AND registered pipe_active_next for ST_COLLECT/ST_WAIT.',
        'Functional cancellation, not independent clock CDC. Decode/glitch/reset release fanout requires synthesis/reset-tree review.')
    add('CORE_RESET_ALIAS', 'globalreset alias (same clock)', 'sys_rst_n', 'sys_clk core',
        ['shared_ai_rst_n_r', 'u_shared_ai/rst_n'], 1, 'shared_ai_rst_n_r is a wire alias of sys_rst_n, despite historical suffix.',
        'No new clock domain or boot-derived reset. Boot/fault admission uses ordinary control; inspect reset fanout/removal timing.')
    return rows


def evidence(root):
    paths = {
        'CDC_BMC32': RUN+'dv/formal_v3/cdc_bus_handshake/status',
        'CDC_COVERS': RUN+'dv/formal_v3/cdc_bus_handshake_cover/status',
        'CDC_ASSERT1': RUN+'dv/cdc_assert_v1/completion_cdc/verilator/assert-1/seed-1/reports/completion_cdc_verilator_results.xml',
        'WAVE_ICARUS': RUN+'cdc_display/wave_epoch/final_v2/completion_video_epoch/icarus/assert-0/seed-1/reports/completion_video_epoch_icarus_results.xml',
        'WAVE_VERILATOR': RUN+'cdc_display/wave_epoch/final_v2/completion_video_epoch/verilator/assert-0/seed-1_cov/reports/completion_video_epoch_verilator_results.xml',
        'DDR_UNIT': RUN+'ddr_weights/final_directed/completion_ddr_cdc/icarus/assert-0/seed-1/reports/completion_ddr_cdc_icarus_results.xml',
    }
    result = {}
    for key, rel in paths.items():
        p = root/rel
        entry = dict(path=rel, status='NOT_RUN', sha256=None)
        if p.is_file():
            entry['sha256'] = hashlib.sha256(p.read_bytes()).hexdigest()
            if p.suffix == '.xml':
                try:
                    cases = list(ET.parse(p).getroot().iter('testcase'))
                    failed = sum(c.find('failure') is not None or c.find('error') is not None for c in cases)
                    skipped = sum(c.find('skipped') is not None for c in cases)
                    entry.update(tests=len(cases), failures=failed, skipped=skipped,
                        status='PASS' if cases and not failed and not skipped else 'FAIL')
                except ET.ParseError:
                    entry['status'] = 'FAIL_MALFORMED_XML'
            else:
                entry['status'] = 'PASS' if p.read_text().strip().split()[0] == 'PASS' else 'FAIL'
        result[key] = entry
    return result


def self_test(sources):
    """Actual fail-closed mutations of reviewed contracts; no RTL file edits."""
    cases = [
        ('bad_osd_fresh', TOP, '.source_valid      (osd_source_fresh)', '.source_valid      (source_valid_pix)', 'osd_same_frame_fields'),
        ('wave_legacy_target', TOP, 'waveform_display #(.REQUIRE_METADATA(1))', 'waveform_display #(.REQUIRE_METADATA(0))', 'wave_metadata_target'),
        ('wave_missing_flush', TOP, '.flush               (mode_flush_pulse)', '.flush               (1\'b0)', 'wave_target_ports'),
        ('ack_bypass', CDC, 'ack_sync <= {ack_sync[0], dst_ack}', 'ack_sync <= {dst_ack,dst_ack}', 'cdc_cancel_ack_hold'),
        ('non_frame_latch', TOP, 'if (vs && !display_vs_previous)', 'if (de)', 'display_atomic_frame'),
        ('ddr_wrong_clock', TOP, '.ui_clk             (ddr_clk_out)', '.ui_clk             (sys_clk)', 'ddr_bridge_domains'),
    ]
    out = []
    for name, file, before, after, expected in cases:
        changed = copy.copy(sources)
        if before not in changed[file]:
            out.append(dict(id=name, status='FAIL', detail='mutation anchor absent'))
            continue
        changed[file] = changed[file].replace(before, after)
        failed = [x['id'] for x in check_contracts(changed) if x['status'] == 'FAIL']
        out.append(dict(id=name, status='PASS' if expected in failed else 'FAIL', detected=failed))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--require-sta', action='store_true', help='fail while netlist object/path counts are pending')
    args = parser.parse_args()
    root = args.root.resolve()
    sources = {p: (root/p).read_text() for p in FILES}
    checks = check_contracts(sources)
    mutations = self_test(sources) if args.self_test else []
    failure = any(x['status'] != 'PASS' for x in checks+mutations)
    result = dict(schema_version=1, scope='reviewed source CDC/RDC contracts, healthcare_soc_top metadata1',
        structural_status='FAIL' if failure else 'PASS', release_status='STA_PENDING',
        limitations=['Not a Verilog elaborator or exhaustive automated CDC engine.',
            'RTL logical widths are not synthesized object counts; null means unresolved, never zero.',
            'Digital evidence does not prove metastability MTBF, routed skew, reset removal, vendor IP or board operation.',
            'A changed source hash requires review; this audit checks named contracts, not arbitrary new RTL behavior.'],
        sources=[dict(path=p, sha256=hashlib.sha256((root/p).read_bytes()).hexdigest()) for p in FILES],
        checks=checks, negative_self_tests=mutations, crossings=catalog(), evidence=evidence(root))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(dict(structural_status=result['structural_status'], checks=len(checks),
        negative_tests=len(mutations), crossings=len(result['crossings']), release_status='STA_PENDING',
        output=str(args.output)), indent=2))
    return 1 if failure or args.require_sta else 0


if __name__ == '__main__':
    sys.exit(main())
