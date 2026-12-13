"""Two book figures drawn from the same periodic solutions as the interactive charts."""
from io import BytesIO
import json
from math import pi

import matplotlib as mpl
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Circle
import numpy as np

from docs.examples.coupling_cross_data import DATA, light_load_group, print_variants

BLUE, TEAL, INK = '#246394', '#147763', '#203648'


def render(draw, book, size):
    with mpl.rc_context({'font.family':'sans-serif', 'font.sans-serif':['Microsoft YaHei','Noto Sans CJK SC','DejaVu Sans'],
                         'font.size':10, 'text.color':INK, 'axes.labelcolor':INK, 'axes.titleweight':'bold',
                         'axes.unicode_minus':False, 'svg.fonttype':'none'}):
        fig = Figure(figsize=size, layout='constrained')
        FigureCanvasAgg(fig)
        draw(fig, book)
        output = BytesIO()
        fig.savefig(output, format='png', dpi=200, facecolor='white')
        return output.getvalue()


def port_view(fig, book):
    left, ax = fig.subplots(1, 2, gridspec_kw={'width_ratios':[1,1.22]})
    source = json.loads(DATA.with_name(book['source']).read_bytes())
    matrix = np.array(source['focus']['inputs']['matrix'])*1e6
    labels = ['P', 'S1', 'S2', 'S3']
    left.imshow(np.eye(4), cmap=mpl.colors.ListedColormap(['#f0f5f7','#d7e8f3']), vmin=0, vmax=1)
    for (i,j), value in np.ndenumerate(matrix):
        selected = {i,j} == {1,2}
        left.text(j,i,f'{value:.2f}',ha='center',va='center',color=TEAL if selected else INK,
                  fontweight='bold' if selected else 'normal')
        if selected:
            left.add_patch(mpl.patches.Rectangle((j-.47,i-.47),.94,.94, fill=False,edgecolor=TEAL,linewidth=1.3))
    left.set(xticks=range(4), yticks=range(4), xticklabels=labels, yticklabels=labels)
    left.xaxis.tick_top()
    left.tick_params(length=0)
    left.set_title('基准电感矩阵 / µH',pad=9)
    ax.set(xlim=(0,10),ylim=(0,7),aspect='equal')
    ax.axis('off')
    ax.set_title('测 S2，仅短接 S1')
    def wire(x,y):
        ax.plot(x,y,color=INK,lw=1.7,solid_capstyle='round')
    # Dots define the common reference; the other two ports are open.
    for x, direction, label in ((4.15,1,'S2'),(6.,-1,'S1')):
        ys=np.linspace(2,5,161)
        wire(x + direction*.45*np.abs(np.sin((ys-2)*4*pi/3)),ys)
        ax.add_patch(Circle((x,5.36),.11,color=INK))
        ax.text(x,6.10,label,ha='center',fontweight='bold')
    for x in (5.0,5.16):
        wire([x,x],[1.95,5.05])
    wire([4.15,4.15,1.3,1.3],[5,5.65,5.65,4.08])
    wire([4.15,4.15,1.3,1.3],[2,1.45,1.45,2.96])
    ax.add_patch(Circle((1.3,3.52),.56,facecolor='white',edgecolor=BLUE,lw=1.8))
    ax.text(1.3,3.52,'L',ha='center',va='center',color=BLUE,fontweight='bold')
    wire([6,6,8.45,8.45,6,6],[5,5.65,5.65,1.45,1.45,2])
    ax.text(8.1,3.5,'短接',ha='right',va='center',color=TEAL)
    ax.text(5,.45,'P、S3 开路　·　基准读数 55.42 nH',ha='center',fontsize=9)


def pulse_view(fig, book):
    pulse, corners = fig.subplots(1,2)
    for variant, color, dash, marker in zip(print_variants(book), ('#9e541b', BLUE, TEAL), ('--','-','-.'), ('o','s','^'), strict=True):
        label = f"$k_{{12}}$ = {variant['k12']:.3f}"
        trace = [(0.,0.), *variant['waves']['X004']['trace'], (80.,0.)]
        x,y=zip(*trace)
        pulse.plot(x,y,linestyle=dash,color=color,lw=1.8,label=label)
        group = light_load_group(variant)
        corners.plot(range(4), [c['voltages'][1] for c in group], color=color, marker=marker,
                     linestyle='none',markersize=6.3,label=label)
    for ax in (pulse,corners):
        ax.grid(True,color='#dce4e8',linewidth=.7)
        ax.spines[['right','top']].set_visible(False)
        ax.set_axisbelow(True)
    pulse.set(title='X004 · OUT2 整流脉冲',xlabel='从 MOS 关断起 / ns',ylabel='正向电流 / A',
              xlim=(0,80), ylim=(0,.84), xticks=(0,20,40,60,80))
    pulse.legend(frameon=False,fontsize=8,loc='upper right')
    corners.axhline(book['Vref2'],linestyle=':',color='#667886',lw=1)
    corners.set(title='同一输入与本路负载 · 四个角点',xlabel='OUT1 / OUT3 负载',ylabel='OUT2 端口电压 / V',
                xlim=(-.37,3.37),ylim=(11.4,15.2),xticks=range(4),xticklabels=('轻/轻','轻/重','重/轻','重/重'))
    corners.text(.04,.03,'点线为参考电压',transform=corners.transAxes,fontsize=8,color='#516678')
