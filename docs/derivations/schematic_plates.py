"""Circuit plates for the switching-state and signal-path discussions.

Use winding dots for relative polarity. Arrows denote current, except where
explicitly labelled as a voltage change. No line through a passive symbol.
"""
from matplotlib.patches import Circle
from .illustrations import BLUE, INK, MUTED, ORANGE, TEAL, figure, panel_label
from .visio_circuit import Circuit


def panels(titles, height=4.65, width=14, h=3.85):
    fig = figure(height=height)
    result = []
    for ax, title in zip(fig.subplots(len(titles), 1, squeeze=False)[:, 0], titles):
        c = Circuit.on_axes(ax, width, h)
        panel_label(ax, title)
        result.append(c)
    return fig, result


def flow(c, x1, y, x2, color=BLUE):
    c.arrow((x1, y), (x2, y), color=color)


def output(c, x, end, top, low, suffix='o'):
    c.cap((x, top), (x, low), '$C_{'+suffix+'}$')
    c.resistor((end, top), (end, low), '$R_{'+suffix+'}$')
    for y in (top, low):
        c.node(x, y)
        c.wire((x, y), (end, y))


def dc(c, x, top, low, label='$V_g$'):
    c.source((x, top), (x, low))
    c.text(x+.59, (top+low)/2, label, ha='left', color=BLUE)


def buck():
    fig, axes = panels(('(a)  Q 闭合　电源经 L 向输出送能，D 反偏',
                        '(b)  Q 断开　D 续流，电感电流方向保持不变'))
    for i, c in enumerate(axes):
        top, low = 3.05, .4
        dc(c, 1, top, low)
        c.switch((1, top), (5, top), 'Q', closed=not i)
        c.diode((5, low), (5, top), 'D')
        c.node(5, top, 'SW', dy=.42)
        c.node(5, low)
        c.coil((5, top), (10, top), 'L')
        output(c, 10, 12.6, top, low)
        c.wire((1, low), (10, low))
        if not i:
            flow(c, 1.4, top, 2.4)
        else:
            c.arrow((5,.47), (5,1.33), color=TEAL)
        flow(c, 8.65, top, 9.8, TEAL if i else BLUE)
        flow(c, 9.3, low, 7.85, TEAL if i else BLUE)
        c.text(9.35, top+.42, '$i_L$')
    return fig


def boost():
    fig, axes = panels(('(a)  Q 闭合　L 充磁，D 反偏，输出电容向负载放电',
                        '(b)  Q 断开　输入与 L 串联，经 D 向输出送能'))
    for i, c in enumerate(axes):
        top, low = 3.04, .42
        dc(c, 1, top, low)
        c.coil((1,top), (5.7,top), 'L')
        c.switch((5.7,top), (5.7,low), 'Q', closed=not i)
        c.diode((5.7,top), (10,top), 'D')
        c.node(5.7,top,'SW',dy=.42)
        c.node(5.7,low)
        output(c,10,12.6,top,low)
        c.wire((10,low),(1,low))
        color = TEAL if i else BLUE
        flow(c,1.12,top,2.23,color)
        flow(c,3.95,low,2.3,color)
        flow(c,10.55,top,12.15,TEAL)
        flow(c,12.15,low,10.55,TEAL)
        if not i:
            c.arrow((5.7,1.24),(5.7,.45),color=BLUE)
            c.arrow((10,2.09),(10,3),color=TEAL)
        else:
            flow(c,8.32,top,9.83,TEAL)
            flow(c,9.85,low,8.3,TEAL)
        c.text(3.7,1.68,'$v_L = V_g - U$' if i else '$v_L = V_g$',color=color)
    return fig


def flyback_stage(c, on):
    top, low, tap = 3.45, .34, 1.63
    dc(c, 1, top, low)
    c.wire((1,top),(4.48,top))
    c.transformer((4.48,top),(4.48,tap),(6.25,top),(6.25,tap),label=None,secondary_dot_top=False)
    c.text(5.35,top+.31,'T1')
    c.switch((4.48,tap),(4.48,low),'Q',closed=on)
    c.wire((4.48,low),(1,low))
    c.wire((6.25,tap),(6.25,low),(10,low))
    c.diode((6.25,top),(10,top),'D')
    output(c,10,12.6,top,low)
    flow(c,10.4,top,12,TEAL)
    flow(c,12,low,10.4,TEAL)
    if on:
        flow(c,1.65,top,3.2)
        flow(c,3.2,low,1.65)
        c.arrow((10,2.2),(10,3.38),color=TEAL)
        c.text(2.62,top+.32,'$i_p$')
        c.text(7.94,1.86,'D 反偏',color=MUTED)
    else:
        flow(c,8.62,top,9.84,ORANGE)
        flow(c,9.77,low,7.5,ORANGE)
        c.text(9.22,top+.35,'$i_s$',color=ORANGE)
        c.text(2.9,1.05,'$i_p = 0$',color=MUTED)


