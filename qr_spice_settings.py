"""Explicit settings used by the L6565-inspired, event-driven QR model."""
QR_SETTINGS = {
    'qr_cds_pf': (470., 0., 100000., '漏极有效谐振电容，0=使用设计 Coss', 'pF'),
    'qr_aux_ratio': (.1, .001, 2., 'ZCD 辅助绕组匝比 Naux/Np', ''),
    'qr_zcd_winding': (-1., -1., 6., 'ZCD 取样：-1自动，0原边端电压，1–6输出绕组', ''),
    'qr_zcd_r': (22000., 1., 1e7, 'ZCD 串联电阻', 'Ω'),
    'qr_zcd_c_pf': (5., .1, 10000., 'ZCD 等效输入电容（假设）', 'pF'),
    'qr_zcd_delay_ns': (-1., -1., 10000., 'ZCD 附加延时，-1=四分之一谐振周期估算', 'ns'),
    'qr_zcd_arm_v': (2.1, .3, 5., 'ZCD 上升沿预备阈值', 'V'),
    'qr_zcd_trigger_v': (1.6, .25, 4.9, 'ZCD 下降沿触发阈值', 'V'),
    'qr_off_min_us': (3.5, .1, 100., '重载最短关断消隐时间', 'µs'),
    'qr_off_light_us': (18., .1, 200., '轻载关断消隐时间（COMP=2.5 V）', 'µs'),
    'qr_starter_us': (400., 20., 2000., '无 ZCD 时启动定时器', 'µs'),
    'qr_vcc_mode': (0., 0., 1., '控制器 VCC 供电方式', ''),
    'qr_vcc_v': (15., 10.4, 18., '外部理想 VCC 电压', 'V'),
    'qr_uvlo_on_v': (13.5, 10.4, 18., 'VCC 启动阈值', 'V'),
    'qr_uvlo_off_v': (9.5, 1., 15., 'VCC 关断阈值', 'V'),
    'qr_vcc_start_r': (330000., 1000., 1e8, '母线至 VCC 启动电阻', 'Ω'),
    'qr_vcc_aux_r': (22., .001, 10000., '辅助整流后串联限流电阻', 'Ω'),
    'qr_vcc_start_ua': (45., 0., 1000., '芯片启动静态电流', 'µA'),
    'qr_vcc_run_ma': (1.6, .01, 50., '芯片运行静态电流（另计栅极）', 'mA'),
    'qr_vcc_clamp_v': (18.5, 14., 40., 'VCC 钳位拐点', 'V'),
    'qr_vcc_clamp_r': (20., .01, 10000., 'VCC 钳位动态电阻', 'Ω'),
    'qr_vcc_drive_drop': (.7, 0., 4., '栅极驱动高电平压降', 'V'),
    'qr_coss_energy_pf': (0., 0., 100000., '开通储能等效电容 Co(er)，0=沿用 Coss 近似', 'pF'),
    'qr_pin_mode': (0.,0.,2.,'L6565 引脚行为',''),
    'qr_vff_v': (0., 0., 2.9, '线电压前馈 VFF（固定测试值）', 'V'),
    'qr_vff_top_k': (1000.,1.,100000.,'VFF 母线侧上臂总电阻','kΩ'),
    'qr_vff_bottom_k': (2.2,.01,1000.,'VFF 下臂电阻','kΩ'),
    'qr_cs_clamp_v': (1.4, .01, 2., 'VFF=0 时逐周期 CS 钳位', 'V'),
    'qr_ocp_v': (2., .1, 5., '异常 CS 故障锁存阈值', 'V'),
    'qr_max_on_us': (100., 1., 1000., '最长导通看门狗（模型安全约束）', 'µs'),
    'qr_dense_replay': (1., 0., 2., '原厂整流管稳态加密采样', ''),
}
COMMON = {'line_load_enabled','blanking_ns','min_on_ns','delay_ns','driver_resistance','soft_start_ms',
    'stop_ms','step_ms','load_after','feedback_scale','cs_filter_ns','kp','fz1','fp1','fz2','fp2',
    'include_cap_esl','diode_cj_pf','short_test','short_output','short_start_ms','short_duration_ms',
    'short_resistance','simulation_timeout_s','simulation_threads','simulation_reuse','comparison_tolerance_pct',
    'cycle_tolerance_pct','fra_enabled','fra_start_hz','fra_stop_hz','fra_oct','fra_amplitude_pct',
    'fra_cycles','fra_timeout_s','cross_enabled','cross_mode','cross_hold_ms','cross_timeout_s'}


def applicable_keys(topology):
    from spice_export import ordered_setting_keys
    if topology=='QR-FLYBACK':return [k for k in ordered_setting_keys() if k in COMMON or k in QR_SETTINGS]
    keys=[k for k in ordered_setting_keys() if k not in QR_SETTINGS and (topology=='ACF-FORWARD' or not k.startswith('acf_')) and (topology in ('BUCK','BOOST') or not k.startswith('niso_'))]
    if topology in ('BUCK','BOOST'):
        keys=[k for k in keys if not k.startswith('mp_')]
        hidden={'comp_offset_v','feedback_scale','short_output','cross_enabled','cross_mode','cross_hold_ms','cross_timeout_s'}
        hidden.update({'niso_lm_cs_resistor','niso_uvlo_top_k','niso_uvlo_bottom_k'} if topology=='BUCK' else {'niso_ramp_ratio','niso_ith_gain'})
        keys=[k for k in keys if k not in hidden]
    return keys


def feedforward(settings,bus):
    if settings.get('qr_pin_mode') != 2:
        return settings['qr_vff_v']
    low=settings['qr_vff_bottom_k']
    return max(0.,bus)*low/(settings['qr_vff_top_k']+low)


def cs_ceiling(settings,bus):
    return settings['qr_cs_clamp_v']*max(0.,1.-feedforward(settings,bus)/3.)


def l6565_preset(current=None):
    from spice_export import normalize_settings
    s=dict(current or {})
    keep={'qr_coss_energy_pf',*(key for key in QR_SETTINGS if key.startswith('qr_vcc_'))}
    s.update({k:v[0] for k,v in QR_SETTINGS.items() if k not in keep or k not in s})
    s.update(qr_pin_mode=1.,soft_start_ms=20.,step_ms=80.,stop_ms=100.,blanking_ns=50.,min_on_ns=100.,
        delay_ns=200.,driver_resistance=3.,cs_filter_ns=200.,fra_start_hz=100.,fra_stop_hz=4000.,
        fra_cycles=300.,fra_enabled=1.,cross_enabled=0.,short_mode=0.,frequency_hz=0.)
    return normalize_settings(s)
