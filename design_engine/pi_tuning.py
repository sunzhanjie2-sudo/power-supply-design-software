"""PI tuning shared by headless callers and the desktop background worker."""


def tune_pi(parameters, cancelled=lambda: False):
    from calculation_scheduler import CalculationCancelled
    from cot_settings import active
    from input_voltage_range import calculate_input_operating_point
    from loop_tuning import analyze_loop
    from plants import build_loop_models

    def check():
        if cancelled():
            raise CalculationCancelled()

    check()
    p = parameters
    llc = p['topology'] == 'LLC'
    if not llc and not active(p):
        raise ValueError('PI 整定仅适用于 LLC 或 COT Buck')
    point = calculate_input_operating_point(p)
    check()
    op, model = point['op'], point['p']
    if llc:
        from llc_model import controller_gains
        kp, ki = controller_gains(model, op['llc'], fc=p['fc_target'], pm=p['pm_target'])
        updates = dict(llc_kp=kp, llc_ki=ki)
        updated = dict(model, **updates)
        check()
        models, _ = build_loop_models(updated, op)
        checked = analyze_loop(updated, models, op)
        if not checked['closed_loop_stable'] or checked['fc'] is None:
            raise ValueError('LLC PI 候选未通过闭环极点和 0 dB 检查')
    else:
        from cot_loop import tune
        checked = tune(model, op, p['fc_target'], p['pm_target'])
        updates = {k:checked[k] for k in ('cot_kp_hz', 'cot_ki_hz_per_s')}
    check()
    return dict(updates=updates, fc=checked['fc'], pm=checked['pm'], kind='LLC' if llc else 'COT')
