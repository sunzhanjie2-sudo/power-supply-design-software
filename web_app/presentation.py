"""Small display payload from a solved run. No converter is recalculated here."""
import copy


def _ripple_comparison(waveform):
    if waveform.get('ripple_impedance_model') == 'curve':
        return dict(curve=waveform['ripple_pp_total'], reference=waveform['ripple_pp'])
    return None


def _load_step_summary(case, result):
    step = (result.get('loop') or {}).get('load_step') or {}
    if not step.get('available'):
        return dict(available=False, reason=step.get('reason') or case.get('loop_error')
                    or '当前工况未提供反馈路负载阶跃。')
    return {key: step.get(key) for key in ('available', 'feedback_output', 'output_voltage_V',
        'current_low_A', 'current_high_A', 'rise', 'fall', 'notes', 'warning')}


def dashboard_view(payload):
    """Project a private response copy. The full result endpoint and exports keep every field."""
    if not payload['spec'].get('outputs'):
        return payload
    # Multi-output designs repeat a grid per device in the spec, both sets
    # of endpoint parameters and both summaries. Vue reads just the root spec.
    for case in payload['cases']:
        case.pop('parameters', None)
        for key in ('spec', 'checks', 'component_management'):
            case['summary'].pop(key, None)
    for display in payload['display']:
        # The dashboard consumes the full switch via switch_loss.
        devices = display.get('semiconductors', {})
        if devices.get('switch') == display.get('switch_loss'):
            devices.pop('switch', None)
        bom = display.get('component_management')
        if bom:
            # Identity and ratings are in the editor. Keep all detailed check
            # results and the credibility evidence used by the selected part.
            bom['rows'] = [{k: r[k] for k in ('ref','status','state','credibility','checks') if k in r}
                           for r in bom['rows']]
    review = payload['engineering_acceptance']
    payload['engineering_acceptance'] = {k:v for k,v in review.items()
                                         if k not in ('rows','criteria','priorities')}
    return payload


def present(run, *, dashboard=True):
    from design_engine.contracts import json_value
    from topology_diagram import topology_components
    from semiconductor import device_stress
    from winding_layout import transformer_windings, assess_winding_window
    from magnetic_report_view import build_report
    from model_usage import read_usage
    compact = run.to_dict(include_waveforms=False, include_details=False)
    bundle = run.runtime_bundle()
    displays = []
    for case in bundle['cases']:
        result = case.get('result')
        if result is None or case.get('error'):
            displays.append(dict(id=case['id'], error=case.get('error')))
            continue
        md = result['mag']
        magnetics = []
        devices = [('transformer',md.get('transformer'))]
        devices += [('inductor',device) for device in md.get('inductors',[])] if md.get('inductors') else [('inductor',md.get('inductor'))]
        for kind,device in devices:
            if device:
                magnetics.append(dict(kind=kind, **{key: copy.deepcopy(device.get(key)) for key in
                    ('ok','core','core_label','core_geometry','Ae','Ve','Wa','MLT','MLT_source','copper_length_m',
                     'Np','Ns','N','B_pk','dB','gap','gap_design','P_core','P_cu','P_total','dT','fill',
                     'R_dc_p','R_dc_s','R_dc','J_actual_p','J_actual_s','J_actual','windings','reason',
                     'I_rms_p','I_rms_s','I_rms','d_wire','d_wire_p','d_wire_s','n_strand_p','n_strand_s',
                     'Fr','Fr_p','Fr_s','ap','A_surf','Rth_transformer','auxiliary','output_id','id','name','parallel_wires_p','parallel_wires_s',
                     'design_enabled','L','I_pk','inductor_rated_current','inductor_saturation_current','P_extra','note')}))
        windings = transformer_windings(result)
        winding_assessment = None
        if windings:
            try:
                winding_assessment = assess_winding_window(windings, case['p'].get('winding_config'))
            except ValueError as exc:
                # An unfinished mechanical layer plan must not discard a valid
                # electrical solution. Keep the requested config and report an
                # unknown fit; never replace it with a passing automatic plan.
                winding_assessment = dict(config=copy.deepcopy(case['p'].get('winding_config') or {}),
                    configured=True, status='invalid_plan', fits=None, windings=[],
                    physical_layers=[], total_layer_count=0, warnings=[str(exc)])
        rcd = None
        if result['op']['topology'] in ('FLYBACK','QR-FLYBACK'):
            from flyback_clamp import rcd_components
            rcd = rcd_components(result['op'],case['p'])
        scalar_op = {key:value for key,value in result['op'].items()
                     if isinstance(value,(str,int,float,bool)) or value is None}
        outputs = result.get('outputs', [])
        output_ripples = {rail['id']: _ripple_comparison(wf)
                          for rail, wf in zip(outputs, result['wf'].get('outputs', []))}
        from component_management import evaluate_components, compact_projection
        usage = read_usage(case['p'], result)
        displays.append(dict(id=case['id'], components=topology_components(case['p'], result['op']),
            model_usage=dict(heading=usage['heading'], lines=usage['lines']),
            component_management=compact_projection(evaluate_components(case['p'], result), with_row_checks=True),
            magnetics=magnetics, magnetic_report=build_report(case['p'], result), switch_loss=result['semi']['switch'],
            stress=device_stress(result['op']),semiconductors={key:result['semi'].get(key) for key in
                ('switch','diode','auxiliary','freewheel','n_switches','n_diodes','P_total')},
            operating_point=scalar_op,capacitors=result.get('capacitors',{}),
            capacitor_voltage_ripple=_ripple_comparison(result['wf']),
            winding_rows=windings,winding_assessment=winding_assessment,
            rcd=rcd,clamp=result['op'].get('clamp'),
            capacitor_rms={key:result.get('capacitors',{}).get(key) for key in ('total_in','total_out')},
            psr=result.get('psr'),parasitics=__import__('parasitics').summary(result['op'].get('parasitics')),
            outputs=[dict(id=rail['id'],name=rail['name'],V_out=rail['op']['V_out'],V_out_cap=rail['op'].get('V_out_cap',rail['op']['V_out']),
                I_out=rail['op']['I_out'],P_out=rail['op']['P_out'],
                mode=rail['op'].get('branch_mode', rail['op']['mode']),
                ripple_pp=rail['ripple_pp'],P_rectifier=rail['P_rectifier'],P_cap=rail['P_cap'],
                P_dout=rail['P_dout'],stress=device_stress(rail['op']),semiconductors={key:rail.get(key) for key in ('diode','freewheel','blocking')},
                capacitors=rail.get('capacitors'),spec=rail.get('spec'),
                capacitor_voltage_ripple=output_ripples.get(rail['id'])) for rail in outputs],
            loop_available=result.get('loop') is not None,
            load_step=_load_step_summary(case, result),
            waveform_points=len(result['wf']['t'])))
    compact['display'] = json_value(displays)
    from engineering_acceptance import report_snapshot
    compact['engineering_acceptance'] = report_snapshot(bundle['base_spec'], range_result=bundle)
    return dashboard_view(compact) if dashboard else compact