def flyback():
    fig, axes = panels(('(a)  Q 闭合　原边储能，副边由电容维持输出',
                        '(b)  Q 断开　副边从非同名端流出，经整流管供电'),height=5.02,h=4.12)
    for i,c in enumerate(axes):
        flyback_stage(c, not i)
    return fig


def polarities():
    fig, (c,f) = panels(('(a)  反相 Buck-Boost 送能　负载上端为公共端，输出相对它为 −U',
                         '(b)  反激送能　N = Np / Ns，折返电压为 Nv，副边电流为 Ni'),height=5.02,h=4.12)
    dc(c, .9,3.4,1.64)
    c.switch((.9,3.4),(4.35,3.4),'Q')
    c.coil((4.35,3.4),(4.35,1.64),'L')
    c.wire((.9,1.64),(4.35,1.64),(9.3,1.64),(12,1.64))
    c.node(4.35,1.64)
    c.diode((7.25,3.4),(4.35,3.4),'D')
    c.wire((7.25,3.4),(7.25,.3),(9.3,.3),(12,.3))
    # The negative rail crossing is insulated from the return.
    c.ax.plot(7.25,1.64,'o',ms=6,color='white',zorder=4)
    c.wire((7.25,1.4),(7.25,1.9),zorder=5)
    c.cap((9.3,1.64),(9.3,.3),'C')
    c.node(9.3,1.64)
    c.node(9.3,.3)
    c.resistor((12,1.64),(12,.3),'R')
    c.node(4.35,3.4)
    c.text(11,2.04,'0 V',color=BLUE)
    c.text(10.84,.7,'−U',color=ORANGE)
    flow(c,7.03,3.4,6.16,ORANGE)
    flow(c,8.97,.3,7.4,ORANGE)
    flyback_stage(f,False)
    return fig


def forward():
    fig, axes = panels(('(a)  Q₁ 导通　D₁ 整流，输出电感储能',
                        '(b)  复位初段　Q₂ 支路钳位，副边由 D₂ 续流'),height=5.55,h=4.55)
    for i,c in enumerate(axes):
        top, low, tap = 3.84, .37, 1.95
        dc(c,.65,top,low)
        c.wire((.65,top),(4.28,top))
        c.wire((.65,low),(4.28,low))
        c.transformer((4.28,top),(4.28,tap),(5.94,top),(5.94,tap))
        c.switch((4.28,tap),(4.28,low),'Q₁',closed=not i)
        c.switch((4.28,tap),(2.53,tap),'Q₂',closed=bool(i))
        c.node(4.28,tap)
        c.node(2.53,low)
        c.cap((2.53,tap),(2.53,low))
        c.text(1.94,1.13,'$C_{cl}$',ha='right')
        c.diode((5.94,top),(8.17,top),'D₁')
        c.wire((5.94,tap),(5.94,low),(10.88,low))
        c.diode((8.17,low),(8.17,top),'D₂')
        c.coil((8.17,top),(10.88,top),'$L_o$')
        c.node(8.17,top)
        c.node(8.17,low)
        output(c,10.88,12.75,top,low)
        flow(c,11.05,top,12.55,TEAL)
        flow(c,10.64,low,8.33,TEAL)
        if i:
            c.arrow((8.17,.61),(8.17,1.77),color=TEAL)
            flow(c,1.04,top,3.27,ORANGE)
            flow(c,2.31,low,1.06,ORANGE)
            c.text(3.79,3.33,'−',color=ORANGE)
            c.text(3.79,2.68,'+',color=ORANGE)
        else:
            flow(c,1.1,top,3.17)
            flow(c,7.55,top,8.16,TEAL)
            flow(c,7.82,low,6.23,TEAL)
    return fig



