"""Native LTspice LLC drawings. The batch deck owns the same device cards."""
from __future__ import annotations

# Unrotated LTspice library pin 1 offset, length and label clearance.
_GEOMETRY = {
    'voltage': (0, 16, 80, 40), 'bv': (0, 16, 80, 40),
    'bi': (0, 0, 80, 40), 'f': (0, 0, 80, 40),
    'res': (16, 16, 80, 24), 'ind': (16, 16, 80, 32),
    'ind2': (16, 16, 80, 32), 'cap': (16, 0, 64, 24),
    'diode': (16, 0, 64, 24), 'sw': (0, 16, 80, 40),
}
_TYPES = {'V':'voltage', 'S':'sw', 'R':'res', 'D':'diode', 'L':'ind',
          'C':'cap', 'F':'f', 'B':'bv'}
_LEG_SPACING = 640
_TAP = 416


def _ideal_symbol():
    """ESEC senses the primary voltage. FPRI on the sheet reflects its current."""
    lines = ['Version 4', 'SymbolType CELL',
             'LINE Normal 48 8 48 152', 'LINE Normal 64 8 64 152']
    for x, sign in ((0, 1), (112, -1)):
        lines.extend([f'LINE Normal {x} 0 {x} 16', f'LINE Normal {x} 144 {x} 160',
                      f'CIRCLE Normal {x-5} 3 {x+5} 13'])
        for y in range(16, 144, 32):
            # Four semicircular turns, facing one another.
            a, b = (y+32, y) if sign == 1 else (y, y+32)
            lines.append(f'ARC Normal {x-16} {y} {x+16} {y+32} {x} {a} {x} {b}')
    lines += ['WINDOW 0 56 -12 Bottom 2', 'SYMATTR Prefix E']
    for i, (x,y,name) in enumerate(((112,0,'S+'),(112,160,'S-'),(0,0,'P+'),(0,160,'P-')),1):
        lines += [f'PIN {x} {y} NONE 0', f'PINATTR PinName {name}', f'PINATTR SpiceOrder {i}']
    return _encode(lines)


def _encode(lines):
    return ('\r\n'.join(lines)+'\r\n').encode('ascii')


