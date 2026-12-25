"""QR-only wiring additions. Keep ASC and CIR tied to one component list."""
import re
from pcb_project import network


def insert_network(files,meta,raw):
    pcb=network(raw)
    asc=files['Flyback.asc'].decode('utf-8')
    net=files['power_stage.inc'].decode('ascii')
    if '.include parasitics.inc' not in asc or b'.include parasitics.inc' not in files['Flyback.cir']:
        raise ValueError('PCB 寄生支路缺少公共网络入口')
    parts=['* PCB copper. Separate package and winding terms. Board '+pcb['board_sha256']]
    probes=[]

    def splice(before,after):
        nonlocal asc
        if asc.count(before+'\n')!=1:
            raise ValueError('PCB 连接点与 QR 图纸不一致 · '+before)
        asc=asc.replace(before+'\n',after+'\n')

    def terminal(ref,old,new):
        nonlocal net
        expr=r'(?m)^('+ref+r' [^\r\n]*?)\b'+old+r'\b'
        net,n=re.subn(expr,lambda m:m[1]+new,net)
        if n!=1:
            raise ValueError('PCB 网表连接点无效 · '+ref+' / '+old)

    def series(key,x,y):
        row=pcb[key]
        parts.append(f'L_PCB_{key} {x} {y} {row["L"]:.12g} Rser={row["R"]:.12g}')
        probes.append(f'I(L_PCB_{key})')

    if 'CLAMP' in pcb:
        terminal('XD_SN1','drain','pcb_sn')
        splice('WIRE 736 424 896 424','WIRE 736 424 768 424\nFLAG 768 424 pcb_sn')
        series('CLAMP','drain','pcb_sn')
    if 'SRC' in pcb:
        # sense remains the physical MOS source for V(gate,sense), V(drain,sense).
        terminal('RS1','sense','pcb_cs')
        terminal('XU_CTRL','sense','pcb_cs')
        splice('WIRE 896 592 896 648','WIRE 896 624 896 648')
        splice('FLAG 896 624 sense','FLAG 896 624 pcb_cs')
        series('SRC','sense','pcb_cs')
        files['analysis.inc']=files['analysis.inc'].replace(
            b'vcs_peak MAX V(sense)',b'vcs_peak MAX V(pcb_cs)')+b'\n.save V(pcb_cs)\n'
    if 'GATE' in pcb:
        terminal('XU_CTRL','gate','pcb_drv')
        splice('WIRE 432 544 848 544','WIRE 432 544 512 544\nWIRE 768 544 848 544')
        splice('FLAG 432 544 gate','FLAG 432 544 pcb_drv\nFLAG 768 544 gate')
        series('GATE','pcb_drv','gate')
    if 'FEED' in pcb:
        terminal('XD_IN','vin_bus','pcb_bulk')
        for ref in re.findall(r'(?m)^(XC_IN\w*) vin_bus ',net):
            terminal(ref,'vin_bus','pcb_bulk')
        splice('WIRE 256 200 896 200','WIRE 256 200 528 200\nWIRE 624 200 896 200\nFLAG 528 200 pcb_bulk')
        series('FEED','pcb_bulk','vin_bus')
        # The first two input capacitors live on the schematic. Additional
        # branches, including the local HF bypass in existing designs, are
        # shared by ASC and CIR in support.inc. Never instantiate C22 twice.
        import math
        support=files['support.inc'].decode('ascii')
        cards=re.findall(r'(?m)^(XC_IN\d+) vin_bus 0 GPWR_CAP C=(\S+)',support)
        matches=[ref for ref,c in cards if math.isclose(float(c),pcb['bypass_F'],rel_tol=1e-8)]
        if len(matches)>1 or (cards and not matches):
            raise ValueError('板端旁路必须与附加输入电容中唯一的同容值支路对应，请复核输入电容表。')
        for ref,_ in cards:
            if ref not in matches:
                support=support.replace(ref+' vin_bus ',ref+' pcb_bulk ')
        files['support.inc']=support.encode('ascii')
        if matches:
            parts.append('* Local HF bypass already in support.inc: '+matches[0])
            meta['pcb_bypass']=matches[0]
        else:
            parts.append(f'C_PCB_HF vin_bus 0 {pcb["bypass_F"]:.12g}')
            meta['pcb_bypass']='C_PCB_HF'
        # An initially uncharged HF bypass and an ideal DC supply can stall
        # source stepping. Keep the auxiliary-bias startup fixture's own UIC.
        if not re.search(rb'(?im)^\.tran .*\b(?:uic|startup)\b', files['analysis.inc']):
            files['analysis.inc']=re.sub(rb'(?im)^(\.tran [^\r\n]+)', rb'\1 startup', files['analysis.inc'])
            parts.append('* LTspice startup: independent DC sources ramp over the first 20 us.')
            meta.setdefault('approximation_notes',[]).append(
                '带局部旁路的外供电 QR 使用 LTspice startup。直流源在前 20 µs 升起，启动浪涌取决于该激励。')
    for tag,terminals in [('SW_GND','drain 0'),('RECT_GND','rect1 sgnd')]:
        if pcb.get(tag):
            parts.append(f'C_PCB_{tag} {terminals} {pcb[tag]:.12g}')
    files['power_stage.inc']=net.encode('ascii')
    files['parasitics.inc']+=('\n'+'\n'.join(parts)+'\n').encode('ascii')
    files['Flyback.asc']=(asc+'TEXT 64 1808 Left 2 ;PCB network: parasitics.inc | '+pcb['board_sha256'][:12]+'\n').encode('utf-8')
    if probes:
        files['analysis.inc']+=('\n.save '+' '.join(probes)+'\n').encode('ascii')
    meta['pcb_network']=pcb
    note=('PCB 回路为同版铜路的集中参数。原副边串联量并入绕组对角项，绕组互感保持不变。'
          '独立支路见 parasitics.inc。PCB 跨回路互感仅保存在提取矩阵，未作为额外 K 卡叠加。')
    meta.setdefault('approximation_notes',[]).append(note)
    files['README.md']+=('\n## KiCad 图板\n\n'+note+'\n\nPCB SHA-256 '+pcb['board_sha256']+'\n').encode('utf-8')