def ports():
    c = Circuit(xlim=(0,15),ylim=(0,4.75),height=2.42)
    top, low = 3.33,.54
    dc(c,.62,top,low,'$V_g$')
    c.diode((.62,top),(3.12,top))
    c.text(1.87,2.83,'0.8 V',color=ORANGE)
    c.wire((3.12,top),(4.84,top))
    c.transformer((4.84,top),(4.84,1.73),(6.58,top),(6.58,1.73),secondary_dot_top=False)
    c.mos((4.84,1.73),(4.84,low),label='Q')
    c.wire((.62,low),(4.84,low))
    c.cap((3.12,top),(3.12,low))
    c.node(3.12,low)
    c.wire((6.58,1.73),(6.58,low),(13.7,low))
    c.diode((6.58,top),(9.16,top),'D')
    c.cap((9.16,top),(9.16,low),'C')
    c.node(9.16,low)
    c.diode((9.16,top),(13.7,top))
    c.text(11.43,2.83,'0.4 V',color=ORANGE)
    c.resistor((13.7,top),(13.7,low),'R')
    for x, v, label in ((.62,'20.0 V','输入端'),(3.12,'19.2 V','原边母线'),(9.16,'12.4 V','反馈电容端'),(13.7,'12.0 V','负载端')):
        c.node(x,top)
        c.text(x,4.39,v,color=BLUE,weight='bold')
        c.text(x,3.87,label,color=TEAL,fontsize=8.6)
    return c.fig


def secondaries(count):
    """Separate returns and the feedback tap ahead of the blocking diode."""
    c = Circuit(xlim=(0,14),ylim=(0,2.65*count+.45),height=1.29*count+.4)
    center = count*1.325
    c.coil((1.45,center+1.22),(1.45,center-1.22),flip=True)
    c.node(1.73,center+1.05)
    c.terminal(1.45,center+1.22)
    c.terminal(1.45,center-1.22)
    c.text(.71,center,'$N_p$')
    for x in (2.23,2.37):
        c.wire((x,.45),(x,count*2.65-.47),lw=1)
    for j in range(count):
        top, low = (count-j)*2.65-.51, (count-j-1)*2.65+.45
        num = str(j+1)
        c.coil((3.25,top),(3.25,low))
        c.node(3.02,low+.2)
        c.text(3.95,top-.84,'$N_{s'+num+'}$')
        c.diode((3.25,top),(6.62,top),'$D_{o'+num+'}$')
        c.cap((6.62,top),(6.62,low),'C'+num)
        c.diode((6.62,top),(10.84,top),'$D_{b'+num+'}$')
        c.wire((3.25,low),(10.84,low))
        c.resistor((10.84,top),(10.84,low))
        c.node(6.62,low)
        c.node(6.62,top)
        if not j:
            c.wire((6.62,top),(6.62,top+.62))
            c.terminal(6.62,top+.62)
            c.text(6.41,top+.64,'SSR 取样',ha='right',color=TEAL,fontsize=8.3)
        for y in (top,low):
            c.wire((10.84,y),(11.6,y))
            c.node(10.84,y)
            c.terminal(11.6,y)
        c.text(12.58,top-.24,'OUT'+num,color=TEAL,weight='bold')
        if count==3:
            c.text(12.58,top-.99,('30.000 V','11.508 V','3.583 V')[j],color=BLUE)
        else:
            c.text(12.58,top-.99,'负载端')
    return c.fig


def bridge_caps():
    fig = figure(height=3.9)
    for i, ax in enumerate(fig.subplots(1,2)):
        c=Circuit.on_axes(ax,7,6.7)
        panel_label(ax, ('(a)  半桥　单节点换流','(b)  全桥　两节点反向换流')[i])
        for y, label in ((5.9,'+'), (.95,'−')):
            c.wire((.55,y),(6.3,y))
            c.text(.25,y,label)
        for j,x in enumerate((1.48,4.85) if i else (3.03,)):
            c.cap((x,5.9),(x,3.42),'$C_{oss}$')
            c.cap((x,3.42),(x,.95),'$C_{oss}$')
            c.node(x,5.9)
            c.node(x,.95)
            c.node(x,3.42)
            c.wire((x,3.42),(x+.82,3.42))
            c.terminal(x+.82,3.42,'$v_b$' if j else '$v_a$',dx=.35,dy=0)
            c.arrow((x-.53,3.93 if j else 2.91),(x-.53,2.91 if j else 3.93),color=ORANGE if j else BLUE)
        c.text(3.5,.31,'读 $v_a-v_b$' if i else '读 $v_a$ 对负母线',color=TEAL)
    return fig