class _Sheet:
    def __init__(self, cards):
        self.cards = cards
        self.wires, self.flags, self.devices, self.notes = [], [], [], []
        self.placed = set()

    def wire(self, *points):
        for (x,y),(u,v) in zip(points,points[1:]):
            if x != u and y != v:
                raise ValueError('LLC 原理图连线必须正交')
            if (x,y) != (u,v):
                self.wires.append(f'WIRE {x} {y} {u} {v}')

    def rail(self, y, *xs):
        self.wire(*[(x,y) for x in xs])

    def flag(self, x, y, node):
        self.flags.append(f'FLAG {x} {y} {node}')

    def note(self, x, y, text, size=2):
        self.notes.append(f'TEXT {x} {y} Left {size} ;{text}')

    def symbol(self, ref, kind, x, y, rotation, windows, pins=2):
        if ref in self.placed:
            raise ValueError('LLC 原理图重复器件 '+ref)
        self.placed.add(ref)
        line = self.cards[ref]
        value = line.split(None,pins+1)[-1]
        if kind in ('cap','ind','ind2'):
            value, _, extra = value.partition(' ')
        else:
            extra = ''
        self.devices += [f'SYMBOL {kind} {x} {y} {rotation}', *windows,
                         f'SYMATTR InstName {ref}', f'SYMATTR Value {value}']
        if extra:
            self.devices.append('SYMATTR SpiceLine '+extra)

    def vertical(self, ref, x, top, bottom, *, start=None, reverse=False, kind=None, show=True):
        kind = kind or _TYPES[ref[0]]
        dx,dy,length,pad = _GEOMETRY[kind]
        if start is None:
            start = top + ((bottom-top-length)//32)*16
        end = start+length
        self.wire((x,top),(x,start))
        self.wire((x,end),(x,bottom))
        sign = -1 if reverse else 1
        ox,oy = x-sign*dx, (end if reverse else start)-sign*dy
        wx = dx+sign*pad
        mid = dy+length//2
        align = 'Right' if reverse else 'Left'
        windows = [f'WINDOW 0 {wx} {mid-sign*12 if show else mid} {align} 2',
                   f'WINDOW 3 {wx} {mid+sign*12} {align} 1' if show else 'WINDOW 3 0 0 Invisible 0']
        self.symbol(ref,kind,ox,oy,'R180' if reverse else 'R0',windows,4 if kind=='sw' else 2)

    def horizontal(self, ref, x, y, show=True):
        kind = _TYPES[ref[0]]
        dx,dy,length,pad = _GEOMETRY[kind]
        mid = dy+length//2
        windows = [f'WINDOW 0 {dx+pad} {mid} VTop 2',
                   f'WINDOW 3 {dx-pad} {mid} VBottom 1' if show else 'WINDOW 3 0 0 Invisible 0']
        self.symbol(ref,kind,x-dy,y+dx,'R270',windows)
        return x+length

    def bridge_leg(self, x, leg):
        for y, side in ((224,'H'), (512,'L')):
            tag = side+str(leg)
            gate = self.cards['S'+tag].split()[3]
            self.vertical('VS'+tag,x,y,y+128,start=y+32,show=False)
            self.rail(y+128,x-64,x)
            self.flag(x-64,y+128,'ds'+tag)
            self.vertical('S'+tag,x,y+128,y+288,start=y+160,show=False)
            self.rail(y+176,x-48,x-80)
            self.flag(x-80,y+176,'0')
            self.rail(y+224,x-48,x-112)
            self.flag(x-112,y+224,gate)
            self.vertical('DB'+tag,x+144,y,y+288,reverse=True,show=False)
            self.vertical('COSS'+tag,x+272,y,y+288,show=False)
        self.rail(800,x,x+144,x+272)
        self.flag(x,800,'0')
        self.rail(512,x,x+144,x+272,x+_TAP)
        self.flag(x+_TAP,512,'swa' if leg==1 else 'swb')

    def tank(self, x, full, integrated):
        # x is the right-hand bridge tap. Only the full bridge has an active SWB.
        p = x+(480 if integrated else 752)
        s = p+112
        self.wire((x,512),(x,320),(x+64,320))
        end = self.horizontal('CR',x+64,320)
        self.rail(320,end,x+192,x+272)
        self.flag(x+192,320,'crn')
        end = self.horizontal('RT1' if integrated else 'LR',x+272,320)
        branches = [p] if integrated else [p-304,p-144,p]
        self.rail(320,end,*branches)
        self.flag(branches[0],320,'p')
        self.rail(704,*branches)
        self.wire((branches[0],704),(branches[0],880))
        self.flag(branches[0],704,'swb')
        if full:
            self.wire((x-_LEG_SPACING,512),(x-_LEG_SPACING,880),(branches[0],880))
        else:
            self.vertical('VRET',branches[0],880,960,show=False)
            self.flag(branches[0],960,'0')
        if integrated:
            self.vertical('LR',p,320,704,start=464,kind='ind2',show=False)
            self.vertical('LST1',s,432,592,start=464,kind='ind2',show=False)
            self.notes += [f'LINE Normal {p+72} 448 {p+72} 560 0',
                           f'LINE Normal {p+80} 448 {p+80} 560 0',
                           f'TEXT {p-368} 704 Left 2 !{self.cards["KT1W"]}']
            self.placed.add('KT1W')
        else:
            self.vertical('LM',p-304,320,704)
            self.vertical('FPRI',p-144,320,704,show=False)
            self.wire((p,320),(p,432))
            self.wire((p,592),(p,704))
            self.symbol('ESEC','LLC_IdealT1',p,432,'R0',[],4)
        return s

    def rectifier(self, s, caps):
        cj = 'CJR1' in self.cards
        left = s+208
        right = left+(288 if cj else 160)
        taps = []
        for x, i, y, sy, node in ((left,1,416,432,'secp'),(right,3,608,592,'secn')):
            taps.append(x)
            self.vertical('DR'+str(i),x,224,y,start=288,reverse=True,show=False)
            self.vertical('DR'+str(i+1),x,y,800,start=672,reverse=True,show=False)
            self.wire((s,sy),(s,y))
            self.rail(y,s,s+64,x)
            self.flag(s+64,y,node)
            if cj:
                taps.append(x+128)
                self.vertical('CJR'+str(i),x+128,224,y,start=288,reverse=True,show=False)
                self.vertical('CJR'+str(i+1),x+128,y,800,start=672,reverse=True,show=False)
                self.rail(y,x,x+128)
        self.vertical('RISO',s+64,608,800,start=672)
        r = taps[-1]
        self.rail(224,*taps,r+96)
        self.flag(left,224,'rec')
        end = self.horizontal('VRECT',r+96,224,False)
        columns = [r+256+i*144 for i in range(len(caps))]
        for ref,x in zip(caps,columns):
            self.vertical(ref,x,224,800)
        self.flag(columns[0],224,'cap')
        link = 'DBLOCKOUT' if 'DBLOCKOUT' in self.cards else 'VLINKOUT'
        self.rail(224,end,*columns,columns[-1]+176)
        end = self.horizontal(link,columns[-1]+176,224,False)
        out = columns[-1]+336
        self.rail(224,end,out)
        self.flag(out,224,'out')
        if 'BLOAD' in self.cards:
            self.vertical('BLOAD',out,224,800,kind='bi',show=False)
        else:
            self.vertical('RLOAD',out,224,800)
        self.rail(800,s+64,*taps,*columns,out)
        self.flag(out,800,'sgnd')
        self.vertical('VSGND',r,800,928,start=832,show=False)
        self.flag(r,928,'0')
        return out+160

    def supply(self, caps):
        self.note(48,1056,'DC INPUT   /   SOURCE IMPEDANCE AND CAPACITORS')
        y,bottom = 1168,1424
        self.vertical('VIN',80,y,bottom,show=False)
        self.flag(80,y,'src')
        self.rail(y,80,176)
        link = 'DBLOCKIN' if 'DBLOCKIN' in self.cards else 'VLINKIN'
        for i,(ref,node) in enumerate((('VINPUT','lin'),('LSRC','rin'),(link,'rinb'),('VBUS','bus'))):
            x = 176+192*i
            end = self.horizontal(ref,x,y,ref=='LSRC')
            self.rail(y,end,x+128,x+192)
            self.flag(x+128,y,node)
        columns = [944+144*i for i in range(len(caps))]
        for ref,x in zip(caps,columns):
            self.vertical(ref,x,y,bottom)
        self.rail(y,*columns)
        self.rail(bottom,80,*columns)
        self.flag(80,bottom,'0')
        return columns[-1]+192

    def drivers(self, x, control):
        self.note(x,1056,'GATE DRIVE   /   '+control.upper())
        self.vertical('Vctrlbias',x,1168,1424)
        self.flag(x,1168,'bias')
        self.flag(x,1424,'0')
        for i,phase in enumerate(('P','N')):
            a = x+208+448*i
            b = a+288
            self.vertical('BG'+phase,a,1168,1424,show=False)
            self.rail(1168,a,a+96)
            self.flag(a,1168,'cmd'+phase.lower())
            end = self.horizontal('RG'+phase,a+96,1168)
            self.rail(1168,end,b)
            self.vertical('CG'+phase,b,1168,1424)
            self.flag(b,1168,'gate'+phase.lower())
            self.rail(1424,a,b)
            self.flag(a,1424,'0')
        return x+1120

    def extra_caps(self, refs, y, bus, common):
        for i in range(0,len(refs),12):
            row = refs[i:i+12]
            columns = [112+176*j for j in range(len(row))]
            for ref,x in zip(row,columns):
                self.vertical(ref,x,y,y+208)
            self.rail(y,*columns)
            self.flag(columns[0],y,bus)
            self.rail(y+208,*columns)
            self.flag(columns[0],y+208,common)
            y += 320
        return y

    def draw(self, bridge, control, params):
        full = bridge == 'full'
        integrated = 'KT1W' in self.cards
        inputs = [key for key in self.cards if key.startswith('CCI')]
        outputs = [key for key in self.cards if key.startswith('CCO')]
        x = 224+(_LEG_SPACING if full else 0)
        self.note(48,32,f'LLC   /   {bridge.upper()} BRIDGE     {params["VIN"]:g} V IN    /    '
                  f'{params["VSET"]:g} V FEEDBACK TARGET',3)
        self.note(48,128,'PRIMARY BRIDGE')
        self.flag(224,224,'bus')
        if full:
            self.bridge_leg(224,2)
            self.rail(224,224,368,496,x)
        self.rail(224,x,x+144,x+272)
        self.bridge_leg(x,1)
        self.note(x+_TAP,128,'Cr  +  T1   /   INTEGRATED Lr' if integrated else 'Cr  +  Lr  +  Lm   /   IDEAL T1')
        s = self.tank(x+_TAP,full,integrated)
        self.note(s+160,128,'SECONDARY RECTIFIER')
        width = self.rectifier(s,outputs[:4])
        self.note(width-496,128,'OUTPUT   /   '+('STEP LOAD' if 'BLOAD' in self.cards else 'DC LOAD'))
        width = max(width,self.drivers(self.supply(inputs[:4]),control))
        self.note(width-700,32,'Q1 = SH1    Q2 = SL1'+('    Q3 = SH2    Q4 = SL2' if full else ''))
        self.notes.append(f'LINE Normal 48 1008 {width-48} 1008 0')
        y = self.extra_caps(inputs[4:],1536,'bus','0')
        y = self.extra_caps(outputs[4:],y,'cap','sgnd')
        self.notes.append(f'TEXT 48 {y} Left 2 !.include llc_stage.inc')
        excitation = 'V(im)' if integrated else 'I(LM)'
        self.note(992,y,f'Tank: I(LR), V(vcr), {excitation}     Output: I(VRECT), V(out)     Gates: V(gatep), V(gaten)')
        missing = self.cards.keys()-self.placed
        if missing:
            raise ValueError('LLC 原理图缺少器件 '+', '.join(sorted(missing)))
        return _encode(['Version 4',f'SHEET 1 {width} {y+96}',*self.wires,*self.flags,*self.devices,*self.notes])


def schematic_files(lines, bridge, control, params):
    """Split once. ASC stamps the visible cards, CIR includes their text instead."""
    common, batch, cards = [], [], {}
    for line in lines:
        ref = line.split()[0]
        if ref == '.save':
            # Batch studies need a small RAW. Let the interactive schematic probe any node.
            batch.append(line)
        elif (ref.startswith(('*','.','A')) or ref in ('VINJ','VPROFILE') or
              (ref.startswith('B') and ref not in ('BGP','BGN','BLOAD'))):
            common.append(line)
        else:
            if ref in cards:
                raise ValueError('LLC 网表重复器件 '+ref)
            cards[ref] = line
            batch.append(line)
    files = {
        'LLC.asc': _Sheet(cards).draw(bridge,control,params),
        'llc_stage.inc': ('\n'.join(common)+'\n').encode('ascii'),
        'llc_power.inc': ('\n'.join(batch)+'\n').encode('ascii'),
    }
    if 'ESEC' in cards:
        files['LLC_IdealT1.asy'] = _ideal_symbol()
    return files