def cap_paths():
    fig = figure(height=3.05)
    for i,ax in enumerate(fig.subplots(1,3)):
        c = Circuit.on_axes(ax, 5.5, 5.2)
        panel_label(ax, ('(a)  Buck 充电','(b)  反激整流截止','(c)  反激整流导通')[i])
        c.terminal(.26,3.98)
        if i:
            c.diode((.26,3.98),(2.64,3.98),'D')
        else:
            c.coil((.26,3.98),(2.64,3.98),'L')
        output(c,2.64,4.57,3.98,1.15)
        c.terminal(.26,1.15)
        c.wire((.26,1.15),(2.64,1.15))
        flow(c,2.74,3.98,4.36,ORANGE)
        c.arrow((2.64,2.88 if i==1 else 3.93),(2.64,3.93 if i==1 else 2.88),color=TEAL)
        c.text(2.65,.49,'$i_C = -i_o$' if i==1 else ('$i_C = i_D-i_o$' if i else '$i_C = i_L-i_o$'),color=TEAL)
    return fig


def clamp_paths():
    fig, axes=panels(('(a)  钳位二极管反偏　漏感电流给端口等效电容充电',
                      '(b)  钳位二极管导通　漏感电流转入钳位支路'))
    for i,c in enumerate(axes):
        top, low = 3,.45
        dc(c,1.13,top,low,'$V_r$')
        c.coil((1.13,top),(6.1,top),'$L_{lk}$')
        c.cap((6.1,top),(6.1,low),'$C_{oss}$')
        c.diode((6.1,top),(11.7,top),'$D_{cl}$')
        c.cap((11.7,top),(11.7,low),'$C_{cl}$')
        c.wire((11.7,low),(1.13,low))
        c.node(6.1,low)
        c.node(6.1,top,'D 端',dy=.42)
        flow(c,4.8,top,6,BLUE)
        if i:
            flow(c,9.54,top,11.55,ORANGE)
            c.arrow((11.7,2.93),(11.7,1.94),color=ORANGE)
        else:
            c.arrow((6.1,2.93),(6.1,1.94),color=TEAL)
        c.text(8.99,.85,'母线交流参考',color=MUTED,fontsize=8.4)
    return fig


def current_source(c, x, high, low, *, up=True):
    y=(high+low)/2
    c.wire((x,high),(x,y+.43))
    c.wire((x,y-.43),(x,low))
    c.ax.add_patch(Circle((x,y),.43,fc='white',ec=INK,lw=1.4))
    s=.36 if up else -.36
    c.arrow((x,y-s),(x,y+s),color=BLUE)


def ldo():
    c=Circuit(height=3.15)
    top, low=4.73,1.25
    dc(c,.85,top,low,'5.0 V')
    c.wire((.85,low),(12.25,low))
    c.wire((.85,top),(3.8,top))
    c.mos((8.82,top),(3.8,top),label='调整管 · 压降 1.7 V',p_channel=True)
    c.text(6.31,3.75,'内部栅控',color=BLUE)
    c.text(6.31,2.93,'调整管耗散 0.340 W',color=ORANGE)
    current_source(c,3.8,top,low,up=False)
    c.node(3.8,top)
    c.node(3.8,low)
    c.text(3.53,1.92,'50 µA',color=BLUE,ha='right')
    c.wire((8.82,top),(12.25,top))
    flow(c,8.96,top,11.03,TEAL)
    c.text(10.12,top+.43,'0.200 A',color=TEAL)
    c.resistor((12.25,top),(12.25,low),'$R_o$')
    c.text(11.04,3.0,'3.3 V',color=BLUE)
    c.text(6.48,.54,'静态支路另耗 0.25 mW，端口功耗合计 340.25 mW',color=MUTED)
    return c.fig


def or_supply():
    fig, axes=panels(('(a)  两源可用　B 路供电，A 路截止',
                      '(b)  B 路掉电　A 路接管，母线电压下降'),height=5.6,h=4.65)
    for i,c in enumerate(axes):
        a,b,node,low=2.18,3.96,3.02,.38
        dc(c,.71,b,low,'掉电' if i else '24.5 V')
        dc(c,3.58,a,low,'24.0 V')
        c.wire((.71,b),(3.58,b))
        c.wire((.71,low),(11.73,low))
        c.node(3.58,low)
        c.diode((3.58,b),(7.54,b),'B · 截止' if i else 'B · 0.5 V')
        c.diode((3.58,a),(7.54,a),'A · 0.3 V' if i else 'A · 截止')
        c.wire((7.54,b),(7.54,a))
        c.node(7.54,node)
        c.wire((7.54,node),(11.73,node))
        flow(c,6.12,a if i else b,7.4,ORANGE if i else BLUE)
        flow(c,8.04,node,10.9,TEAL)
        c.text(9.56,node+.51,'23.7 V' if i else '24.0 V',color=TEAL)
        current_source(c,11.73,node,low,up=False)
        c.text(12.54,2.21,'24 W',ha='left')
        c.text(12.54,1.34,'1.013 A' if i else '1.000 A',ha='left')
    return fig

